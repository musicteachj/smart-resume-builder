"""The tailoring workflow as a LangGraph graph: select, find gaps, ask, rewrite, fact-check, score, finish.

    select -> find_gaps -> (questions? ask) -> rewrite -> fact_check -> (conflict questions? ask -> rewrite)
                                                                     -> score -> (not good enough? rewrite) -> finish

The model calls live in `calls.py`; this module only routes between them and keeps the state. Every call is looked
up on the `calls` module at run time, so tests can replace them.

Pauses. `ask` calls `interrupt({"questions": [...]})`. The run layer saves the person's answers to the bank, then
resumes with `Command(resume={"entries": [...], "declined_topics": [...], "declined_ids": [...], "answer_ids":
[...]})`: the refreshed bank (in `entry_dicts` shape), the gap topics the person said they have no experience with,
the id of every question they declined, and the id of every bank entry the person's answers saved in this run
(`runs.payload_from`). A declined question means something different for each kind:

    gap       no experience: its topic joins `declined_topics`, and the rewrite never claims it
    number    no figure: an `answer_notes` line says to add no new figure for it and keep the figures the bank states
    conflict  not settled: an `answer_notes` line says the bank stands, so correct or drop the claim

Only `declined_topics` feeds the "never claim it" rule. `ask` refreshes `entries`, records the declines and the
answer ids, adds each answered (not declined) conflict question to `fixed` (the claim, the question, its id and topic;
kept across pauses, since the next fact-check replaces `findings`), and clears `questions`; the next node is always
`rewrite`. On resume LangGraph runs `ask` again from its
start, so nothing before the `interrupt` call has a side effect.

The bank cap. Every call sees at most TAILOR_BANK_MAX_CHARS of bank (`calls._bounded`): each call cuts what it is
given to the cap itself. When the graph bounds the bank for a step, the entries the person's answers saved
(`answer_ids`) are placed first, so the graph's own bound never drops them; an entry that appeared during a pause any
other way (a refill from a résumé, a hand edit) is bounded like the rest. The preflight prices the most any call can
send (`stretch.input_bound`), so its price holds whatever the graph chooses.

The rewrite loop. At most MAX_REWRITES rewrites per run. Fact-check questions pause the run only before the last
rewrite; after it, every flagged claim is removed from the draft (never rewritten) and listed in `removed`. If the
score calls the first draft good enough while the fact-check still flagged claims, `finish` removes them the same
way, so no run ends with a claim the bank doesn't support. Only that removal comes after the score, so `finish` records
it in `removed_after_score` (the run layer's `score_before_removal`); a removal after the last rewrite comes before it.

Step summaries. Every node writes `last_step = {"step": <node name>, "summary": <one plain-English line>}` into the
state, so the run layer can stream "step finished" from each update. Summaries hold counts only: never posting,
bank, draft, or answer text.
"""

from __future__ import annotations

import copy
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import calls

MAX_REWRITES = 2
_TOPIC_CHARS = 40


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
    initial_ids: list[str]  # the bank's ids when the run started (a record; the cap keeps only `answer_ids`)
    answer_ids: list[str]  # the entries the person's answers saved, from each resume payload: placed first
    selected_ids: list[str]
    questions: list[Question]
    declined_topics: list[str]  # declined gap questions: no experience, never claim it
    answer_notes: list[str]  # declined number and conflict questions: a rewrite note each, on every rewrite
    notes: list[str]  # the notes the latest rewrite got
    shown_ids: list[str]  # the bounded entries the latest rewrite saw; its fact-check and score see the same
    draft: Draft | None
    findings: list[dict]  # the latest fact-check's: {"claim", "problem", "entry_id", "question", "question_id",
    # "topic", "declined"}; question_id and topic are set when that finding's question was put to the person, and
    # declined when the person declined it
    removed: list[str]  # claims taken out of the draft because the bank doesn't support them
    removed_after_score: bool  # set by `finish`: True when it removed claims, so the score saw a draft that had them
    fixed: list[dict]  # answered conflict questions, every pause so far: {"claim", "question", "question_id", "topic"}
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
        "answer_ids": [],
        "selected_ids": [],
        "questions": [],
        "declined_topics": [],
        "answer_notes": [],
        "notes": [],
        "shown_ids": [],
        "draft": None,
        "findings": [],
        "removed": [],
        "removed_after_score": False,
        "fixed": [],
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


def _answer_ids(state: TailorState) -> list[str]:
    """The entries the person's answers saved that are still in the bank: placed first (never dropped) when the graph
    bounds the bank; each call still cuts what it is given to the cap. Only these: an entry that appeared during a
    pause any other way is bounded like the rest. A checkpoint from before `answer_ids` existed has none, so its bank
    is simply bounded (it fails toward the cap)."""
    present = {e["id"] for e in state.get("entries") or []}
    return [i for i in dict.fromkeys(state.get("answer_ids") or []) if i in present]


def _rewrite_entries(state: TailorState) -> list[dict]:
    """What a rewrite cycle draws on: the selected entries, the entries the person's answers saved, the facts
    about a selected entry, and the parent of every fact in the set (a fact is never shown without it). With nothing
    selected, the whole bank (a rewrite from nothing would be empty)."""
    entries = state.get("entries") or []
    by_id = {e["id"]: e for e in entries}
    selected = [i for i in state.get("selected_ids") or [] if i in by_id]
    if not selected:
        return list(entries)
    chosen = set(selected)
    ids = list(selected)
    ids += _answer_ids(state)
    ids += [e["id"] for e in entries if e.get("kind") == "fact" and e.get("parent_id") in chosen]
    ids += [by_id[i]["parent_id"] for i in list(ids) if by_id[i].get("parent_id") in by_id]
    return [by_id[i] for i in dict.fromkeys(ids)]


def _cycle_entries(state: TailorState) -> list[dict]:
    """The one bounded set a rewrite cycle uses: `_rewrite_entries` cut to TAILOR_BANK_MAX_CHARS, keeping the answers.
    `rewrite` computes it and stores its ids in `shown_ids`; `fact_check` and `score` reuse those ids, so all three
    see the same entries (the bank can't change between them: a pause only comes after `fact_check`)."""
    entries = state.get("entries") or []
    if state.get("shown_ids"):
        by_id = {e["id"]: e for e in entries}
        return [by_id[i] for i in state["shown_ids"] if i in by_id]
    return calls._bounded(_rewrite_entries(state), selected_ids=state.get("selected_ids"),
                          keep_ids=_answer_ids(state))


def remove_claims(draft: Draft | None, claims: list) -> tuple[Draft, list[str]]:
    """The draft without `claims`, and the claims removed (each listed once; every finding's targets are removed even
    when two findings share a claim). A claim is a fact-check finding (a dict whose
    `targets` from `calls.resolve_claim` are removed as given) or a plain string (resolved here by its text, against
    the draft as it came in, so two claims about one line never spill onto another). A line target removes every
    bullet and skill with that text; a summary target removes the summary sentences holding it (case-insensitive), or
    the whole summary when no single sentence does. Roles left with no bullets are dropped. The draft passed in is not
    changed."""
    original = copy.deepcopy(draft) if draft else {"summary": "", "roles": [], "skills": []}
    out = copy.deepcopy(original)
    removed, seen = [], set()
    for item in claims:
        finding = item if isinstance(item, dict) else {"claim": item}
        claim = finding.get("claim") if isinstance(finding.get("claim"), str) else ""
        targets = finding.get("targets")
        key = _norm(claim)
        if key and key not in seen:  # each claim is listed once, but every finding's targets are removed
            seen.add(key)
            removed.append(claim)
        if not isinstance(targets, list):
            targets = calls.resolve_claim(claim, original) if key else []
        for target in targets:
            if not (isinstance(target, (list, tuple)) and len(target) == 2):
                continue
            kind, text = target
            if kind == "line":
                line = calls._claim_key(_norm(text))
                for role in out.get("roles") or []:
                    role["bullets"] = [b for b in role.get("bullets") or []
                                       if calls._claim_key(_norm(b.get("text"))) != line]
                out["skills"] = [s for s in out.get("skills") or []
                                 if calls._claim_key(_norm(s.get("text"))) != line]
            elif kind == "summary":
                sentences = calls.summary_sentences(out.get("summary") or "")
                kept = [s for s in sentences if _norm(text).casefold() not in s.casefold()]
                out["summary"] = " ".join(kept) if len(kept) < len(sentences) else ""
    out["roles"] = [r for r in out.get("roles") or [] if r.get("bullets")]
    return out, removed


def _finding_note(finding: dict) -> str:
    claim = finding.get("claim") or ""
    if finding.get("problem") == "conflict":
        entry = f"entry {finding['entry_id']}" if finding.get("entry_id") else "the bank"
        note = f'Fact-check: "{claim}" conflicts with {entry}. Follow the bank.'
    else:
        note = f'Fact-check: no bank entry supports "{claim}". Leave it out, or say only what the entries state.'
    if finding.get("question_id") and not finding.get("declined"):
        note += " The person answered a question about it; their answer is now in the bank, so follow it."
    return note


def _notes(state: TailorState) -> list[str]:
    """Rewrite notes: one line per fact-check finding (the first MAX_FINDINGS), one per declined topic and one per
    answer note (on every rewrite), then the score's advice. Empty on a first rewrite with nothing declined."""
    findings = (state.get("findings") or [])[: calls.MAX_FINDINGS]  # every finding is removed; ten become notes
    lines = [_finding_note(f) for f in findings]
    lines += [f'The person said they have no experience with "{t}". Do not claim it.'
              for t in state.get("declined_topics") or []]
    lines += list(state.get("answer_notes") or [])
    lines += [f"Scoring advice: {a}" for a in state.get("advice") or []]
    return lines


def _declined_note(question: dict, by_id: dict[str, dict], findings: list[dict]) -> str | None:
    """The rewrite note for a declined number or conflict question (a gap's topic is declined instead).

    A number question's entry is often a whole role, so the note names what the figure was for and says the figures
    the bank already states stay: "keep that entry qualitative" made the rewrite strip a role's existing figures."""
    if question.get("kind") == "number":
        entry = by_id.get(question.get("entry_id")) or {}
        title = _norm(entry.get("title"))
        topic = _norm(question.get("topic"))
        if topic and title:
            subject = f'"{topic}" under "{title}"'
        else:
            subject = f'"{topic or title}"' if topic or title else "this entry"
        return (f"The person has no figure for {subject}. Do not add a new figure for it; keep every figure the bank "
                "already states.")
    if question.get("kind") == "conflict":
        claim = next((f.get("claim") for f in findings if f.get("question_id") == question.get("id")), None)
        claim = _norm(claim) or question.get("topic") or ""
        return f'The person did not settle "{claim}". The bank stands: correct or drop that claim.'
    return None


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


def _questions_summary(questions: list[dict]) -> str:
    """What the find_gaps step found, by question kind in a fixed order: "1 gap, 2 missing numbers"."""
    words = (("gap", "gap", "gaps"), ("number", "missing number", "missing numbers"), ("conflict", "conflict", "conflicts"))
    parts = []
    for kind, one, many in words:
        n = sum(1 for q in questions if q.get("kind") == kind)
        if n:
            parts.append(_plural(n, one, many))
    return ", ".join(parts) or "No gaps found"


def find_gaps(state: TailorState) -> dict:
    entries = calls._bounded(state.get("entries") or [], selected_ids=state.get("selected_ids"),
                             keep_ids=_answer_ids(state))
    questions = calls.find_gaps(entries, state["posting"], visitor_id=state.get("visitor_id"))["questions"]
    return {"questions": questions, "last_step": _step("find_gaps", _questions_summary(questions))}


def ask(state: TailorState) -> dict:
    questions = state.get("questions") or []
    answer = interrupt({"questions": questions})
    answer = answer if isinstance(answer, dict) else {}
    entries = answer.get("entries")
    if not isinstance(entries, list):
        entries = state.get("entries") or []
    entries = [e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)]
    declined_ids = {i for i in answer.get("declined_ids") or [] if isinstance(i, str)}
    given = answer.get("answer_ids") if isinstance(answer.get("answer_ids"), list) else []
    answer_ids = list(dict.fromkeys([*(state.get("answer_ids") or []), *(i for i in given if isinstance(i, str))]))
    topics = [t for t in (_topic(raw) for raw in answer.get("declined_topics") or []) if t]
    declined = list(state.get("declined_topics") or [])
    notes = list(state.get("answer_notes") or [])
    findings = [dict(f) for f in state.get("findings") or []]
    by_id = {e["id"]: e for e in entries}
    # A declined question is one named in `declined_ids`; only a payload without them (an old one) names declined
    # questions by topic. Each is handled by its kind.
    if "declined_ids" in answer:
        skipped = [q for q in questions if q.get("id") in declined_ids]
    else:
        skipped = [q for q in questions if _topic(q.get("topic")) in topics]
    for question in skipped:
        if question.get("kind") == "gap":
            topics.append(_topic(question.get("topic")))
        else:
            note = _declined_note(question, by_id, findings)
            if note and note not in notes:
                notes.append(note)
        for finding in findings:
            if finding.get("question_id") == question.get("id"):
                finding["declined"] = True
    # A listed topic that names only a number or conflict question here belongs to that question: no "never claim".
    gaps = {_topic(q.get("topic")) for q in questions if q.get("kind") == "gap"}
    not_gaps = {_topic(q.get("topic")) for q in questions if q.get("kind") != "gap"} - gaps
    for topic in topics:
        if topic and topic not in declined and topic not in not_gaps:
            declined.append(topic)
    fixed = _fixed(state, questions, findings, {q.get("id") for q in skipped})
    summary = f"Got answers to {len(questions) - len(skipped)} of {_plural(len(questions), 'question')}"
    return {"entries": entries, "answer_ids": answer_ids, "declined_topics": declined, "answer_notes": notes,
            "findings": findings, "fixed": fixed, "questions": [], "last_step": _step("ask", summary)}


def _fixed(state: TailorState, questions: list[dict], findings: list[dict], skipped_ids: set) -> list[dict]:
    """`fixed` with this pause's answered conflict questions added (each question once): the claim its finding named,
    the question asked, its id and topic. The next fact-check replaces `findings`, so this is the only record of them.
    A checkpoint from before `fixed` existed starts from none."""
    fixed = [dict(f) for f in state.get("fixed") or [] if isinstance(f, dict)]
    seen = {f.get("question_id") for f in fixed}
    for question in questions:
        qid = question.get("id")
        if question.get("kind") != "conflict" or qid in skipped_ids or qid in seen:
            continue
        finding = next((f for f in findings if f.get("question_id") == qid), None)
        claim = _norm(finding.get("claim")) if finding else ""
        if claim:
            fixed.append({"claim": claim, "question": _norm(question.get("text")), "question_id": qid,
                          "topic": _norm(question.get("topic"))})
            seen.add(qid)
    return fixed


def rewrite(state: TailorState) -> dict:
    notes = _notes(state)
    shown = _cycle_entries({**state, "shown_ids": []})  # a new cycle: bound the current bank afresh
    draft = calls.rewrite(shown, state["posting"], notes, visitor_id=state.get("visitor_id"))["draft"]
    rewrites = (state.get("rewrites") or 0) + 1
    roles, bullets, skills = _draft_counts(draft)
    summary = (f"Wrote draft {rewrites}: {_plural(roles, 'role')}, {_plural(bullets, 'bullet')}, "
               f"{_plural(skills, 'skill')}")
    return {"draft": draft, "notes": notes, "rewrites": rewrites, "advice": [], "shown_ids": [e["id"] for e in shown],
            "last_step": _step("rewrite", summary)}


def fact_check(state: TailorState) -> dict:
    draft = state.get("draft") or {"summary": "", "roles": [], "skills": []}
    rewrites = state.get("rewrites") or 0
    raw = calls.fact_check(_cycle_entries(state), draft, visitor_id=state.get("visitor_id"))["findings"]
    findings = [{**f, "question_id": None, "topic": None} for f in raw]
    if rewrites >= MAX_REWRITES:
        draft, removed = remove_claims(draft, findings)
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
                         visitor_id=state.get("visitor_id"), entries=_cycle_entries(state))
    verdict = "good enough" if result["good_enough"] else "could be stronger"
    return {
        "match_score": result["match_score"],
        "good_enough": result["good_enough"],
        "advice": list(result["advice"]),
        "last_step": _step("score", f"Match score {result['match_score']} of 100, {verdict}"),
    }


def finish(state: TailorState) -> dict:
    rewrites = state.get("rewrites") or 0
    update: dict = {"removed_after_score": False}
    if rewrites < MAX_REWRITES and state.get("findings"):
        # The first draft was good enough, but the fact-check flagged claims in it: they go, as after a last rewrite.
        # The score was given to the draft before this, so the run layer says it was scored with them.
        draft, removed = remove_claims(state.get("draft"), state["findings"])
        update = {"draft": draft, "removed": removed, "removed_after_score": bool(removed)}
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
