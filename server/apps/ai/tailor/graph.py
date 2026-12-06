"""The tailoring workflow as a LangGraph graph: select, find gaps, ask, rewrite, fact-check, score, finish.

    select -> find_gaps -> (questions? ask) -> rewrite -> fact_check -> (conflict questions? ask -> rewrite)
                                                                     -> score -> (not good enough? rewrite) -> finish

The model calls live in `calls.py`; this module only routes between them and keeps the state. Every call is looked
up on the `calls` module at run time, so tests can replace them.

Pauses. `ask` calls `interrupt({"questions": [...]})`. The run layer saves the person's answers to the bank, then
resumes with `Command(resume={"entries": [...], "declined_topics": [...]})`: the refreshed bank (in `entry_dicts`
shape) and the topics the person said they have no experience with. `ask` only refreshes `entries`, adds the
declined topics to the ones it has, and clears `questions`; the next node is always `rewrite`. On resume LangGraph
runs `ask` again from its start, so nothing before the `interrupt` call has a side effect.

The rewrite loop. At most MAX_REWRITES rewrites per run. Fact-check questions pause the run only before the last
rewrite; after it, every flagged claim is removed from the draft (never rewritten) and listed in `removed`. If the
score calls the first draft good enough while the fact-check still flagged claims, `finish` removes them the same
way, so no run ends with a claim the bank doesn't support.

Step summaries. Every node writes `last_step = {"step": <node name>, "summary": <one plain-English line>}` into the
state, so the run layer can stream "step finished" from each update. Summaries hold counts only: never posting,
bank, draft, or answer text.
"""

from __future__ import annotations

import copy
import re
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import calls

MAX_REWRITES = 2
_TOPIC_CHARS = 40
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


class Question(TypedDict):
    id: str
    kind: str  # "gap" | "number" (find_gaps) or "conflict" (fact_check)
    topic: str
    entry_id: str | None
    text: str


class Draft(TypedDict):
    summary: str
    roles: list[dict]  # {"entry_id", "bullets": [{"text", "entry_ids"}]}
    skills: list[dict]  # {"text", "entry_ids"}


class Step(TypedDict):
    step: str
    summary: str


class TailorState(TypedDict, total=False):
    posting: str
    entries: list[dict]  # the whole bank, refreshed after every pause
    initial_ids: list[str]  # the bank's ids when the run started, so entries added by answers can be told apart
    selected_ids: list[str]
    questions: list[Question]
    declined_topics: list[str]
    notes: list[str]  # the notes the latest rewrite got
    draft: Draft | None
    findings: list[dict]  # the latest fact-check's: {"claim", "problem", "entry_id", "question", "question_id",
    # "topic"}; question_id and topic are set when that finding's question was put to the person
    removed: list[str]  # claims taken out of the draft because the bank doesn't support them
    rewrites: int
    match_score: int | None
    good_enough: bool
    advice: list[str]  # the latest score's hints for the next rewrite
    visitor_id: int | None
    last_step: Step


def initial_state(posting: str, entries: list[dict], *, visitor_id: int | None) -> TailorState:
    """The input for a new run: every field set, so no node has to guess a default."""
    return {
        "posting": posting,
        "entries": list(entries),
        "initial_ids": [e["id"] for e in entries],
        "selected_ids": [],
        "questions": [],
        "declined_topics": [],
        "notes": [],
        "draft": None,
        "findings": [],
        "removed": [],
        "rewrites": 0,
        "match_score": None,
        "good_enough": False,
        "advice": [],
        "visitor_id": visitor_id,
    }


# --- helpers ---------------------------------------------------------------------------------

def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {many or word + 's'}"


def _step(step: str, summary: str) -> Step:
    return {"step": step, "summary": summary}


def _norm(text) -> str:
    return " ".join(text.split()) if isinstance(text, str) else ""


def _topic(text) -> str:
    """A question topic: lowercase, one line, at most _TOPIC_CHARS, cut at a word when it can be."""
    topic = _norm(text).lower()
    if len(topic) > _TOPIC_CHARS:
        cut = topic[: _TOPIC_CHARS + 1].rsplit(" ", 1)[0]
        topic = cut if len(cut) >= _TOPIC_CHARS // 2 else topic[:_TOPIC_CHARS]
    return topic.strip()


def _rewrite_entries(state: TailorState) -> list[dict]:
    """What rewrite and score see: the selected entries, any entry added during the run (an answer), and the facts
    about a selected entry. With nothing selected, the whole bank (a rewrite from nothing would be empty)."""
    entries = state.get("entries") or []
    by_id = {e["id"]: e for e in entries}
    selected = [i for i in state.get("selected_ids") or [] if i in by_id]
    if not selected:
        return list(entries)
    initial, chosen = set(state.get("initial_ids") or []), set(selected)
    ids = list(selected)
    ids += [e["id"] for e in entries if e["id"] not in initial]
    ids += [e["id"] for e in entries if e.get("kind") == "fact" and e.get("parent_id") in chosen]
    return [by_id[i] for i in dict.fromkeys(ids)]


def remove_claims(draft: Draft | None, claims: list[str]) -> tuple[Draft, list[str]]:
    """The draft without `claims`, and the claims removed (each once). A claim whose text equals a bullet's or a
    skill's (whitespace aside) removes it; any other claim is a summary claim, so the summary sentences holding it
    (case-insensitive) go, or the whole summary when no single sentence does. Roles left with no bullets are dropped.
    The draft passed in is not changed."""
    out = copy.deepcopy(draft) if draft else {"summary": "", "roles": [], "skills": []}
    removed, seen = [], set()
    for claim in claims:
        key = _norm(claim)
        if not key or key in seen:
            continue
        seen.add(key)
        removed.append(claim)
        hit = False
        for role in out.get("roles") or []:
            kept = [b for b in role.get("bullets") or [] if _norm(b.get("text")) != key]
            hit = hit or len(kept) != len(role.get("bullets") or [])
            role["bullets"] = kept
        skills = [s for s in out.get("skills") or [] if _norm(s.get("text")) != key]
        hit = hit or len(skills) != len(out.get("skills") or [])
        out["skills"] = skills
        if not hit:
            summary = _norm(out.get("summary"))
            sentences = _SENTENCE_RE.split(summary) if summary else []
            kept = [s for s in sentences if key.casefold() not in s.casefold()]
            out["summary"] = " ".join(kept) if len(kept) < len(sentences) else ""
    out["roles"] = [r for r in out.get("roles") or [] if r.get("bullets")]
    return out, removed


def _finding_note(finding: dict, declined: set[str]) -> str:
    claim = finding.get("claim") or ""
    if finding.get("problem") == "conflict":
        entry = f"entry {finding['entry_id']}" if finding.get("entry_id") else "the bank"
        note = f'Fact-check: "{claim}" conflicts with {entry}. Follow the bank.'
    else:
        note = f'Fact-check: no bank entry supports "{claim}". Leave it out, or say only what the entries state.'
    if finding.get("question_id"):
        if finding.get("topic") in declined:
            note += " The person said they have no experience with this, so do not claim it."
        else:
            note += " The person answered a question about it; their answer is now in the bank, so follow it."
    return note


def _notes(state: TailorState) -> list[str]:
    """Rewrite notes: one line per fact-check finding, one per declined topic (on every rewrite), then the score's
    advice. Empty on a first rewrite with nothing declined."""
    declined = state.get("declined_topics") or []
    lines = [_finding_note(f, set(declined)) for f in state.get("findings") or []]
    lines += [f'The person said they have no experience with "{t}". Do not claim it.' for t in declined]
    lines += [f"Scoring advice: {a}" for a in state.get("advice") or []]
    return lines


def _draft_counts(draft: Draft | None) -> tuple[int, int, int]:
    roles = (draft or {}).get("roles") or []
    return len(roles), sum(len(r.get("bullets") or []) for r in roles), len((draft or {}).get("skills") or [])


# --- nodes ----------------------------------------------------------------------------------------

def select(state: TailorState) -> dict:
    entries = state.get("entries") or []
    ids = calls.select_entries(entries, state["posting"], visitor_id=state.get("visitor_id"))["entry_ids"]
    return {
        "selected_ids": ids,
        "initial_ids": state.get("initial_ids") or [e["id"] for e in entries],
        "last_step": _step("select", f"Picked {len(ids)} of {_plural(len(entries), 'entry', 'entries')}"),
    }


def find_gaps(state: TailorState) -> dict:
    questions = calls.find_gaps(state.get("entries") or [], state["posting"], visitor_id=state.get("visitor_id"))[
        "questions"
    ]
    summary = f"Found {_plural(len(questions), 'question')} to ask" if questions else "Found nothing to ask"
    return {"questions": questions, "last_step": _step("find_gaps", summary)}


def ask(state: TailorState) -> dict:
    questions = state.get("questions") or []
    answer = interrupt({"questions": questions})
    answer = answer if isinstance(answer, dict) else {}
    entries = answer.get("entries")
    if not isinstance(entries, list):
        entries = state.get("entries") or []
    entries = [e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)]
    declined = list(state.get("declined_topics") or [])
    for raw in answer.get("declined_topics") or []:
        topic = _topic(raw)
        if topic and topic not in declined:
            declined.append(topic)
    skipped = sum(1 for q in questions if q.get("topic") in declined)
    summary = f"Got answers to {len(questions) - skipped} of {_plural(len(questions), 'question')}"
    return {"entries": entries, "declined_topics": declined, "questions": [], "last_step": _step("ask", summary)}


def rewrite(state: TailorState) -> dict:
    notes = _notes(state)
    draft = calls.rewrite(_rewrite_entries(state), state["posting"], notes, visitor_id=state.get("visitor_id"))[
        "draft"
    ]
    rewrites = (state.get("rewrites") or 0) + 1
    roles, bullets, skills = _draft_counts(draft)
    summary = (f"Wrote draft {rewrites}: {_plural(roles, 'role')}, {_plural(bullets, 'bullet')}, "
               f"{_plural(skills, 'skill')}")
    return {"draft": draft, "notes": notes, "rewrites": rewrites, "advice": [], "last_step": _step("rewrite", summary)}


def fact_check(state: TailorState) -> dict:
    draft = state.get("draft") or {"summary": "", "roles": [], "skills": []}
    rewrites = state.get("rewrites") or 0
    raw = calls.fact_check(state.get("entries") or [], draft, visitor_id=state.get("visitor_id"))["findings"]
    findings = [{**f, "question_id": None, "topic": None} for f in raw]
    if rewrites >= MAX_REWRITES:
        draft, removed = remove_claims(draft, [f["claim"] for f in findings])
        summary = (f"Removed {_plural(len(removed), 'claim')} the bank doesn't support" if removed
                   else "Every claim traces to the bank")
        return {"draft": draft, "findings": findings, "removed": removed, "questions": [],
                "last_step": _step("fact_check", summary)}
    questions: list[Question] = []
    for i, finding in enumerate(findings, 1):
        if not finding.get("question") or len(questions) >= calls.MAX_QUESTIONS:
            continue
        question: Question = {
            "id": f"c{rewrites}-{i}",  # find_gaps ids are 12 hex characters, so these never collide
            "kind": "conflict",
            "topic": _topic(finding.get("claim")) or "conflict",
            "entry_id": finding.get("entry_id"),
            "text": finding["question"],
        }
        finding["question_id"], finding["topic"] = question["id"], question["topic"]
        questions.append(question)
    if not findings:
        summary = "Every claim traces to the bank"
    else:
        summary = f"Flagged {_plural(len(findings), 'claim')}"
        if questions:
            summary += f", {_plural(len(questions), 'question')} to ask"
    return {"findings": findings, "questions": questions, "last_step": _step("fact_check", summary)}


def score(state: TailorState) -> dict:
    result = calls.score(state.get("draft") or {"summary": "", "roles": [], "skills": []}, state["posting"],
                         visitor_id=state.get("visitor_id"), entries=_rewrite_entries(state))
    verdict = "good enough" if result["good_enough"] else "could be stronger"
    return {
        "match_score": result["match_score"],
        "good_enough": result["good_enough"],
        "advice": list(result["advice"]),
        "last_step": _step("score", f"Match score {result['match_score']} of 100, {verdict}"),
    }


def finish(state: TailorState) -> dict:
    rewrites = state.get("rewrites") or 0
    update: dict = {}
    if rewrites < MAX_REWRITES and state.get("findings"):
        # The first draft was good enough, but the fact-check flagged claims in it: they go, as after a last rewrite.
        draft, removed = remove_claims(state.get("draft"), [f["claim"] for f in state["findings"]])
        update = {"draft": draft, "removed": removed}
    removed = update.get("removed", state.get("removed") or [])
    summary = f"Finished after {_plural(rewrites, 'rewrite')}"
    if removed:
        summary += f", {_plural(len(removed), 'claim')} removed"
    return {**update, "last_step": _step("finish", summary)}


# --- routing -------------------------------------------------------------------------------------------

def _after_gaps(state: TailorState) -> str:
    return "ask" if state.get("questions") else "rewrite"


def _after_fact_check(state: TailorState) -> str:
    return "ask" if state.get("questions") and (state.get("rewrites") or 0) < MAX_REWRITES else "score"


def _after_score(state: TailorState) -> str:
    return "rewrite" if not state.get("good_enough") and (state.get("rewrites") or 0) < MAX_REWRITES else "finish"


def build(checkpointer):
    """The compiled graph. Production passes the Postgres saver from `checkpoints.open_saver()`; tests pass
    LangGraph's in-memory saver. Run it with `{"configurable": {"thread_id": <run id>}}`."""
    g = StateGraph(TailorState)
    for name, node in (("select", select), ("find_gaps", find_gaps), ("ask", ask), ("rewrite", rewrite),
                       ("fact_check", fact_check), ("score", score), ("finish", finish)):
        g.add_node(name, node)
    g.add_edge(START, "select")
    g.add_edge("select", "find_gaps")
    g.add_conditional_edges("find_gaps", _after_gaps, ["ask", "rewrite"])
    g.add_edge("ask", "rewrite")
    g.add_edge("rewrite", "fact_check")
    g.add_conditional_edges("fact_check", _after_fact_check, ["ask", "score"])
    g.add_conditional_edges("score", _after_score, ["rewrite", "finish"])
    g.add_edge("finish", END)
    return g.compile(checkpointer=checkpointer)
