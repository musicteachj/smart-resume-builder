"""Copy a resume into bank entries. Plain mapping, no AI."""

from django.conf import settings

from apps.resumes.models import Resume

from .models import BankEntry


def _s(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _fit(field: str, value: str) -> str:
    """Clamp to the model column's max_length so bulk_create (no validation) cannot overflow it."""
    return value[: BankEntry._meta.get_field(field).max_length]


def entries_from_resume(resume: Resume) -> list[BankEntry]:
    """Unsaved entries for a resume's roles, projects, education, and skills, in source order.
    Summary and personal info are not copied. Empty entries are skipped."""
    content = resume.content if isinstance(resume.content, dict) else {}
    note = _fit("source_note", f'Copied from "{resume.title}"')
    common = {
        "user_id": resume.user_id,
        "source": BankEntry.Source.RESUME,
        "source_resume": resume,
        "source_note": note,
    }
    entries: list[BankEntry] = []

    for item in content.get("workExperience") or []:
        title, org = _s(item.get("position")), _s(item.get("company"))
        if not title and not org:
            continue
        bullets = [b.strip()[:500] for b in item.get("bullets") or [] if _s(b)][:12]
        entries.append(BankEntry(
            kind="role", title=_fit("title", title or org), organization=_fit("organization", org),
            location=_fit("location", _s(item.get("location"))), start_date=_s(item.get("startDate")),
            end_date=_s(item.get("endDate")), bullets=bullets, **common,
        ))

    for item in content.get("projects") or []:
        title = _s(item.get("name"))
        if not title:
            continue
        entries.append(BankEntry(
            kind="project", title=_fit("title", title), detail=_fit("detail", _s(item.get("description"))),
            tags=[t.strip()[:50] for t in item.get("technologies") or [] if _s(t)][:20], **common,
        ))

    for item in content.get("education") or []:
        title = f"{_s(item.get('degree'))} {_s(item.get('field'))}".strip()
        school = _s(item.get("school"))
        if not title and not school:
            continue
        gpa = _s(item.get("gpa"))
        entries.append(BankEntry(
            kind="education", title=_fit("title", title or school), organization=_fit("organization", school),
            end_date=_s(item.get("graduationDate")), detail=f"GPA {gpa}" if gpa else "", **common,
        ))

    for skill in content.get("skills") or []:
        if _s(skill):
            entries.append(BankEntry(kind="skill", title=_fit("title", skill.strip()), **common))

    for i, entry in enumerate(entries):
        entry.position = i
    return entries


def fill(user, resume: Resume) -> list[BankEntry]:
    """Save `resume`'s entries into the user's bank, as many as BANK_MAX_ENTRIES leaves room for. The caller holds
    the user's row lock (`select_for_update`), as the bank API does for every write."""
    room = max(settings.BANK_MAX_ENTRIES - BankEntry.objects.filter(user=user).count(), 0)
    return BankEntry.objects.bulk_create(entries_from_resume(resume)[:room])
