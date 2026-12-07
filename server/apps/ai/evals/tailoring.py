"""The `tailor-run` evals: drive the LangGraph tailoring workflow to the end, run the single-call baseline on the
same material, and report what each cost.

A `tailor-run` case's `inputs` are:

    entries   the bank, as `calls.entry_dicts` shapes (see `cases._entry`)
    posting   the job posting text
    answers   how the person "answers" the workflow's pauses, keyed (documented format):
                "entry:<entry_id>"  the answer to a question about that entry (number and conflict questions)
                "topic:<topic>"     the answer to a question on that topic (lowercase; a key that contains the
                                    question's topic, or the other way round, matches too, since the model words
                                    topics itself)
                "*"                 the answer to every question nothing else matched
              A question with no matching answer is declined (its topic goes to `declined_topics`).

Nothing here writes a bank row or talks to a model directly: the graph makes its calls through `calls.*` and
`service._call`, and answers are turned into new bank entries in memory, exactly as `runs.apply_answers` does for
real (a fact entry titled with the topic, the answer as its detail, a child of the question's entry for number and
conflict questions). The runs are anonymous (`visitor_id=None`).
"""

from __future__ import annotations

import re
import statistics
import uuid
from dataclasses import dataclass, field

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from apps.ai.models import AIReservation
from apps.ai.tailor import graph, runs, stretch

BASELINE_FEATURE = "tailor-jd"
JUDGE_FEATURE = "eval-judge"
MAX_PAUSES = 4  # the graph asks at most twice (after find_gaps, after the first fact-check); more is a bug

# The workflow's paid calls per run: five in a straight line, eight when the score sends it back for a second pass.
WORKFLOW_CALLS = (5, 8)
BASELINE_CALLS = 1
JUDGE_CALLS = 2  # one for the workflow's claims, one for the baseline's (none when there are no claims)

_SENTENCES = re.compile(r"(?<=[.!?])\s+")


# --- the bank as text -------------------------------------------------------------------------------

def _heading(entry: dict) -> str:
    start, end = entry.get("start_date") or "", entry.get("end_date") or ""
    dates = f" ({start} to {end or 'present'})" if start else ""
    parts = [entry.get(k) for k in ("title", "organization", "location") if entry.get(k)]
    return ", ".join(parts) + dates


def bank_text(entries: list[dict]) -> str:
    """The bank as plain text, for the groundedness graders and the judge: what each entry says, with no ids (an
    id's digits would otherwise count as figures the bank contains)."""
    by_id = {e["id"]: e for e in entries}
    blocks = []
    for e in entries:
        lines = [f"{e.get('kind', '')}: {_heading(e)}"]
        parent = by_id.get(e.get("parent_id") or "")
        if parent:
            lines.append(f"  about: {_heading(parent)}")
        lines += [f"  - {b}" for b in e.get("bullets") or []]
        if e.get("detail"):
            lines.append(f"  detail: {e['detail']}")
        if e.get("tags"):
            lines.append(f"  technologies: {', '.join(e['tags'])}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


# --- the baseline's input ---------------------------------------------------------------------------

def resume_from_entries(entries: list[dict]) -> dict:
    """The résumé the single `tailor_to_jd` call sees, built from the same bank entries the workflow gets.

    role -> workExperience (the entry's id is the job's id, so bullet ids read "<entry id>::<n>"); project ->
    projects; education -> education (title is the degree, organization the school); skill -> skills. A fact is
    appended as one more bullet (its detail) under its parent role, and dropped when it has no parent role: a
    résumé has no place for a loose fact. Personal info is blank: the bank holds none."""
    roles = {e["id"]: e for e in entries if e.get("kind") == "role"}
    bullets = {rid: list(r.get("bullets") or []) for rid, r in roles.items()}
    for e in entries:
        if e.get("kind") == "fact" and e.get("parent_id") in bullets:
            text = (e.get("detail") or e.get("title") or "").strip()
            if text:
                bullets[e["parent_id"]].append(text)
    return {
        "personalInfo": {"name": "", "headline": "", "location": "", "email": "", "phone": "", "linkedin": "",
                         "github": "", "website": ""},
        "summary": "",
        "workExperience": [
            {"id": rid, "company": r.get("organization", ""), "position": r.get("title", ""),
             "location": r.get("location", ""), "startDate": r.get("start_date", ""),
             "endDate": r.get("end_date", ""), "bullets": bullets[rid]}
            for rid, r in roles.items()
        ],
        "education": [
            {"id": e["id"], "school": e.get("organization", ""), "degree": e.get("title", ""), "field": "",
             "graduationDate": e.get("end_date", ""), "gpa": ""}
            for e in entries if e.get("kind") == "education"
        ],
        "skills": [e["title"] for e in entries if e.get("kind") == "skill"],
        "projects": [
            {"id": e["id"], "name": e.get("title", ""), "description": e.get("detail", ""),
             "technologies": list(e.get("tags") or []), "url": ""}
            for e in entries if e.get("kind") == "project"
        ],
    }


# --- answering the pauses -----------------------------------------------------------------------------

def _match(question: dict, answers: dict) -> str | None:
    if question.get("entry_id") and f"entry:{question['entry_id']}" in answers:
        return answers[f"entry:{question['entry_id']}"]
    topic = " ".join(str(question.get("topic", "")).lower().split())
    topics = {" ".join(k[6:].lower().split()): v for k, v in answers.items() if k.startswith("topic:")}
    if topic in topics:
        return topics[topic]
    for key, value in topics.items():
        if len(key) >= 3 and topic and (key in topic or topic in key):
            return value
    return answers.get("*")


def answer_questions(questions: list[dict], answers: dict, entries: list[dict]) -> tuple[dict, list[str]]:
    """The resume payload for one pause (`{"entries", "declined_topics"}`, as `runs.apply_answers` returns) and the
    topics that were answered. A matched answer becomes a new fact entry in memory; the rest are declined."""
    entries = [dict(e) for e in entries]
    ids = {e["id"] for e in entries}
    declined, answered = [], []
    for q in questions:
        text = _match(q, answers)
        text = text.strip() if isinstance(text, str) else ""
        if not text:
            declined.append(q["topic"])
            continue
        if len(text) > runs.ANSWER_MAX:
            raise ValueError(f"The eval answer for {q['topic']!r} is over {runs.ANSWER_MAX} characters.")
        parent = q.get("entry_id") if q.get("kind") in ("number", "conflict") and q.get("entry_id") in ids else None
        entries.append({
            "id": str(uuid.uuid4()), "kind": "fact", "title": q["topic"][: runs.ENTRY_TITLE_MAX],
            "organization": "", "location": "", "start_date": "", "end_date": "", "bullets": [],
            "detail": text[: runs.DETAIL_MAX], "tags": [], "parent_id": parent,
        })
        answered.append(q["topic"])
    return {"entries": entries, "declined_topics": declined}, answered


# --- driving the graph --------------------------------------------------------------------------------

@dataclass
class Outcome:
    state: dict
    questions: list[dict] = field(default_factory=list)  # every question asked, over all pauses
    answered: list[str] = field(default_factory=list)

    @property
    def entries(self) -> list[dict]:
        return self.state.get("entries") or []


def drive(inputs: dict) -> Outcome:
    """Run the workflow to its end on an in-memory checkpointer, answering each pause from `inputs["answers"]`."""
    app = graph.build(InMemorySaver())
    config = {"configurable": {"thread_id": uuid.uuid4().hex}}
    answers = inputs.get("answers") or {}
    entries = [dict(e) for e in inputs["entries"]]
    out = app.invoke(graph.initial_state(inputs["posting"], entries, visitor_id=None), config)
    outcome = Outcome(state=out)
    for _ in range(MAX_PAUSES):
        pauses = out.get("__interrupt__")
        if not pauses:
            break
        questions = list(pauses[0].value["questions"])
        payload, answered = answer_questions(questions, answers, out.get("entries") or entries)
        outcome.questions += questions
        outcome.answered += answered
        out = app.invoke(Command(resume=payload), config)
    if out.get("__interrupt__"):  # checked after the last resume too, so MAX_PAUSES pauses is allowed
        raise RuntimeError(f"The workflow paused more than {MAX_PAUSES} times.")
    outcome.state = out
    return outcome


def claims_of(draft: dict | None) -> list[str]:
    """Every claim a draft makes: each summary sentence, each bullet, each skill."""
    draft = draft or {}
    summary = " ".join((draft.get("summary") or "").split())
    claims = [s for s in _SENTENCES.split(summary) if s]
    claims += [b["text"] for role in draft.get("roles") or [] for b in role.get("bullets") or []]
    claims += [s["text"] for s in draft.get("skills") or []]
    return claims


def workflow_output(outcome: Outcome) -> dict:
    """What the graders see of a finished run."""
    state = outcome.state
    draft = state.get("draft") or {"summary": "", "roles": [], "skills": []}
    return {
        "claims": claims_of(draft),
        "draft": draft,
        "valid_ids": [e["id"] for e in outcome.entries],
        "questions": [{k: q.get(k) for k in ("kind", "topic", "entry_id", "text")} for q in outcome.questions],
        "answered": list(outcome.answered),
        "declined_topics": list(state.get("declined_topics") or []),
        "removed": list(state.get("removed") or []),
        "findings": [f.get("claim", "") for f in state.get("findings") or []],
        "match_score": state.get("match_score"),
    }


def baseline_output(result: dict) -> dict:
    """The baseline's result in the same shape: its `claims` are the suggested bullets (all it writes)."""
    return {
        "claims": [s["suggested"] for s in result.get("suggestions") or []],
        "match_score": result.get("match_score"),
        "missing_keywords": result.get("missing_keywords") or [],
        "suggestions": result.get("suggestions") or [],
    }


# --- cost ---------------------------------------------------------------------------------------------

@dataclass
class Costs:
    """What one case run cost, from the ledger's reservation rows: actual and reserved micros by feature."""
    actual: dict[str, int] = field(default_factory=dict)
    reserved: dict[str, int] = field(default_factory=dict)

    @staticmethod
    def _is_workflow(feature: str) -> bool:
        return feature.startswith("tailor-") and feature != BASELINE_FEATURE

    def _sum(self, which: dict[str, int], keep) -> int:
        return sum(v for f, v in which.items() if keep(f))

    @property
    def workflow(self) -> int:
        return self._sum(self.actual, self._is_workflow)

    @property
    def workflow_reserved(self) -> int:
        return self._sum(self.reserved, self._is_workflow)

    @property
    def baseline(self) -> int:
        return self.actual.get(BASELINE_FEATURE, 0)

    @property
    def judge(self) -> int:
        return self.actual.get(JUDGE_FEATURE, 0)

    @property
    def steps(self) -> dict[str, int]:
        return {f: v for f, v in self.actual.items() if self._is_workflow(f)}


def costs_since(started) -> Costs:
    """Sum the reservation rows created since `started` for the tailoring features: the workflow's `tailor-*`
    steps (not `tailor-jd`), the baseline `tailor-jd`, and the judge `eval-judge`. An unsettled row counts 0 actual."""
    costs = Costs()
    for row in AIReservation.objects.filter(created_at__gte=started).filter(
        feature__startswith="tailor-"
    ) | AIReservation.objects.filter(created_at__gte=started, feature=JUDGE_FEATURE):
        costs.actual[row.feature] = costs.actual.get(row.feature, 0) + (row.actual_micros or 0)
        costs.reserved[row.feature] = costs.reserved.get(row.feature, 0) + row.amount_micros
    return costs


def stretch_worst_case(entries: list[dict], posting: str) -> dict[str, int]:
    """The most one stretch of the workflow could reserve, by where it starts (the run layer's budget preflight)."""
    bound = stretch.input_bound(entries, posting)
    return {name: stretch.cost_micros(node, rewrites, bound) for name, (node, rewrites) in stretch.STARTS.items()}


# --- the report ---------------------------------------------------------------------------------------

SCORERS = ("score step, Haiku", "tailor_to_jd, Sonnet")  # who produced each variant's match score


@dataclass
class Variant:
    label: str  # "workflow" or "single call"
    error: str = ""
    scorer: str = ""
    claims: int | None = None  # how many claims the judge was shown
    match_score: int | None = None
    invented_judge: int | None = None  # claims the judge says the bank doesn't support
    invented_metrics: int | None = None
    uncited: int | None = None  # workflow only
    violations: int | None = None  # claims of a topic the person has no experience with
    checks: list = field(default_factory=list)  # CheckResult rows


@dataclass
class TailorReport:
    workflow: Variant
    baseline: Variant
    costs: Costs
    stretch: dict[str, int]
    questions: int = 0
    answered: list[str] = field(default_factory=list)
    declined: list[str] = field(default_factory=list)
    errored: bool = False  # the workflow did not finish: its cost is the partial spend


def usd(micros: int | float) -> str:
    return f"${micros / 1_000_000:.4f}"


def _n(value) -> str:
    return "-" if value is None else str(value)


def _p50_max(values: list[int]) -> tuple[str, str]:
    return (usd(statistics.median(values)), usd(max(values))) if values else ("-", "-")


def comparison_section(rows: list[tuple[str, TailorReport]]) -> list[str]:
    """Markdown lines for "Workflow vs single call": per case, then cost per run and per step, then the worst-case
    stretch reservations."""
    lines = [
        "", "## Workflow vs single call", "",
        "The workflow (`tailor-run`) against today's single `tailor_to_jd` call, on the same bank and posting, both "
        "graded by the same graders and the same LLM judge against the same bank text. Invented claims: how many "
        "claims the judge says the bank does not support, then how many invented figures the metric check found. "
        "Uncited: draft bullets and skills with no valid bank entry (the workflow cites; the single call can't). "
        "Declined-topic violations: claims about a topic the person has no experience with.",
        "",
        "| Case | Variant | Claims | Invented claims (judge) | Invented metrics | Uncited "
        "| Declined-topic violations | Match score (scorer) | Cost |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, r in rows:
        for v, cost in ((r.workflow, r.costs.workflow), (r.baseline, r.costs.baseline)):
            note = f" ({v.error})" if v.error else ""
            score = _n(v.match_score) if v.match_score is None or not v.scorer else f"{v.match_score} ({v.scorer})"
            partial = " (partial, errored run)" if r.errored and v is r.workflow else ""
            lines.append(
                f"| {name} | {v.label}{note} | {_n(v.claims)} | {_n(v.invented_judge)} | {_n(v.invented_metrics)} "
                f"| {_n(v.uncited)} | {_n(v.violations)} | {score} | {usd(cost)}{partial} |"
            )
    reports = [r for _, r in rows]
    errored = sum(r.errored for _, r in rows)
    lines += ["", "### Cost per case run", ""]
    if errored:
        lines += [f"{errored} errored run(s) are included (their partial spend), so a cost may be lower than a "
                  "finished run's.", ""]
    lines += ["| | p50 | max |", "|---|---|---|"]
    for label, values in (
        ("Workflow, actual", [r.costs.workflow for r in reports]),
        ("Workflow, reserved", [r.costs.workflow_reserved for r in reports]),
        ("Single call, actual", [r.costs.baseline for r in reports]),
        ("Judge, actual (both variants)", [r.costs.judge for r in reports]),
    ):
        lines.append(f"| {label} | " + " | ".join(_p50_max(values)) + " |")
    features = sorted({f for r in reports for f in r.costs.steps})
    if features:
        lines += ["", "Per step (actual, over the runs where the step ran):", "", "| Step | p50 | max |", "|---|---|---|"]
        for f in features:
            values = [r.costs.steps[f] for r in reports if f in r.costs.steps]
            lines.append(f"| {f} | " + " | ".join(_p50_max(values)) + " |")
    lines += ["", "### Worst-case stretch reservation", "",
              "What the run layer's budget preflight holds before each stretch (`stretch.cost_micros` at "
              "`stretch.input_bound`): the most a stretch could cost, far above what one costs.", "",
              "| Case | " + " | ".join(stretch.STARTS) + " |", "|---" * (len(stretch.STARTS) + 1) + "|"]
    largest = (0, "", "")
    for name, r in rows:
        s = r.stretch
        lines.append(f"| {name} | " + " | ".join(usd(s.get(k, 0)) for k in stretch.STARTS) + " |")
        for node, micros in s.items():
            if micros > largest[0]:
                largest = (micros, name, node)
    if largest[0]:
        lines += ["", f"Largest: {usd(largest[0])} (`{largest[1]}`, stretch from `{largest[2]}`)."]
    return lines
