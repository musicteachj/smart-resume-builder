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

from apps.ai import service
from apps.bank.models import BankEntry
from apps.resumes.models import Resume
from apps.resumes.serializers import MONTH_RE, ResumeContentSerializer, WorkExperienceSerializer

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
    counts as declined. The payload is `{"entries", "declined_topics", "declined_ids"}`: only a declined gap question's
    topic is a declined topic (no experience); `declined_ids` names every declined question, so the graph can note a
    declined number (no figure) or conflict (the bank stands) without treating it as "never claim it".

    Each answer becomes a fact holding the person's words (`detail`) under a short label (`_answer_title`), and its
    `source_note` keeps the date, the job, and the question asked. All checks run before anything is saved, and the
    new facts are saved in one transaction. The bank may pass `BANK_MAX_ENTRIES` here on purpose: refusing would
    strand a visitor mid-run."""
    pending = {q["id"]: q for q in run.pending_questions or []}
    by_question: dict[str, Answer] = {}
    for answer in answers:
        qid = str(answer.get("question_id", ""))
        if qid not in pending:
            raise serializers.ValidationError({"answers": f"Unknown question: {qid}."})
        by_question[qid] = answer

    accepted: list[tuple[dict, str]] = []
    declined: list[str] = []  # gap topics only: "no experience, never claim it"
    declined_ids: list[str] = []  # every declined question; the graph notes a number or conflict one by its kind
    for qid, question in pending.items():
        answer = by_question.get(qid)
        if answer is None or not answer.get("has_experience"):
            declined_ids.append(qid)
            if question.get("kind") == "gap":
                declined.append(question["topic"])
            continue
        text = (answer.get("text") or "").strip()
        if not 1 <= len(text) <= ANSWER_MAX:
            raise serializers.ValidationError(
                {"answers": f"An answer must be 1 to {ANSWER_MAX} characters (question {qid})."}
            )
        accepted.append((question, text))

    note = f'Answered {timezone.localdate().isoformat()} for "{run.job_title}"'
    with transaction.atomic():
        existing = BankEntry.objects.filter(user=run.user)
        last = existing.order_by("-position").values_list("position", flat=True).first()
        position = (last + 1) if last is not None else 0
        for question, text in accepted:
            parent = None
            parent_id = _as_uuid(question.get("entry_id")) if question.get("kind") in ("number", "conflict") else None
            if parent_id:
                parent = existing.filter(pk=parent_id).first()
                if parent is not None and parent.kind == BankEntry.Kind.FACT:
                    parent = parent.parent  # an answer about a fact belongs to that fact's own entry (or to none)
            asked = " ".join(str(question.get("text") or "").split())
            BankEntry.objects.create(
                user=run.user,
                kind=BankEntry.Kind.FACT,
                title=_answer_title(question, parent),
                detail=text[:DETAIL_MAX],
                parent=parent,
                source=BankEntry.Source.ANSWER,
                source_note=service._clamp(f"{note}: {asked}" if asked else note, SOURCE_NOTE_MAX),
                position=position,
            )
            position += 1
        run.pending_questions = []
        run.save(update_fields=["pending_questions", "updated_at"])

    return {"entries": _bank_dicts(run.user), "declined_topics": declined, "declined_ids": declined_ids}


def _title_case(text: str) -> str:
    return " ".join(word[:1].upper() + word[1:] for word in text.split())


def _answer_title(question: dict, parent: BankEntry | None) -> str:
    """A short human label for an answered question, never the draft's claim: a gap's topic in title case, "Figure
    for <entry>" for a number, "Correction for <entry>" for a conflict (just "Correction" when its entry is gone)."""
    kind = question.get("kind")
    if kind == "number":
        title = f"Figure for {parent.title}" if parent else f"Figure for {_title_case(question.get('topic') or '')}"
    elif kind == "conflict":
        title = f"Correction for {parent.title}" if parent else "Correction"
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


def save_result(run: TailorRun, state: dict) -> Resume:
    """Save the finished draft as a new résumé, once: when the run already has its résumé, that one is returned (the
    run row is locked while checking, so two workers finishing the same run make one résumé).

    The draft's text (summary, bullets, skills) is new; everything else is copied: each role's header from the bank
    entry it cites, and personal info, education, and projects verbatim from the source résumé (empty if it is
    gone), so no AI text can invent a claim there. Every string built here is clamped to the résumé serializer's
    limits (a skill over its limit is dropped, as `calls.normalize_draft` does, since half a skill is no use), and a
    bank date that isn't YYYY-MM is left blank, so validation can't fail after a paid run. `score_before_removal` is
    set whenever claims were removed: the score was computed on a draft that still had them."""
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
            **({"score_before_removal": True} if removed else {}),
        }
        run.result_resume = resume
        run.save(update_fields=["result", "result_resume", "updated_at"])
    return resume
