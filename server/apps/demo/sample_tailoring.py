"""Demo data for the tailoring walk-through: extra bank entries for Riley Chen, a sample job posting, and
hand-written answers a guest can take with one click.

Everything here is fictional seed data written by hand, never model output. The posting is built so Riley's bank
leaves a Terraform gap, states one result vaguely (so a number question comes up), and invites one over-claim for
the fact-checker. Answers must stay true for Riley and agree with the bank (no figure the bank contradicts).
"""

from __future__ import annotations

import copy
import re
import uuid

from apps.bank.from_resume import entries_from_resume
from apps.bank.models import BankEntry

SEED_NOTE = "Demo seed"

# Entries copied from SAMPLE_CONTENT get these keys, matched by kind and title or organization.
_ROLE_KEYS = {"Brightwell Commerce": "role-brightwell", "Larkspur Analytics": "role-larkspur", "Fernhill Software": "role-fernhill"}
_PROJECT_KEYS = {"Trailhead Notes": "proj-trailhead", "Pantry Planner": "proj-pantry"}
_EDUCATION_KEY = "edu-uw"

# Beyond SAMPLE_CONTENT. `parent` (a seed_key) attaches a fact to the entry with that key.
SAMPLE_BANK_EXTRA: list[dict] = [
    {
        "seed_key": "proj-pipeline-speedup",
        "kind": "project",
        "title": "Deploy pipeline speedup",
        "detail": "Made the Brightwell deploy pipeline noticeably faster for the whole engineering team.",
        "tags": ["Python", "CI", "Docker"],
    },
    {
        "seed_key": "proj-release-radar",
        "kind": "project",
        "title": "Release Radar",
        "detail": (
            "Internal dashboard that shows which services shipped each day and which deploys were rolled back, "
            "used by the whole engineering team at Brightwell."
        ),
        "tags": ["TypeScript", "React", "PostgreSQL"],
    },
    {
        "seed_key": "fact-oncall",
        "kind": "fact",
        "parent": "role-brightwell",
        "title": "On-call rotation",
        "detail": "Shares the on-call rotation for the checkout services with five other engineers, one week in six.",
    },
    {
        "seed_key": "fact-cost-review",
        "kind": "fact",
        "parent": "role-larkspur",
        "title": "Cloud cost review",
        "detail": "Ran the quarterly review of cloud and warehouse spend with the finance team while at Larkspur.",
    },
]

SAMPLE_JOB_POSTING = """Senior Platform Engineer, Developer Experience
Harborview Systems, Remote (US)

Harborview Systems makes scheduling software for independent clinics. Our platform team keeps about forty
services deployable, observable, and fast, so the product engineers can ship every day without thinking about
the machinery underneath. We are hiring a senior engineer to join that team.

What you will do
- Own the deployment pipeline for our services, from commit to production, and make it faster and safer.
  Show the speedup with numbers: we track deploy time for every service.
- Define our infrastructure as code with Terraform, and review the changes other teams make to it.
- Run production the way an infrastructure lead would: set reliability targets, run incident reviews, and carry
  the pager with the rest of the team.
- Coach engineers on testing, release safety, and system design, and help hire the next people on the team.

What we are looking for
- 7 or more years building and running web services in production, mostly in Python or TypeScript.
- Hands-on experience with AWS and PostgreSQL, including caching and read replicas.
- Terraform experience, or a clear record of picking up new infrastructure tooling quickly.
- A track record of measurable speed and reliability improvements.
- Experience leading infrastructure for a large engineering organization is a plus.
- Clear writing: runbooks, design notes, and honest incident reviews.

Why Harborview
Small teams, real ownership, and a calm on-call. We pay in the top quartile for our market, offer
full health coverage, and give every engineer a learning budget.
"""

# Keyed by the kind of question each answers: "topic:<topic>" for a gap question (matched through TOPIC_ALIASES),
# "number:<seed_key>" for a number question and "conflict:<seed_key>" for a conflict question about that entry. A
# figure never answers a conflict question, and a correction never answers a number question.
SAMPLE_ANSWERS: dict[str, str] = {
    "topic:terraform": (
        "I have not used Terraform in production. At Brightwell I deployed to AWS through our existing pipeline "
        "and read the infrastructure templates the platform team kept, and I pick up new tooling quickly."
    ),
    "number:proj-pipeline-speedup": (
        "I cut the Brightwell deploy pipeline from about 25 minutes to about 8 minutes by caching dependencies "
        "and running the test suites in parallel."
    ),
    "conflict:role-brightwell": (
        "I led a team of five engineers on the checkout services and shared their on-call rotation. I have not "
        "led infrastructure for a large engineering organization."
    ),
    "conflict:fact-oncall": (
        "I share the on-call rotation for the checkout services with five other engineers, one week in six. I have "
        "not led infrastructure for a large engineering organization."
    ),
    "conflict:proj-release-radar": (
        "Release Radar is an internal dashboard I built for the engineering team at Brightwell. It reports on "
        "deploys; I have not led infrastructure for a large engineering organization."
    ),
}

# Whole normalized topics (see `_normalize_topic`) that count as each gap key. Never a substring match: a topic that
# merely contains the word ("terraform cloud migration") is a different question and gets no suggestion.
TOPIC_ALIASES: dict[str, set[str]] = {
    "topic:terraform": {
        "terraform", "terraform experience", "terraform iac", "terraform infrastructure as code",
        "infrastructure as code", "infrastructure as code terraform", "iac", "iac terraform",
    },
}


def _normalize_topic(topic) -> str:
    """Casefold, turn punctuation into spaces, collapse runs of spaces."""
    return " ".join(re.sub(r"[^\w]+", " ", str(topic or "").casefold()).split())


def _seed_key(entry: BankEntry) -> str:
    if entry.kind == "role":
        return _ROLE_KEYS.get(entry.organization, "")
    if entry.kind == "project":
        return _PROJECT_KEYS.get(entry.title, "")
    if entry.kind == "education":
        return _EDUCATION_KEY
    if entry.kind == "skill":
        return "skill-" + "-".join(entry.title.lower().split())
    return ""


def seed_bank(user, resume) -> list[BankEntry]:
    """Fill a new guest's bank from their sample resume plus SAMPLE_BANK_EXTRA, all `source="seed"`."""
    entries = entries_from_resume(resume)
    for entry in entries:
        entry.source = BankEntry.Source.SEED
        entry.source_note = SEED_NOTE
        entry.seed_key = _seed_key(entry)
    by_key = {e.seed_key: e for e in entries if e.seed_key}
    position = len(entries)
    for item in copy.deepcopy(SAMPLE_BANK_EXTRA):
        parent = item.pop("parent", None)
        entry = BankEntry(
            user=user, source=BankEntry.Source.SEED, source_note=SEED_NOTE, position=position, **item
        )
        if parent:
            entry.parent = by_key[parent]
        by_key[entry.seed_key] = entry
        entries.append(entry)
        position += 1
    # Parents first, so a fact's parent row exists when the fact is inserted.
    entries.sort(key=lambda e: e.kind == "fact")
    for entry in entries:
        entry.save(force_insert=True)
    return entries


def suggested_answer(question, user) -> str | None:
    """A hand-written answer for a guest's question, or None: exact key match only, keyed by the question's kind."""
    if not getattr(user, "is_guest", False):
        return None
    if question.get("kind") == "gap":
        topic = _normalize_topic(question.get("topic"))
        for key, aliases in TOPIC_ALIASES.items():
            if topic in aliases:
                return SAMPLE_ANSWERS.get(key)
        return None
    kind = question.get("kind")
    entry_id = question.get("entry_id")
    if kind not in ("number", "conflict") or not entry_id:
        return None
    try:
        uuid.UUID(str(entry_id))
    except ValueError:
        return None
    key = BankEntry.objects.filter(pk=entry_id, user=user).values_list("seed_key", flat=True).first()
    return SAMPLE_ANSWERS.get(f"{kind}:{key}") if key else None
