"""The run layer between the tailoring endpoints and the graph: an exclusive lease, answers into the bank, and
the saved result. Nothing here calls the graph or a model."""

import logging
import uuid
from datetime import timedelta
from typing import TypedDict

from django.db import transaction
from django.db.models import Case, IntegerField, Q, Value, When
from django.utils import timezone
from rest_framework import serializers

from apps.bank.models import BankEntry
from apps.resumes.models import Resume
from apps.resumes.serializers import ResumeContentSerializer

from ..models import TailorRun
from . import calls, checkpoints

logger = logging.getLogger(__name__)

LEASE_SECONDS = 150
ANSWER_MAX = 500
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

def claim(run: TailorRun) -> bool:
    """Take the run's lease if nobody holds it (or it has expired): one atomic conditional UPDATE."""
    now = timezone.now()
    taken = TailorRun.objects.filter(pk=run.pk).filter(Q(lease_until__isnull=True) | Q(lease_until__lt=now)).update(
        lease_until=now + timedelta(seconds=LEASE_SECONDS)
    )
    if taken:
        run.refresh_from_db(fields=["lease_until"])
    return bool(taken)


def release(run: TailorRun, status: str) -> None:
    """Give the lease back and set the status in one UPDATE."""
    TailorRun.objects.filter(pk=run.pk).update(lease_until=None, status=status, updated_at=timezone.now())
    run.lease_until = None
    run.status = status


def delete_checkpoint_thread(sender, instance, **kwargs) -> None:
    """post_delete receiver (wired in `AiConfig.ready`): drop the run's LangGraph checkpoints, including when the
    run goes with its user. A checkpointer failure is logged, never raised: it must not fail a deletion."""
    try:
        checkpoints.delete_thread(str(instance.id))
    except Exception:
        logger.exception("Could not delete the checkpoint thread for tailor run %s", instance.id)


# --- answers -------------------------------------------------------------------------------------------

def _bank_dicts(user) -> list[dict]:
    entries = BankEntry.objects.filter(user=user).annotate(kind_rank=_KIND_RANK).order_by(
        "kind_rank", "position", "created_at"
    )
    return calls.entry_dicts(entries)


def apply_answers(run: TailorRun, answers: list[Answer]) -> dict:
    """Turn the person's answers into bank facts and the graph's resume payload.

    Every pending question gets an outcome: an answer for an unknown question is a 400, a question with no answer
    counts as declined. All checks run before anything is saved, and the new facts are saved in one transaction.
    The bank may pass `BANK_MAX_ENTRIES` here on purpose: refusing would strand a visitor mid-run."""
    pending = {q["id"]: q for q in run.pending_questions or []}
    by_question: dict[str, Answer] = {}
    for answer in answers:
        qid = str(answer.get("question_id", ""))
        if qid not in pending:
            raise serializers.ValidationError({"answers": f"Unknown question: {qid}."})
        by_question[qid] = answer

    accepted: list[tuple[dict, str]] = []
    declined: list[str] = []
    for qid, question in pending.items():
        answer = by_question.get(qid)
        if answer is None or not answer.get("has_experience"):
            declined.append(question["topic"])
            continue
        text = (answer.get("text") or "").strip()
        if not 1 <= len(text) <= ANSWER_MAX:
            raise serializers.ValidationError(
                {"answers": f"An answer must be 1 to {ANSWER_MAX} characters (question {qid})."}
            )
        accepted.append((question, text))

    note = f'Answered {timezone.localdate().isoformat()} for "{run.job_title}"'[:SOURCE_NOTE_MAX]
    with transaction.atomic():
        existing = BankEntry.objects.filter(user=run.user)
        last = existing.order_by("-position").values_list("position", flat=True).first()
        position = (last + 1) if last is not None else 0
        for question, text in accepted:
            parent = None
            parent_id = _as_uuid(question.get("entry_id")) if question.get("kind") in ("number", "conflict") else None
            if parent_id:
                parent = existing.filter(pk=parent_id).first()
            BankEntry.objects.create(
                user=run.user,
                kind=BankEntry.Kind.FACT,
                title=question["topic"][:ENTRY_TITLE_MAX],
                detail=text[:DETAIL_MAX],
                parent=parent,
                source=BankEntry.Source.ANSWER,
                source_note=note,
                position=position,
            )
            position += 1
        run.pending_questions = []
        run.save(update_fields=["pending_questions", "updated_at"])

    return {"entries": _bank_dicts(run.user), "declined_topics": declined}


def _as_uuid(value) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


# --- the saved result ----------------------------------------------------------------------------------

def _month_or_none(value: str) -> str | None:
    return value or None


def save_result(run: TailorRun, state: dict) -> Resume:
    """Save the finished draft as a new résumé.

    The draft's text (summary, bullets, skills) is new; everything else is copied: each role's header from the bank
    entry it cites, and personal info, education, and projects verbatim from the source résumé (empty if it is
    gone), so no AI text can invent a claim there. `score_before_removal` is set whenever claims were removed:
    the score was computed on a draft that still had them."""
    draft = state.get("draft") or {"summary": "", "roles": [], "skills": []}
    source = run.source_resume
    source_content = (source.content if source else None) or {}

    entries = {str(e.id): e for e in BankEntry.objects.filter(user=run.user, kind=BankEntry.Kind.ROLE)}
    work = []
    for role in draft.get("roles") or []:
        entry = entries.get(str(role.get("entry_id")))
        if entry is None:
            continue
        work.append({
            "id": uuid.uuid4().hex[:8],
            "position": entry.title,
            "company": entry.organization,
            "location": entry.location,
            "startDate": entry.start_date,
            "endDate": _month_or_none(entry.end_date),
            "bullets": [b["text"] for b in role.get("bullets") or []],
        })

    skills, seen = [], set()
    for skill in draft.get("skills") or []:
        text = (skill.get("text") or "").strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            skills.append(text)
    skills = skills[: ResumeContentSerializer().fields["skills"].max_length]

    content = {
        "personalInfo": source_content.get("personalInfo") or {},
        "summary": draft.get("summary") or "",
        "workExperience": work,
        "education": source_content.get("education") or [],
        "skills": skills,
        "projects": source_content.get("projects") or [],
    }
    serializer = ResumeContentSerializer(data=content)
    serializer.is_valid(raise_exception=True)

    extras = {}
    if source:
        extras = {"template": source.template, "document_font": source.document_font,
                  "section_order": list(source.section_order or [])}
    with transaction.atomic():
        resume = Resume.objects.create(
            user=run.user,
            title=f"Tailored: {run.job_title}"[:RESUME_TITLE_MAX],
            content=serializer.validated_data,
            **extras,
        )
        removed = list(state.get("removed") or [])
        run.result = {
            "draft": draft,
            "removed": removed,
            "match_score": state.get("match_score"),
            "findings": state.get("findings") or [],
            **({"score_before_removal": True} if removed else {}),
        }
        run.result_resume = resume
        run.save(update_fields=["result", "result_resume", "updated_at"])
    return resume
