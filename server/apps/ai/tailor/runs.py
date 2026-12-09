"""The run layer between the tailoring endpoints and the graph: an exclusive lease, answers into the bank, and
the saved result. Nothing here calls the graph or a model.

The contract for the streaming views (start a run, stream its steps, pause on questions, accept answers, resume,
continue after a dropped connection). Every request that drives a run follows it:

0. Before creating a NEW run (never for an existing one): `check_can_start(user)`. A guest at the demo's résumé cap
   or storage cap is refused (`DemoLimitReached`, the résumé API's 400) before anything is claimed or spent, since a
   finished run saves a new résumé (`save_result`). Accounts are never refused.
1. Claim first. `token = claim_live(run)` (`claim`, plus one live lease per user, under the user's row lock); None
   means another request drives this run, AnotherRunLive that another of the user's runs is live: answer 409
   `run_busy` (saying which) and stop. A successful
   claim reloads `run` from its row, so `run.status`, `run.result_resume_id`, and `run.answers` are what the row
   holds now, never what was read before the claim. Everything below happens while holding the lease, and every
   exit after this point calls `release(run, token, status)` (in a `finally`), with the status the run is left in.
2. Read the graph while holding the lease. Open the run's saver (`checkpoints.open_saver()`), build the graph, and
   `snap = app.get_state({"configurable": {"thread_id": str(run.id)}})`. Every decision below uses this snapshot:
   never one read before the claim (another request may have moved the run since), and never
   `run.pending_questions` (a display copy).
3. Decide "done" from the run as `claim` reloaded it, never from `snap.next == ()` alone: a run is done when
   `run.status` is done (it is released as done only after `save_result` ran past the `finish` step; its
   `result_resume_id` is null only if the person deleted the tailored résumé since, and a done run has no
   checkpoints left, step 10, so it must never be read as a run that never started). An empty
   `next` is also what a thread that never started looks like (no checkpoint at all: `snap.created_at` is None), and
   what a thread looks like when a worker died after a node's writes were saved but before the checkpoint after it
   (`next` is empty while `snap.tasks` lists that finished node). `stretch.stretch_from(snap)` tells these apart.
4. Answers. `questions = paused_questions(run, snap)`: RunNotPaused (the graph is not waiting at `ask`, or the
   snapshot is not this run's thread) means release and 409. The request names the questions it answers (one answer
   per question shown, a declined one included); if those ids are not exactly the ids in `questions`, the person
   answered a pause the run has left: release and 409. Then `payload = apply_answers(run, snap, answers)`: a
   ValidationError means release and 400. `payload["entries"]` is the bank read once, after the answers were saved:
   the request prices that list (step 5) and sends it. A LangGraph `Command(resume=...)` does not check that a
   payload fits the pause it resumes, so this id check is the only guard against resuming one pause with another's
   answers.
5. Preflight once per request, from the same snapshot, before any graph call:
   `ledger.preflight(amount_micros=preflight_micros(run, snap, entries), visitor_id=...)`. Never price it any other
   way: `preflight_micros` is the one place that picks the bank. `entries` is the bank the request read once
   (`bank_entries`, or an answer payload's `entries`) and the same list it sends: the start's initial state, the
   resume payload, so an edit in another tab between pricing and sending can't make what is sent larger. A resume
   at `ask` sends that bank, so that is what is priced; a stretch that continues from a checkpoint without a resume
   (a dropped stream, a dead worker) runs on the bank saved in the checkpoint, so it is priced on the larger of that
   bank and the current one (the person may have deleted entries since). The answer ids are the ones the resume
   payload carries. `stretch_from` prices every case: a new run (no checkpoint yet: `snap.created_at` is None, or no
   `checkpoint_id` in `snap.config`) from `select`, a pause or a normal checkpoint from `snap.next`, and the
   died-after-writes window from the node after the finished task. A refusal means release (the run keeps its
   status) and the friendly 429 (for a new run, the start's transaction is rolled back: no run, no count, and a bank
   it filled is emptied again); for an answer request the answers are already saved, so "today's budget is used
   up, your answers are saved" is true. A visitor-cap refusal is `ai_run_too_large` when the same stretch with an
   empty bank and posting would still fit (`stretch.smallest_micros`), and `ai_visitor_used` only when it would not
   (the views' `_preflight`). Both limits apply: the visitor cap
   (`AI_VISITOR_BUDGET_USD`, spent plus the stretch must fit) and the day's room: when the month's budget is mostly
   spent, the day's allowance can drop to `AI_DAILY_FLOOR_USD` ($0.50), or below it when less than that is left.
   The worst case from the start is about $0.38 to $0.44 for a 22-entry bank, $0.46 to $0.52 for a bank at
   `TAILOR_BANK_MAX_CHARS`, and $0.49 to $0.55 for a bank well past it (2,000- to 8,000-character posting; past the
   cap the preflight prices the cap's most expensive characters, `stretch.bank_ceiling`, since it can't know which
   entries the graph will send), so on such a day a bank at the cap with the longest posting can't pass; the budget
   settings must be chosen with both limits in mind.
6. Stream without splitting: `app.stream(<the initial state for a new run, Command(resume=payload) at a pause, or
   None to continue from the last checkpoint>, config, stream_mode="updates", durability="sync")` runs until the next
   interrupt or the end (`sync`: each step's checkpoint is saved before the next step starts). Never stop at
   `find_gaps` or `fact_check` (no `interrupt_after`, no early break), so a budget refusal can only come before a
   stretch, never after the visitor answered.
7. Retry or continue while paused: when `snap.next == ("ask",)` and every question in `paused_questions(run, snap)`
   has a recorded answer, resume with `resume_payload(run, snap, entries)` (after step 5); do not ask for the
   answers again. When some have none, the run is waiting for the person: return the questions, run nothing.
8. Renew after every streamed step: `renew(run, token)`; False means another worker claimed the run after the lease
   expired: stop at once, save nothing, and do not release (the lease is not yours). `LEASE_SECONDS` covers one step.
9. `mark_resumed(run)` only after re-reading `app.get_state(config)` and seeing `next` is no longer `("ask",)` (for
   example between steps after a re-read, or at the end of the stream), never on the first streamed update.
10. At a new pause: `run.pending_questions = paused_questions(run, <a fresh snapshot>)` (the display copy), then
    release with status paused. At the end: `save_result(run, <final values>)`, then release with status done. On an
    error: release with status failed. `save_result` checks the guest caps again before it creates the résumé
    (step 0 makes a refusal there rare: only a guest who filled the cap while the run was going); a refusal raises
    `DemoLimitReached` like the résumé API, and the run is released as failed with its graph finished. Such a run
    may be retried once the guest has freed space: claim it, see that its graph has finished
    (`stretch.stretch_from(snap)` is empty, so the preflight prices nothing and no model is called) and that it has
    no `result_resume_id`, then `save_result(run, snap.values)` and release with status done. Once a run is released
    as done with its result saved, its checkpoint thread is deleted (`delete_checkpoints_on_commit`): a done run is
    read only from its row from then on (step 3), and a run whose save was refused keeps its checkpoints until the
    retry saves it. The start check and the save check are not serialized across a guest's runs (the save locks the
    run's row, not the user's), so two runs finishing together can pass `DEMO_GUEST_MAX_RESUMES` by one; the résumé
    API's own create has the same gap.
11. The preflight only reads (no reservation is held across a stretch or a pause); each call's own reservation in
    `service._call` is the real guard on the dollar caps, so the no-strand promise is best effort.
12. A budget refusal inside a stretch (`service._call` refuses a step despite the preflight, step 11): release with
    status paused and `pending_questions` empty. The graph stands at the refused node with everything before it
    checkpointed (answers already consumed by `ask`), so it is resumed by continuing from the checkpoint, at no
    count and without asking answered questions again. So the routes decide from the snapshot, never the status:
    answers need a graph waiting at `ask`; continue takes any run that is not finished and not waiting at `ask` for
    unanswered questions (a paused-by-budget run, a dropped stream, a failed step, a dead worker).
13. A dropped stream (the reader went away): the step in progress finishes and is checkpointed, then the driver stops
    at its next yield and releases with status running, so continue can pick the run up at once (a worker that died
    instead leaves its lease to expire after LEASE_SECONDS). A closed stream never marks a run failed.
"""

import logging
import uuid
from datetime import timedelta
from typing import TypedDict

from django.db import transaction
from django.db.models import Case, IntegerField, Q, Value, When
from django.utils import timezone
from rest_framework import serializers

from apps.ai import service
from apps.bank.models import BankEntry
from apps.demo.quotas import check_guest_write
from apps.resumes.models import Resume
from apps.resumes.serializers import MONTH_RE, ResumeContentSerializer, WorkExperienceSerializer

from ..models import TailorRun
from . import calls, checkpoints, stretch
from .graph import MAX_REWRITES

logger = logging.getLogger(__name__)

# A step is one model call, at most AI_TIMEOUT_SECONDS (100 s, no retries). The streaming layer renews the lease
# between steps, so the lease only has to outlast the longest single step: 240 s is that twice over plus margin, and a
# dead worker's run is free to pick up again within four minutes.
LEASE_SECONDS = 240
ANSWER_MAX = 500
# `apply_answers`' 400s. The page shows them as they are (with Continue), so they name no internal question id.
ANSWERS_UNKNOWN = "These answers don't match the questions this run is asking. Continue shows its questions again."
ANSWER_LENGTH = f"Each answer must be 1 to {ANSWER_MAX} characters. Continue shows the questions again."
ANSWERS_SAVED = ("You already answered these questions, and those answers are in your experience bank. Continue "
                 "picks up with them.")
JOB_TITLE_MAX = 150
FALLBACK_JOB_TITLE = "Job posting"
RESUME_TITLE_MAX = Resume._meta.get_field("title").max_length
SOURCE_NOTE_MAX = BankEntry._meta.get_field("source_note").max_length
ENTRY_TITLE_MAX = BankEntry._meta.get_field("title").max_length
DETAIL_MAX = BankEntry._meta.get_field("detail").max_length

_KIND_RANK = Case(
    *[When(kind=k, then=Value(i)) for i, k in enumerate(BankEntry.KIND_ORDER)],
    default=Value(len(BankEntry.KIND_ORDER)),
    output_field=IntegerField(),
)


class Answer(TypedDict):
    question_id: str
    has_experience: bool
    text: str


def job_title_from(posting: str) -> str:
    """The posting's first non-blank line, on one line, clamped to 150 characters."""
    for line in (posting or "").splitlines():
        text = " ".join(line.split())
        if text:
            return text[:JOB_TITLE_MAX]
    return FALLBACK_JOB_TITLE


# --- the lease -----------------------------------------------------------------------------------------

def claim(run: TailorRun) -> str | None:
    """Take the run's lease if nobody holds it (or it has expired), in one atomic conditional UPDATE that sets a fresh
    owner token, then reload `run` from its row (its status, result, and answers as they are now, not as they were
    read before the claim). Returns the token, or None when another worker holds the lease (`run` is not reloaded).
    Only the token's holder can `renew` or `release` the lease; once it expires, another `claim` takes it and the old
    token stops working."""
    now = timezone.now()
    token = uuid.uuid4()
    until = now + timedelta(seconds=LEASE_SECONDS)
    taken = TailorRun.objects.filter(pk=run.pk).filter(Q(lease_until__isnull=True) | Q(lease_until__lt=now)).update(
        lease_until=until, lease_token=token
    )
    if not taken:
        return None
    run.refresh_from_db()  # the row as it is now: another holder may have moved or finished the run since it was read
    return str(token)


def live_run_exists(user) -> bool:
    """Whether one of the user's runs holds an unexpired lease (a stream is driving it). A plain read: `claim_live`
    is the race-safe check."""
    return TailorRun.objects.filter(user=user, lease_until__gt=timezone.now()).exists()


class AnotherRunLive(Exception):
    """Another of the user's runs holds an unexpired lease: one live stream per user (the views answer 409
    `run_busy`, saying another run is in progress)."""


def claim_live(run: TailorRun) -> str | None:
    """`claim`, allowed only while none of the user's other runs holds an unexpired lease: one live stream per
    user, so one visitor can't take every server thread. The check and the claim run under the user's row lock, so
    two requests claiming two of one user's runs at once are serialized: the second waits, then sees the first's
    lease. Raises AnotherRunLive when another of the user's runs is held; None when this run itself is held (both
    answer 409 `run_busy`).

    Only the claim is serialized: `renew` and `release` touch the run's own row, and an expired lease never blocks
    (a dead worker's run is free after LEASE_SECONDS)."""
    from django.contrib.auth import get_user_model

    with transaction.atomic():
        # FOR NO KEY UPDATE: it conflicts with itself (so claims are serialized) but not with the KEY SHARE lock an
        # insert takes on the row it references, so a résumé, bank entry, or usage log row for this user is never
        # held up by a claim (a plain FOR UPDATE would block them).
        get_user_model().objects.select_for_update(no_key=True).filter(pk=run.user_id).first()
        live = TailorRun.objects.filter(user_id=run.user_id, lease_until__gt=timezone.now()).exclude(pk=run.pk)
        if live.exists():
            raise AnotherRunLive
        return claim(run)


def _held(run: TailorRun, token: str | None):
    """The run's row, if `token` is still its lease token. An expired lease nobody has claimed since is still the
    holder's (no one else can be driving the run); a `claim` after expiry sets a new token, which ends it. Each caller
    is one UPDATE, so a renew and a claim racing on an expired lease are serialized by the row lock: one wins."""
    token_id = _as_uuid(token)
    if token_id is None:
        return TailorRun.objects.none()
    return TailorRun.objects.filter(pk=run.pk, lease_token=token_id)


def renew(run: TailorRun, token: str | None) -> bool:
    """Extend the lease to LEASE_SECONDS from now, only while `token` still holds it. The streaming layer calls this
    between steps; False means another worker claimed the run after the lease expired: stop driving it."""
    until = timezone.now() + timedelta(seconds=LEASE_SECONDS)
    renewed = bool(_held(run, token).update(lease_until=until))
    if renewed:
        run.lease_until = until
    return renewed


def release(run: TailorRun, token: str | None, status: str) -> bool:
    """Give the lease back and set the status in one UPDATE, only while `token` still holds it. False (and nothing
    changed) for a stale token: another worker owns the run now, and its status is that worker's to set."""
    released = bool(_held(run, token).update(lease_until=None, lease_token=None, status=status,
                                             updated_at=timezone.now()))
    if released:
        run.lease_until, run.lease_token, run.status = None, None, status
    return released


def delete_checkpoint_thread(sender, instance, **kwargs) -> None:
    """post_delete receiver (wired in `AiConfig.ready`): drop the run's LangGraph checkpoints, including when the
    run goes with its user, once the deletion commits. The saver uses its own autocommit connection, so deleting the
    thread at once would outlive a deletion that then rolls back; `on_commit` runs it only after the commit (at once
    when no transaction is open), and never when the deletion rolls back."""
    transaction.on_commit(lambda run_id=str(instance.id): _delete_thread(run_id), using=kwargs.get("using"))


def delete_checkpoints_on_commit(run: TailorRun) -> None:
    """Drop a finished run's checkpoint thread once its result is saved and it is released as done (contract step
    10), after the current transaction commits (at once outside one). Nothing reads a done run's checkpoints: GET reads
    the row, continue streams the row's result for a done run (step 3), and the save retry only applies to a run with
    no `result_resume_id`. Frees the guest storage they count toward."""
    transaction.on_commit(lambda run_id=str(run.id): _delete_thread(run_id))


def _delete_thread(run_id: str) -> None:
    """Delete one run's checkpoint thread. A checkpointer failure is logged, never raised: it must not fail a
    deletion (which has already committed when this runs)."""
    try:
        checkpoints.delete_thread(run_id)
    except Exception:
        logger.exception("Could not delete the checkpoint thread for tailor run %s", run_id)


# --- answers -------------------------------------------------------------------------------------------

def bank_entries(user) -> list[dict]:
    """The user's whole bank in `entry_dicts` shape, by kind, then as listed. A request reads it once and uses that
    one list for its preflight and for what it sends the graph (contract step 5)."""
    entries = BankEntry.objects.filter(user=user).annotate(kind_rank=_KIND_RANK).order_by(
        "kind_rank", "position", "created_at"
    )
    return calls.entry_dicts(entries)


class RunNotPaused(Exception):
    """The run's graph is not waiting at `ask`, so there is nothing to answer or resume with. Not a validation error
    (the answers may be fine): the run moved on, finished, or never paused. The views answer 409 Conflict."""


def paused_questions(run: TailorRun, snapshot) -> list[dict]:
    """The questions `run`'s graph is waiting on: the value of the pending `ask` interrupt in `snapshot`
    (`app.get_state(config)` from the run's saver, read while holding the lease). This is the graph's own record,
    saved with the checkpoint that paused it, so it never depends on when `pending_questions` (a display copy for the
    views) was written or cleared. RunNotPaused unless the snapshot is of this run's thread
    (`config["configurable"]["thread_id"] == str(run.id)`), its next node is `ask`, and that task holds its
    interrupt."""
    configurable = ((getattr(snapshot, "config", None) or {}).get("configurable") or {})
    if str(configurable.get("thread_id") or "") != str(run.id):
        raise RunNotPaused("The graph state read is not this run's.")
    if tuple(getattr(snapshot, "next", ()) or ()) != ("ask",):
        raise RunNotPaused("The run is not waiting for answers.")
    for task in getattr(snapshot, "tasks", ()) or ():
        if task.name != "ask":
            continue
        for pending in task.interrupts or ():
            value = pending.value
            if isinstance(value, dict) and isinstance(value.get("questions"), list):
                return [q for q in value["questions"] if isinstance(q, dict) and isinstance(q.get("id"), str)]
    raise RunNotPaused("The run is at its questions step, but the graph holds no questions.")


def apply_answers(run: TailorRun, snapshot, answers: list[Answer]) -> dict:
    """Turn the person's answers to the questions the graph is waiting on into bank facts, record them on the run,
    and return the graph's resume payload (`resume_payload`), whose `entries` is the bank read once, after the
    answers were saved: the request prices that list (`preflight_micros`) and sends it.

    `snapshot` is the graph's current state (`app.get_state(config)`): the questions come from its pending `ask`
    interrupt (`paused_questions`), and a run that is not paused at `ask` raises RunNotPaused (409) before anything is
    read or saved. Every question gets an outcome: an answer for an unknown question is a 400, a question with no
    answer counts as declined. Each answer becomes a fact holding the person's words (`detail`) under a short label
    (`_answer_title`), and its `source_note` keeps the date, the job, and the question asked. Each outcome is recorded
    in `run.answers` by question id (`{"kind", "topic", "has_experience", "text", "entry_id_saved"}`), with the
    declined ones, so the payload can always be rebuilt.

    Idempotent, and safe to retry: the run row is locked (`select_for_update`) while answers are checked and saved, so
    two requests answering at once save one set. A question already recorded is not saved again: the same outcome is
    accepted (a retry gets the same payload), a different one is a 400 (its first answer is already in the bank).
    `pending_questions` is not touched (`mark_resumed` clears it). So a request that fails after this (a budget
    refusal, a lost lease, a dead process) never strands the run: while the graph is still at `ask`, the retry
    resumes with `resume_payload`.

    All checks run before anything is saved, and the new facts are saved in the same transaction. The bank may pass
    `BANK_MAX_ENTRIES` here on purpose: refusing would strand a visitor mid-run."""
    questions = paused_questions(run, snapshot)
    with transaction.atomic():
        locked = TailorRun.objects.select_for_update().get(pk=run.pk)
        pending = {q["id"]: q for q in questions}
        recorded = dict(locked.answers or {})
        by_question: dict[str, Answer] = {}
        for answer in answers:
            qid = str(answer.get("question_id", ""))
            if qid not in pending:
                raise serializers.ValidationError({"answers": ANSWERS_UNKNOWN})
            by_question[qid] = answer

        new: list[tuple[str, dict, bool, str]] = []  # (question id, question, has experience, text)
        for qid, question in pending.items():
            answer = by_question.get(qid)
            has_experience = bool(answer and answer.get("has_experience"))
            text = (answer.get("text") or "").strip() if has_experience else ""
            if has_experience and not 1 <= len(text) <= ANSWER_MAX:
                raise serializers.ValidationError({"answers": ANSWER_LENGTH})
            before = recorded.get(qid)
            if before is not None:
                if (bool(before.get("has_experience")), before.get("text") or "") != (has_experience, text):
                    raise serializers.ValidationError({"answers": ANSWERS_SAVED})
                continue
            new.append((qid, question, has_experience, text))

        if new:
            _save_answers(locked, new, recorded)
            locked.answers = recorded
            locked.save(update_fields=["answers", "updated_at"])
        run.answers = locked.answers
        return payload_from(questions, locked.answers or {}, bank_entries(run.user))


def _save_answers(run: TailorRun, new: list[tuple[str, dict, bool, str]], recorded: dict) -> None:
    """Save each new answer as a fact and record every new outcome in `recorded` (the caller holds the row lock)."""
    existing = BankEntry.objects.filter(user=run.user)
    last = existing.order_by("-position").values_list("position", flat=True).first()
    position = (last + 1) if last is not None else 0
    day = timezone.localdate()
    for qid, question, has_experience, text in new:
        saved = None
        if has_experience:
            parent = None
            parent_id = answer_parent_id(question)
            if parent_id:
                parent = existing.filter(pk=parent_id).first()
                if parent is not None and parent.kind == BankEntry.Kind.FACT:
                    parent = parent.parent  # an answer about a fact belongs to that fact's own entry (or to none)
            saved = BankEntry.objects.create(
                user=run.user,
                kind=BankEntry.Kind.FACT,
                parent=parent,
                source=BankEntry.Source.ANSWER,
                position=position,
                **answer_fact(question, text, parent.title if parent else None, job_title=run.job_title, day=day),
            )
            position += 1
        recorded[qid] = answer_record(question, has_experience, text, str(saved.id) if saved else None)


# --- the answer path, shared with the evals (`evals/tailoring.answer_questions` simulates it in memory) ----------

def answer_parent_id(question: dict) -> uuid.UUID | None:
    """The entry an answer is about: a number or conflict question's entry, when its id is a UUID. (A fact found
    there hands the answer on to its own parent; the caller does that, since it looks entries up its own way.)"""
    return _as_uuid(question.get("entry_id")) if question.get("kind") in ("number", "conflict") else None


def answer_fact(question: dict, text: str, parent_title: str | None, *, job_title: str, day) -> dict:
    """The fields of the fact an answer becomes: a short label (`_answer_title`), the person's words as the detail,
    and a source note with the date, the job, and the question asked."""
    note = f'Answered {day.isoformat()} for "{job_title}"'
    asked = " ".join(str(question.get("text") or "").split())
    return {
        "title": _answer_title(question, parent_title),
        "detail": text[:DETAIL_MAX],
        "source_note": service._clamp(f"{note}: {asked}" if asked else note, SOURCE_NOTE_MAX),
    }


def answer_record(question: dict, has_experience: bool, text: str, saved_id: str | None) -> dict:
    """One question's outcome as `run.answers` records it."""
    return {
        "kind": question.get("kind"),
        "topic": question.get("topic") or "",
        "has_experience": has_experience,
        "text": text,
        "entry_id_saved": saved_id,
    }


def answer_entry_ids(recorded: dict | None) -> list[str]:
    """The bank entries the person's answers saved in this run (`entry_id_saved` of every recorded outcome, every
    pause so far): the only entries the graph places first when it bounds the bank to TAILOR_BANK_MAX_CHARS, and the
    ones the preflight's `stretch.input_bound` places first too."""
    return [r["entry_id_saved"] for r in (recorded or {}).values()
            if isinstance(r, dict) and isinstance(r.get("entry_id_saved"), str) and r["entry_id_saved"]]


def payload_from(questions: list[dict], recorded: dict, entries: list[dict]) -> dict:
    """The graph's resume payload from the recorded outcomes: the bank, the topic of every declined gap question,
    the id of every declined question, and the id of every entry the answers saved (`answer_entry_ids`, over every
    recorded outcome). ValueError when a question has no recorded outcome."""
    missing = [q["id"] for q in questions if q["id"] not in recorded]
    if missing:
        raise ValueError(f"No answers recorded for {', '.join(missing)}: call apply_answers first")
    declined = [recorded[q["id"]] | {"id": q["id"]} for q in questions if not recorded[q["id"]].get("has_experience")]
    return {
        "entries": entries,
        "declined_topics": [d["topic"] for d in declined if d.get("kind") == "gap"],
        "declined_ids": [d["id"] for d in declined],
        "answer_ids": answer_entry_ids(recorded),
    }


def resume_payload(run: TailorRun, snapshot, entries: list[dict]) -> dict:
    """The graph's resume payload, rebuilt from the questions in its pending `ask` interrupt (`paused_questions`, so
    RunNotPaused unless the graph waits at `ask`) and the answers recorded on the run: `{"entries", "declined_topics",
    "declined_ids", "answer_ids"}`, `entries` (the bank as the request read it once, `bank_entries`, the same list
    it prices), the topic of every declined gap
    question (no experience), the id of every declined question (the graph notes a declined number or conflict
    question by its kind, without treating it as "never claim it"), and the id of every entry the answers saved (the
    only entries the graph places first when it bounds the bank). It never reads `pending_questions`, so a
    `mark_resumed` that ran before the graph's checkpoint past `ask` was saved loses nothing. The same answers give
    the same payload while the bank is unchanged. ValueError when a question has no recorded answer
    (`apply_answers` comes first)."""
    questions = paused_questions(run, snapshot)
    run.refresh_from_db(fields=["answers"])
    return payload_from(questions, run.answers or {}, entries)


def preflight_micros(run: TailorRun, snapshot, entries: list[dict]) -> int:
    """The amount to preflight before driving `run` from `snapshot` (contract step 5): `stretch.preflight_micros`
    with `entries` (the bank the request read once and will send: the start's initial state, or the resume payload's
    `entries`), the run's posting, and the answer ids its resume payload carries. Pricing and sending one list means
    an edit in another tab between the two can't make what is sent larger than what was priced."""
    return stretch.preflight_micros(snapshot, entries, run.job_description,
                                    answer_ids=answer_entry_ids(run.answers))


def mark_resumed(run: TailorRun) -> None:
    """Clear `pending_questions` (the views' display copy); the answers stay on the run for the record.

    The safe trigger: only once the graph has really passed `ask`, that is when `app.get_state(config).next` read
    back from the run's saver is no longer `("ask",)`. Not on the first streamed update after the resume: LangGraph
    1.2.25 yields a step's update before that step's checkpoint is saved, whatever the durability (the streams use
    "sync", which only makes the save finish before the next step starts), so a hard kill right after could leave
    the graph at `ask`. Even then nothing is lost, since `resume_payload` and
    `apply_answers` read the questions from the graph's interrupt, not from `pending_questions`; an early call only
    hides the questions from the views until the graph pauses again."""
    TailorRun.objects.filter(pk=run.pk).update(pending_questions=[], updated_at=timezone.now())
    run.pending_questions = []


def _title_case(text: str) -> str:
    return " ".join(word[:1].upper() + word[1:] for word in text.split())


def _answer_title(question: dict, parent_title: str | None) -> str:
    """A short human label for an answered question, never the draft's claim: a gap's topic in title case, "Figure
    for <entry>" for a number, "Correction for <entry>" for a conflict (just "Correction" when its entry is gone)."""
    kind = question.get("kind")
    if kind == "number":
        title = (f"Figure for {parent_title}" if parent_title
                 else f"Figure for {_title_case(question.get('topic') or '')}")
    elif kind == "conflict":
        title = f"Correction for {parent_title}" if parent_title else "Correction"
    else:
        title = _title_case(question.get("topic") or "")
    return service._clamp(" ".join(title.split()), ENTRY_TITLE_MAX) or "Answer"


def _as_uuid(value) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


# --- the saved result ----------------------------------------------------------------------------------

def check_can_start(user) -> None:
    """Refuse a new run a guest's demo caps don't allow, before anything is claimed or spent: a finished run saves a
    new résumé, so this is the résumé API's check (`check_guest_write(user, adding_resume=True)`: the résumé count
    and the storage cap). Raises `DemoLimitReached` (400); a no-op for accounts. Step 0 of the contract above."""
    check_guest_write(user, adding_resume=True)


def _month(value) -> str:
    """A bank date the résumé accepts: YYYY-MM, or blank for anything else."""
    return value if isinstance(value, str) and MONTH_RE.match(value) else ""


def _text(value, limit: int, *, at_sentence: bool = False) -> str:
    return service._clamp(" ".join(value.split()), limit, at_sentence=at_sentence) if isinstance(value, str) else ""


def _content_limits() -> dict[str, int]:
    """The résumé serializer's limits for everything `save_result` builds, read from the fields themselves."""
    content, work = ResumeContentSerializer().fields, WorkExperienceSerializer().fields
    return {
        "summary": content["summary"].max_length,
        "skill": content["skills"].child.max_length,
        "skills": content["skills"].max_length,
        "roles": ResumeContentSerializer.MAX_ITEMS["workExperience"],
        "position": work["position"].max_length,
        "company": work["company"].max_length,
        "location": work["location"].max_length,
        "bullet": work["bullets"].child.max_length,
        "bullets": work["bullets"].max_length,
    }


def _validated(content: dict) -> dict:
    """The content as the serializer returns it. A section copied from the source résumé that no longer validates
    (saved under older limits) is emptied rather than failing a run the person already paid for; everything else
    `save_result` builds is clamped first, so a second failure is a bug and raises."""
    serializer = ResumeContentSerializer(data=content)
    if not serializer.is_valid():
        for key, empty in (("personalInfo", {}), ("education", []), ("projects", [])):
            if key in serializer.errors:
                logger.warning("Dropped the source résumé's %s from a tailored copy: it no longer validates", key)
                content[key] = empty
        serializer = ResumeContentSerializer(data=content)
        serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def _removed_after_score(state: dict) -> bool:
    """Whether the claims were removed after the score. A graph that finished before `finish` recorded it (saved
    later by continue) has no key: then only `finish` can have removed them, which it does with fewer than
    MAX_REWRITES rewrites."""
    if "removed_after_score" in state:
        return bool(state["removed_after_score"])
    return (state.get("rewrites") or 0) < MAX_REWRITES


def _fixed_items(fixed) -> list[dict]:
    """The graph's `fixed` (answered conflict questions) as the result lists them, each a dict of four strings
    (`claim`, `question`, `question_id`, `topic`). A graph from before `fixed` existed has none."""
    out = []
    for item in fixed if isinstance(fixed, list) else []:
        if isinstance(item, dict) and isinstance(item.get("claim"), str) and item["claim"]:
            out.append({key: str(item.get(key) or "") for key in ("claim", "question", "question_id", "topic")})
    return out


def save_result(run: TailorRun, state: dict) -> Resume:
    """Save the finished draft as a new résumé, once: when the run already has its résumé, that one is returned (the
    run row is locked while checking, so two workers finishing the same run make one résumé).

    The draft's text (summary, bullets, skills) is new; everything else is copied: each role's header from the bank
    entry it cites, and personal info, education, and projects verbatim from the source résumé (empty if it is
    gone), so no AI text can invent a claim there. Every string built here is clamped to the résumé serializer's
    limits (a skill over its limit is dropped, as `calls.normalize_draft` does, since half a skill is no use), and a
    bank date that isn't YYYY-MM is left blank, so validation can't fail after a paid run. `score_before_removal` is
    set when `finish` removed claims (the graph's `removed_after_score`): only then was the score computed on a draft
    that still had them (after the last rewrite, `fact_check` removes them before the score). `fixed` lists the
    conflict questions the person answered (`_fixed_items`).

    The guest caps are checked again (`check_guest_write(user, adding_resume=True, except_run=run.pk)`: the run's
    own row and checkpoints don't count) just before the résumé is created, under the run's row lock, and raise
    `DemoLimitReached` like the résumé API. `check_can_start` already refused a guest at the cap before the run spent
    anything, so this only catches a guest who filled the cap while the run was going. A run that already has its
    résumé returns it without checking again."""
    if run.result_resume_id:
        return run.result_resume
    limits = _content_limits()
    draft = state.get("draft") or {"summary": "", "roles": [], "skills": []}
    source = run.source_resume
    source_content = (source.content if source else None) or {}

    entries = {str(e.id): e for e in BankEntry.objects.filter(user=run.user, kind=BankEntry.Kind.ROLE)}
    work = []
    for role in draft.get("roles") or []:
        entry = entries.get(str(role.get("entry_id")))
        if entry is None:
            continue
        bullets = [_text(b.get("text"), limits["bullet"]) for b in role.get("bullets") or [] if isinstance(b, dict)]
        work.append({
            "id": uuid.uuid4().hex[:8],
            "position": _text(entry.title, limits["position"]),
            "company": _text(entry.organization, limits["company"]),
            "location": _text(entry.location, limits["location"]),
            "startDate": _month(entry.start_date),
            "endDate": _month(entry.end_date) or None,
            "bullets": [b for b in bullets if b][: limits["bullets"]],
        })

    skills, seen = [], set()
    for skill in draft.get("skills") or []:
        text = _text(skill.get("text"), 10**6) if isinstance(skill, dict) else ""
        if text and len(text) <= limits["skill"] and text.lower() not in seen:
            seen.add(text.lower())
            skills.append(text)

    content = _validated({
        "personalInfo": source_content.get("personalInfo") or {},
        "summary": _text(draft.get("summary"), limits["summary"], at_sentence=True),
        "workExperience": work[: limits["roles"]],
        "education": source_content.get("education") or [],
        "skills": skills[: limits["skills"]],
        "projects": source_content.get("projects") or [],
    })

    extras = {}
    if source:
        extras = {"template": source.template, "document_font": source.document_font,
                  "section_order": list(source.section_order or [])}
    with transaction.atomic():
        locked = TailorRun.objects.select_for_update().get(pk=run.pk)
        if locked.result_resume_id:  # another worker saved it first
            run.result, run.result_resume = locked.result, locked.result_resume
            return run.result_resume
        # Not serialized with other runs or résumé creates (this lock is the run's row, not the user's), as in the
        # résumé API: two saves at once can pass the guest's résumé cap by one. The run's own row and checkpoints
        # are left out of the storage count: `check_can_start` passed before they existed, and refusing a paid run
        # for its own storage would strand it.
        check_guest_write(run.user, adding_resume=True, except_run=run.pk)
        resume = Resume.objects.create(
            user=run.user,
            title=f"Tailored: {run.job_title}"[:RESUME_TITLE_MAX],
            content=content,
            **extras,
        )
        removed = list(state.get("removed") or [])
        run.result = {
            "draft": draft,
            "removed": removed,
            "match_score": state.get("match_score"),
            "findings": state.get("findings") or [],
            "fixed": _fixed_items(state.get("fixed")),
            **({"score_before_removal": True} if removed and _removed_after_score(state) else {}),
        }
        run.result_resume = resume
        run.save(update_fields=["result", "result_resume", "updated_at"])
    return resume
