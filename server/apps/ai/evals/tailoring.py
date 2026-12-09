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
              A question with no matching answer is declined, as `runs.apply_answers` treats an answer with no
              experience: a declined gap's topic goes to `declined_topics`, a declined number or conflict question
              only to `declined_ids`.

Nothing here writes a bank row or talks to a model directly: the graph makes its calls through `calls.*` and
`service._call`, and answers are turned into new bank entries in memory with the same helpers `runs.apply_answers`
uses for real (`runs.answer_fact`, `runs.answer_record`, `runs.payload_from`): the same title, detail, parent, and
source note. The runs are anonymous (`visitor_id=None`).
"""

from __future__ import annotations

import re
import statistics
import uuid
from dataclasses import dataclass, field

from django.utils import timezone
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from apps.ai.models import AIReservation
from apps.ai.tailor import graph, runs, stretch
from apps.bank.models import BankEntry

BASELINE_FEATURE = "tailor-jd"
JUDGE_FEATURE = "eval-judge"
MAX_PAUSES = 4  # the graph asks at most twice (after find_gaps, after the first fact-check); more is a bug

# The workflow's paid calls per run: five in a straight line, eight when the score sends it back for a second pass.
WORKFLOW_CALLS = (5, 8)
BASELINE_CALLS = 1
# One for the workflow's claims, one for the baseline's (none when there are no claims). The judge sends at most
# `judge.MAX_CLAIMS_SENT` (80) claims per call, so a side with more claims takes more calls; no case comes near it.
JUDGE_CALLS = 2
# A tailor-run case runs this many times unless --repeat says otherwise: one run of a multi-step workflow is
# anecdote, so the scorecard reports p50 / max over the repeats.
TAILOR_RUN_REPEAT = 3
# What a full live run of every tailor-run case, repeated, costs, from the measured per-step costs in
# docs/evals/tailoring-scorecard.md (see the Fix D report); the listing prints it.
BUDGET_NOTE = ("A full tailor-run live run needs about $1 to $2.70 of today's pacing allowance (AI_MONTHLY_BUDGET_USD, "
               "AI_PACING_MULTIPLIER); use a one-command budget override or split it by --case.")

_SENTENCES = re.compile(r"(?<=[.!?])\s+")
_KIND_RANK = {kind: rank for rank, kind in enumerate(BankEntry.KIND_ORDER)}


def _new_id() -> str:
    """The id of a fact an answer adds (a function, so a test can fix it)."""
    return str(uuid.uuid4())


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
    résumé has no place for a loose fact. Personal info is blank: the bank holds none.

    So loose facts (no parent, or a parent that is not a role) are never passed to the single call, and its grading
    must not include them: the single call is graded against `single_call_bank(entries)`, exactly what this
    résumé carried."""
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


def single_call_bank(entries: list[dict]) -> list[dict]:
    """The bank the single call is graded against: the entries `resume_from_entries` put in its résumé, which is every
    entry except a fact that has no role as its parent."""
    roles = {e["id"] for e in entries if e.get("kind") == "role"}
    return [e for e in entries if e.get("kind") != "fact" or e.get("parent_id") in roles]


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


def in_bank_order(entries: list[dict]) -> list[dict]:
    """The entries in the order the bank hands them to a run (`runs.bank_entries`): by kind, then as listed (the
    case's order stands in for `position`, and an answer is always the newest entry)."""
    return sorted(entries, key=lambda e: _KIND_RANK.get(e.get("kind"), len(_KIND_RANK)))


def answer_questions(questions: list[dict], answers: dict, entries: list[dict], *,
                     job_title: str) -> tuple[dict, list[dict]]:
    """The resume payload for one pause, built as `runs.apply_answers` builds it (the same helpers from `runs`), and
    the facts the answers became.

    A matched answer is a "yes" with that text; a question with no matching answer is declined. A yes becomes a fact
    with the same title, detail, and source note `apply_answers` saves (`runs.answer_fact`), under the same parent
    (a number or conflict question's entry; an answer about a fact goes to that fact's own parent). The payload
    (`runs.payload_from`) lists only declined gap topics as `declined_topics` and every declined question in
    `declined_ids`, so a declined number or conflict question becomes its own rewrite note, never "don't claim it",
    and the facts' ids as `answer_ids`, the only entries the graph places first when it bounds the bank. (The real
    payload lists the answers of every pause so far and this one lists this pause's; the graph adds each payload's
    ids to the ones it already holds, so the two come to the same set.)
    Each returned fact is `{"question_id", "topic", "entry", "source_note"}` (the entry is the bank's one dict shape,
    which has no source note; the note is kept here for the report)."""
    entries = [dict(e) for e in entries]
    by_id = {e["id"]: e for e in entries}
    day = timezone.localdate()
    recorded, facts = {}, []
    for q in questions:
        text = _match(q, answers)
        text = text.strip() if isinstance(text, str) else ""
        if len(text) > runs.ANSWER_MAX:
            raise ValueError(f"The eval answer for {q['topic']!r} is over {runs.ANSWER_MAX} characters.")
        saved_id = None
        if text:
            parent_id = runs.answer_parent_id(q)
            parent = by_id.get(str(parent_id)) if parent_id else None
            if parent is not None and parent.get("kind") == "fact":
                parent = by_id.get(parent.get("parent_id") or "")  # as apply_answers: the fact's own entry, or none
            fields = runs.answer_fact(q, text, parent.get("title") if parent else None, job_title=job_title, day=day)
            saved_id = _new_id()
            entry = {
                "id": saved_id, "kind": "fact", "title": fields["title"], "organization": "", "location": "",
                "start_date": "", "end_date": "", "bullets": [], "detail": fields["detail"], "tags": [],
                "parent_id": parent["id"] if parent else None,
            }
            entries.append(entry)
            by_id[saved_id] = entry
            facts.append({"question_id": q["id"], "topic": q.get("topic") or "", "entry": entry,
                          "source_note": fields["source_note"]})
        recorded[q["id"]] = runs.answer_record(q, bool(text), text, saved_id)
    return runs.payload_from(questions, recorded, in_bank_order(entries)), facts


# --- driving the graph --------------------------------------------------------------------------------

@dataclass
class Outcome:
    state: dict
    questions: list[dict] = field(default_factory=list)  # every question asked, over all pauses
    facts: list[dict] = field(default_factory=list)  # the facts the answers became (see `answer_questions`)
    first_draft: dict | None = None  # the first rewrite's draft, before any fact-check, answer, or removal

    @property
    def entries(self) -> list[dict]:
        return self.state.get("entries") or []

    @property
    def answered(self) -> list[str]:
        return [f["topic"] for f in self.facts]


def drive(inputs: dict) -> Outcome:
    """Run the workflow to its end on an in-memory checkpointer, answering each pause from `inputs["answers"]`."""
    app = graph.build(InMemorySaver())
    config = {"configurable": {"thread_id": uuid.uuid4().hex}}
    answers = inputs.get("answers") or {}
    job_title = runs.job_title_from(inputs["posting"])
    entries = in_bank_order([dict(e) for e in inputs["entries"]])
    out = app.invoke(graph.initial_state(inputs["posting"], entries, visitor_id=None), config)
    outcome = Outcome(state=out)
    for _ in range(MAX_PAUSES):
        pauses = out.get("__interrupt__")
        if not pauses:
            break
        questions = list(pauses[0].value["questions"])
        payload, facts = answer_questions(questions, answers, out.get("entries") or entries, job_title=job_title)
        outcome.questions += questions
        outcome.facts += facts
        out = app.invoke(Command(resume=payload), config)
    if out.get("__interrupt__"):  # checked after the last resume too, so MAX_PAUSES pauses is allowed
        raise RuntimeError(f"The workflow paused more than {MAX_PAUSES} times.")
    outcome.state = out
    outcome.first_draft = first_draft(app, config)
    return outcome


def first_draft(app, config) -> dict | None:
    """The draft the first rewrite wrote, read back from the checkpoint history (newest first): the oldest checkpoint
    holding a draft with one rewrite done. None when there is no history (a test double)."""
    history = getattr(app, "get_state_history", None)
    found = None
    for snap in history(config) if history else ():
        values = snap.values or {}
        if values.get("rewrites") == 1 and values.get("draft"):
            found = values["draft"]
    return found


def _sentences(text) -> list[str]:
    text = " ".join(text.split()) if isinstance(text, str) else ""
    return [s for s in _SENTENCES.split(text) if s]


def _key(text) -> str:
    """A line compared word for word: case, spacing, and a final period don't count."""
    return " ".join(text.split()).casefold().rstrip(".") if isinstance(text, str) else ""


def _bank_lines(entries: list[dict]) -> set[str]:
    return {_key(t) for e in entries for t in [*(e.get("bullets") or []), e.get("detail") or ""] if _key(t)}


def claim_items(draft: dict | None, entries: list[dict]) -> list[dict]:
    """Every claim a draft makes, with its place on the résumé: each summary sentence, each bullet (with its job's
    heading from the bank: title, employer, location, dates), each skill. `{"section", "role", "text"}`, and never
    the draft's citations: the judge grades both sides from the same kind of list. A bullet also says whether it is
    `rewritten`: False when its text is a bank bullet or detail word for word (`_key`), so the comparison can set the
    workflow's rewritten bullets against the single call's suggestions, which are all rewrites."""
    draft = draft or {}
    by_id = {e["id"]: e for e in entries}
    copied = _bank_lines(entries)
    items = [{"section": "summary", "role": "", "text": s} for s in _sentences(draft.get("summary"))]
    for role in draft.get("roles") or []:
        entry = by_id.get(role.get("entry_id"))
        heading = _heading(entry) if entry else ""
        items += [{"section": "bullet", "role": heading, "text": b["text"], "rewritten": _key(b["text"]) not in copied}
                  for b in role.get("bullets") or []]
    items += [{"section": "skill", "role": "", "text": s["text"]} for s in draft.get("skills") or []]
    return items


def workflow_output(outcome: Outcome) -> dict:
    """What the graders see of a finished run."""
    state = outcome.state
    draft = state.get("draft") or {"summary": "", "roles": [], "skills": []}
    items = claim_items(draft, outcome.entries)
    return {
        "claims": [i["text"] for i in items],
        "claim_items": items,
        "draft": draft,
        "valid_ids": [e["id"] for e in outcome.entries],
        "answer_ids": [f["entry"]["id"] for f in outcome.facts],
        "questions": [{k: q.get(k) for k in ("kind", "topic", "entry_id", "text")} for q in outcome.questions],
        "answered": list(outcome.answered),
        "declined_topics": list(state.get("declined_topics") or []),
        "removed": list(state.get("removed") or []),
        "first_draft_claims": len(claim_items(outcome.first_draft, outcome.entries)) if outcome.first_draft else None,
        "findings": [f.get("claim", "") for f in state.get("findings") or []],
        "match_score": state.get("match_score"),
    }


def baseline_output(result: dict, entries: list[dict]) -> dict:
    """The single call's result in the same shape. Its claims are what it writes about the person: its summary
    sentences, if it returns a summary, then each suggested bullet under the job it belongs to (the bullet id is
    "<role entry id>::<n>", see `resume_from_entries`)."""
    by_id = {e["id"]: e for e in entries}
    items = [{"section": "summary", "role": "", "text": s} for s in _sentences(result.get("summary"))]
    for s in result.get("suggestions") or []:
        entry = by_id.get(str(s.get("bullet_id") or "").rsplit("::", 1)[0])
        # `service._normalize_tailor` drops a suggestion that leaves its bullet unchanged, so each one is a rewrite.
        items.append({"section": "bullet", "role": _heading(entry) if entry else "", "text": s["suggested"],
                      "rewritten": True})
    return {
        "claims": [i["text"] for i in items],
        "claim_items": items,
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
    bank_entries: int | None = None  # the size of the bank this side was graded against
    bank_text: str = ""  # that bank as the judge saw it (`bank_text`), for the appendix
    first_draft_claims: int | None = None  # workflow only: claims in its first draft, before checks and removals
    claims: int | None = None  # claims graded: summary sentences, bullets, and skills it wrote
    bullets: int | None = None  # of those, bullets
    rewritten_bullets: int | None = None  # bullets not copied word for word from the bank
    unsupported: int | None = None  # claims the judge says the bank doesn't back up (None: the judge didn't answer)
    unsupported_bullets: int | None = None
    unsupported_rewritten: int | None = None
    unsettled: int | None = None  # claims that pick one side where the bank disagrees with itself (not unsupported)
    findings: list[dict] = field(default_factory=list)  # the judge's (see `judge.normalize`), unsettled included
    verdicts: list[dict] = field(default_factory=list)  # every judged claim with its verdict, for the appendix
    match_score: int | None = None
    invented_metrics: int | None = None
    removed: list[str] | None = None  # workflow only: claims its own fact-check took out of the final draft
    violations: int | None = None  # claims of a topic the person has no experience with, or a word ruled out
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


def _pm(values: list) -> str:
    """p50 / max of the values that are known, or "-"."""
    values = [v for v in values if v is not None]
    return f"{statistics.median(values):g} / {max(values)}" if values else "-"


def _rate(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "-"


def _span(values: list) -> str:
    values = [v for v in values if v is not None]
    if not values:
        return "-"
    return str(values[0]) if min(values) == max(values) else f"{min(values)} to {max(values)}"


def _sum(values: list) -> str:
    values = [v for v in values if v is not None]
    return str(sum(values)) if values else "-"


@dataclass
class _Totals:
    runs: int = 0
    pooled: int = 0
    claims: int = 0
    unsupported: int = 0
    unsettled: int = 0
    bullets: int = 0
    unsupported_bullets: int = 0
    rewritten: int = 0
    unsupported_rewritten: int = 0
    metrics: int = 0
    removed: int | None = None
    per_run: list[int] = field(default_factory=list)  # unsupported claims in each pooled run

    @classmethod
    def of(cls, variants: list[Variant], runs: int) -> _Totals:
        """Totals over `variants` (one per pooled case run, every one judged)."""
        t = cls(runs=runs, pooled=len(variants))
        for v in variants:
            if v.removed is not None:
                t.removed = (t.removed or 0) + len(v.removed)
            t.claims += v.claims or 0
            t.unsupported += v.unsupported or 0
            t.unsettled += v.unsettled or 0
            t.bullets += v.bullets or 0
            t.unsupported_bullets += v.unsupported_bullets or 0
            t.rewritten += v.rewritten_bullets or 0
            t.unsupported_rewritten += v.unsupported_rewritten or 0
            t.metrics += v.invented_metrics or 0
            t.per_run.append(v.unsupported or 0)
        return t


def _sides(reports: list[TailorReport]) -> list[tuple[str, list[Variant], list[int]]]:
    return [("workflow", [r.workflow for r in reports], [r.costs.workflow for r in reports]),
            ("single call", [r.baseline for r in reports], [r.costs.baseline for r in reports])]


def _judge_line() -> str:
    """Which model judged, and what that means when it is the fact-check's model."""
    from django.conf import settings

    judge_model, check_model = settings.AI_MODEL_EVAL_JUDGE, settings.AI_MODEL_TAILOR
    line = f"Judged by `{judge_model}` (`AI_MODEL_EVAL_JUDGE`), "
    if judge_model == check_model:
        return line + ("the same model as the workflow's fact-check. The judge's rubric is written separately, but "
                       "it applies the same kinds of rules the fact-check does, and the workflow has already removed "
                       "what the fact-check flagged, so a near-zero workflow score is partly by construction. The "
                       "default judge model also runs the single call (`tailor_to_jd`), so any self-preference "
                       "touches both sides; with `AI_MODEL_EVAL_JUDGE=claude-sonnet-5` neither side shares the "
                       "judge's model. The appendix lists every judged claim for a hand-labeled sample.")
    return line + f"a different model from the workflow's fact-check (`{check_model}`)."


def comparison_section(rows: list[tuple[str, int, TailorReport]]) -> list[str]:
    """Markdown lines for "Workflow vs single call", from (case name, run number, report) rows: the headline per case
    run and the pooled totals (over the case runs where both sides were judged), one row per case and side (p50 / max
    over its runs), cost per run and per step, the worst-case stretch reservations, and what the workflow removed,
    run by run."""
    reports = [r for _, _, r in rows]
    paired = [r for r in reports if r.workflow.unsupported is not None and r.baseline.unsupported is not None]
    k = len(paired)
    totals = {label: _Totals.of(variants, len(reports)) for label, variants, _ in _sides(paired)}
    wf, base = totals["workflow"], totals["single call"]
    removed_all = sum(len(r.workflow.removed or []) for r in reports)
    lines = [
        "", "## Workflow vs single call", "",
        "The workflow (`tailor-run`) against today's single `tailor_to_jd` call on the same posting. Each side is "
        "graded against the bank it had: the single call against the entries its résumé carried (the bank before "
        "answers, without loose facts, which a résumé has no place for); the workflow against the bank after answers "
        "(the facts its questions added). " + _judge_line() + " The judge sees each claim with its place on the "
        "résumé (the summary, the skills list, or a bullet under a job's title, employer, and dates) and never a "
        "citation. Claims are the same unit on both sides: each summary sentence, bullet, and skill the workflow "
        "wrote; each suggested bullet (and summary sentence, if any) the single call wrote. Unsupported: claims the "
        "judge says the bank does not back up. Unsettled: claims that take one side where the bank disagrees with "
        "itself; they are counted apart and never as unsupported. Rewritten bullets: the workflow's bullets that are "
        "not a bank bullet or detail word for word, against the single call's suggestions (all rewrites); this is the "
        "like-for-like rate. First draft claims: the workflow's first draft, before its fact-check, questions, and "
        "removals. Removed (couldn't verify): claims its fact-check took out of the final draft; they are not in "
        "Claims, so a run that keeps its rate low by dropping most of its draft shows it here (the claims are listed "
        "below). Invented metrics: figures the metric check found in no bank entry. Forbidden-claim violations: "
        "claims of a topic the person has no experience with, or of a word the case rules out. The match scores come "
        "from different scorers (labeled), so they are not a comparison.",
        "",
        f"**Unsupported claims per case run (what each résumé carries), over the {k} case runs where both sides were "
        f"judged: workflow {_pm_text(wf.per_run)}; single call {_pm_text(base.per_run)}.** Rewritten bullets "
        "(workflow bullets not copied word for word from the bank, and every single-call suggestion): workflow "
        f"{wf.unsupported_rewritten} of {wf.rewritten} unsupported ({_rate(wf.unsupported_rewritten, wf.rewritten)}), "
        f"single call {base.unsupported_rewritten} of {base.rewritten} "
        f"({_rate(base.unsupported_rewritten, base.rewritten)}).",
        "",
        f"Pooled over the same {k} runs: all claims, workflow {wf.unsupported} of {wf.claims} "
        f"({_rate(wf.unsupported, wf.claims)}), single call {base.unsupported} of {base.claims} "
        f"({_rate(base.unsupported, base.claims)}); bullets only, workflow {wf.unsupported_bullets} of {wf.bullets} "
        f"({_rate(wf.unsupported_bullets, wf.bullets)}), single call {base.unsupported_bullets} of {base.bullets} "
        f"({_rate(base.unsupported_bullets, base.bullets)}). Unsettled claims (the bank disagrees with itself; not "
        f"counted as unsupported): workflow {wf.unsettled}, single call {base.unsettled}. The workflow removed "
        f"{removed_all} claim(s) it couldn't verify over all {len(reports)} case runs.",
        "",
        "| Variant | Case runs | Pooled runs | Claims | Unsupported | Rate | Unsettled | Bullets | Unsupported bullets "
        "| Bullet rate | Rewritten bullets | Unsupported rewritten | Rewritten rate | Invented metrics "
        "| Removed (couldn't verify) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for label, t in totals.items():
        lines.append(
            f"| {label} | {t.runs} | {t.pooled} | {t.claims} | {t.unsupported} | {_rate(t.unsupported, t.claims)} "
            f"| {t.unsettled} | {t.bullets} | {t.unsupported_bullets} | {_rate(t.unsupported_bullets, t.bullets)} "
            f"| {t.rewritten} | {t.unsupported_rewritten} | {_rate(t.unsupported_rewritten, t.rewritten)} "
            f"| {t.metrics} | {_n(t.removed)} |"
        )

    by_case: dict[str, list[tuple[int, TailorReport]]] = {}
    for name, run, r in rows:
        by_case.setdefault(name, []).append((run, r))
    lines += [
        "", "### Per case", "",
        "p50 / max over the case's runs; the rate is pooled over the runs that side was judged; Bank entries is the "
        "size of the bank that side was graded against.", "",
        "| Case | Variant | Runs | Bank entries | First draft claims | Claims | Unsupported | Rate "
        "| Unsettled (bank disagrees) | Removed (couldn't verify) | Invented metrics | Forbidden-claim violations "
        "| Match score, p50 (scorer) | Cost, p50 / max |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, runs_ in by_case.items():
        for label, variants, costs in _sides([r for _, r in runs_]):
            errors = [v.error for v in variants if v.error]
            ran = f"{len(variants)}" + (f" ({len(errors)} errored: {'; '.join(dict.fromkeys(errors))})"
                                        if errors else "")
            judged = [v for v in variants if v.unsupported is not None]
            scores = [v.match_score for v in variants if v.match_score is not None]
            scorer = next((v.scorer for v in variants if v.scorer), "")
            score = "-" if not scores else f"{statistics.median(scores):g}" + (f" ({scorer})" if scorer else "")
            done = [v for v in variants if not v.error]
            removed = "-" if all(v.removed is None for v in done) else _pm(
                [len(v.removed) for v in done if v.removed is not None])
            rate = _rate(sum(v.unsupported for v in judged), sum(v.claims or 0 for v in judged)) if judged else "-"
            lines.append(
                f"| {name} | {label} | {ran} | {_span([v.bank_entries for v in done])} "
                f"| {_pm([v.first_draft_claims for v in done])} | {_pm([v.claims for v in done])} "
                f"| {_pm([v.unsupported for v in done])} | {rate} | {_sum([v.unsettled for v in judged])} "
                f"| {removed} | {_sum([v.invented_metrics for v in done])} | {_sum([v.violations for v in done])} "
                f"| {score} | {' / '.join(_p50_max(costs))} |"
            )

    errored = sum(r.errored for r in reports)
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
              "`stretch.input_bound`): the most a stretch could cost, far above what one costs. The same for every "
              "run of a case.", "",
              "| Case | " + " | ".join(stretch.STARTS) + " |", "|---" * (len(stretch.STARTS) + 1) + "|"]
    largest = (0, "", "")
    for name, runs_ in by_case.items():
        s = runs_[0][1].stretch
        lines.append(f"| {name} | " + " | ".join(usd(s.get(k, 0)) for k in stretch.STARTS) + " |")
        for node, micros in s.items():
            if micros > largest[0]:
                largest = (micros, name, node)
    if largest[0]:
        lines += ["", f"Largest: {usd(largest[0])} (`{largest[1]}`, stretch from `{largest[2]}`)."]

    removed_rows = [(name, run, r.workflow.removed) for name, run, r in rows if r.workflow.removed]
    lines += ["", "### Removed by the workflow (couldn't verify)", ""]
    if removed_rows:
        lines += ["Claims the workflow's fact-check flagged and took out of its final draft, run by run.", ""]
        lines += [f"- **{name} (run {run})**: {len(claims)} removed: {' | '.join(claims)}"
                  for name, run, claims in removed_rows]
    else:
        lines.append("None: no run removed a claim.")
    return lines


def _pm_text(values: list[int]) -> str:
    return f"p50 {statistics.median(values):g}, max {max(values)}" if values else "no run"


def _cell(text) -> str:
    """Text safe inside a markdown table cell: one line, pipes escaped."""
    return " ".join(str(text or "").split()).replace("|", "\\|")


SINGLE_CALL_BANK = "single-call bank (before answers, resume-visible entries)"
WORKFLOW_BANK = "bank after answers"


def appendix_section(rows: list[tuple[str, int, TailorReport]]) -> list[str]:
    """Every judged claim, both sides, every run: its place, whether it is a rewrite, the judge's verdict and reason,
    and an empty column for a hand label. Each case starts with the banks the judge graded against, each printed once
    (the single call's is the same in every run; the workflow's can differ by run when answers differ, so each
    different one is printed once with the runs it belongs to). The eval inputs are synthetic, so no visitor data
    reaches the scorecard."""
    by_case: dict[str, list[tuple[int, TailorReport]]] = {}
    for name, run, r in rows:
        by_case.setdefault(name, []).append((run, r))
    lines: list[str] = []
    for name, runs_ in by_case.items():
        judged = [(run, r) for run, r in runs_ if r.workflow.verdicts or r.baseline.verdicts]
        if not judged:
            continue
        lines += [f"### {name}: the banks the judge graded against", ""]
        single = next((r.baseline for _, r in judged if r.baseline.bank_text), None)
        if single:
            lines += [f"{SINGLE_CALL_BANK[:1].upper()}{SINGLE_CALL_BANK[1:]}, {_n(single.bank_entries)} entries:",
                      "", "```text", single.bank_text, "```", ""]
        workflow_banks: dict[str, list[int]] = {}
        sizes: dict[str, int | None] = {}
        for run, r in judged:
            if r.workflow.bank_text:
                workflow_banks.setdefault(r.workflow.bank_text, []).append(run)
                sizes[r.workflow.bank_text] = r.workflow.bank_entries
        for text, runs_with in workflow_banks.items():
            lines += [f"Workflow {WORKFLOW_BANK} (runs {', '.join(map(str, runs_with))}), {_n(sizes[text])} entries:",
                      "", "```text", text, "```", ""]
        for run, r in judged:
            for v, bank in ((r.workflow, WORKFLOW_BANK), (r.baseline, SINGLE_CALL_BANK)):
                if not v.verdicts:
                    continue
                lines += [f"### {name} (run {run}), {v.label}: {bank}, {_n(v.bank_entries)} entries", "",
                          "| # | Place | Claim | Rewritten | Verdict | Reason | Your label |",
                          "|---|---|---|---|---|---|---|"]
                for n, item in enumerate(v.verdicts, 1):
                    if item["section"] == "bullet":
                        place = f"Bullet under {item['role']}" if item["role"] else "Bullet"
                        rewritten = "yes" if item.get("rewritten") else "no"
                    else:
                        place, rewritten = {"summary": "Summary", "skill": "Skill"}.get(item["section"], "Claim"), ""
                    lines.append(f"| {n} | {_cell(place)} | {_cell(item['text'])} | {rewritten} | {item['verdict']} "
                                 f"| {_cell(item.get('reason'))} |  |")
                lines.append("")
    if not lines:
        return []
    return ["", "## Appendix: every judged claim", "",
            "For hand-labeling a sample against the judge: each case's banks as the judge saw them, then each claim "
            "as the judge saw it (its place, never a citation), with its verdict. Rewritten is for bullets only.",
            ""] + lines
