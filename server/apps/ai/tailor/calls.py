"""The tailoring workflow's five model calls: select, find gaps, rewrite, fact-check, score.

Each is one `service._call` (the dollar ledger, an explicit effort, no server-side fallback) with a system prompt
ending in UNTRUSTED_INPUT, the visitor's text inside `service._tagged` tags, and a normalizer that returns only
what the graph can use: ids that exist in the entries given, text cut to the résumé limits. Nothing the model
writes is returned unchecked.

Entries are plain dicts in one shape (`entry_dicts`). The bank goes to Claude as its own first content block
(`bank_block`), marked for the prompt cache, so a repeated step in a run (the second rewrite or fact-check) reads
it from the cache.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable

from django.conf import settings

from apps.ai import service
from apps.ai.prompts import TAILOR_FACT_CHECK, TAILOR_GAPS, TAILOR_REWRITE, TAILOR_SCORE, TAILOR_SELECT
from apps.bank.models import BankEntry

from . import schemas

MAX_QUESTIONS = 6
MAX_FINDINGS = 10
MAX_ADVICE = 3
MAX_BULLETS_PER_ROLE = 12  # the résumé serializer's cap
MAX_SKILLS = 30
_QUESTION_CHARS = 300
_TOPIC_CHARS = 40
_NOTE_CHARS = 500
_ADVICE_CHARS = 200

# An entry's own text can't open another entry's id marker: "[entry:" (any case or spacing) becomes "[entry‹".
_MARKER_RE = re.compile(r"\[\s*entry\s*:", re.IGNORECASE)
_ID_PREFIX_RE = re.compile(r"^entry\s*:\s*", re.IGNORECASE)


# --- entries and the bank block ---------------------------------------------------

def entry_dicts(entries: Iterable[BankEntry]) -> list[dict]:
    """The one entry shape every call, the graph state, and the evals use."""
    return [
        {
            "id": str(e.id),
            "kind": e.kind,
            "title": e.title,
            "organization": e.organization,
            "location": e.location,
            "start_date": e.start_date,
            "end_date": e.end_date,
            "bullets": list(e.bullets or []),
            "detail": e.detail,
            "tags": list(e.tags or []),
            "parent_id": str(e.parent_id) if e.parent_id else None,
        }
        for e in entries
    ]


def _field(value) -> str:
    """One line of entry or draft text, with any id marker in it defused."""
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return _MARKER_RE.sub("[entry‹", text)


def _dates(entry: dict) -> str:
    start, end = service._month(entry.get("start_date")), service._month(entry.get("end_date"))
    if start:
        return f"{start} to {end or 'present'}"
    return end


def _heading(entry: dict) -> str:
    """Title, organization, location, dates: the parts the entry has."""
    return ", ".join(p for p in (_field(entry.get(k)) for k in ("title", "organization", "location")) if p) + (
        f" ({_dates(entry)})" if _dates(entry) else ""
    )


def _entry_text(entry: dict) -> str:
    lines = [f"[entry:{entry['id']}] {_field(entry.get('kind'))}: {_heading(entry)}"]
    lines += [f"  - {_field(b)}" for b in entry.get("bullets") or [] if _field(b)]
    if _field(entry.get("detail")):
        lines.append(f"  detail: {_field(entry.get('detail'))}")
    tags = [_field(t) for t in entry.get("tags") or [] if _field(t)]
    if tags:
        lines.append(f"  technologies: {', '.join(tags)}")
    if entry.get("parent_id"):
        lines.append(f"  about entry: {entry['parent_id']}")
    return "\n".join(lines)


_KIND_RANK = {kind: rank for rank, kind in enumerate(BankEntry.KIND_ORDER)}
_SEPARATOR = "\n\n"


def _bounded(entries: list[dict]) -> list[dict]:
    """The entries that fit in TAILOR_BANK_MAX_CHARS, in kind order (roles first, facts last; a stable sort, so the
    caller's order holds within a kind). Whole entries only: the first one that doesn't fit ends the list.
    `_tagged` only ever shortens text, so measuring before it is an upper bound."""
    room = settings.TAILOR_BANK_MAX_CHARS - len(service._tagged("experience_bank", ""))
    shown, used = [], 0
    for entry in sorted(entries, key=lambda e: _KIND_RANK.get(e.get("kind"), len(_KIND_RANK))):
        size = len(_entry_text(entry)) + (len(_SEPARATOR) if shown else 0)
        if used + size > room:
            break
        shown.append(entry)
        used += size
    return shown


def _render(shown: list[dict]) -> str:
    return service._tagged("experience_bank", _SEPARATOR.join(_entry_text(e) for e in shown))


def bank_block(entries: list[dict]) -> str:
    """The bank as Claude sees it: one `[entry:<id>]` group per entry inside an <experience_bank> tag, at most
    TAILOR_BANK_MAX_CHARS long. Identical entries give identical text (the prompt cache depends on it)."""
    return _render(_bounded(entries))


def _content(shown: list[dict], rest: str) -> list[dict]:
    """The bank as its own cached block (the default 5-minute TTL), then the step's own text."""
    return [
        {"type": "text", "text": _render(shown), "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": rest},
    ]


# --- the call -----------------------------------------------------------------------

def _ask(step: str, *, sonnet: bool, system: str, schema: dict, content: list[dict], visitor_id: int | None) -> dict:
    resp = service._call(
        service._client() if sonnet else service._simple_client(),
        model=settings.AI_MODEL_TAILOR if sonnet else settings.AI_MODEL_SIMPLE,
        effort=settings.TAILOR_EFFORT[step],
        feature="tailor-" + step.replace("_", "-"),
        visitor_id=visitor_id,
        fallback=False,
        max_tokens=settings.TAILOR_MAX_TOKENS[step],
        system=system,
        output_config=service._json_format(schema),
        messages=[{"role": "user", "content": content}],
    )
    return service._json_from(resp)


# --- normalizing helpers --------------------------------------------------------------

def _list(value) -> list:
    return value if isinstance(value, list) else []


def _dicts(value) -> list[dict]:
    return [item for item in _list(value) if isinstance(item, dict)]


def _known(entries: list[dict]) -> dict[str, str]:
    return {e["id"].lower(): e["id"] for e in entries}


def _clean_id(value, known: dict[str, str]) -> str | None:
    """The real id the model meant, or None. Accepts the marker's own forms: "[entry:<id>]", "entry:<id>"."""
    if not isinstance(value, str):
        return None
    s = _ID_PREFIX_RE.sub("", value.strip().strip("[]").strip())
    return known.get(s.strip().lower())


def _clean_ids(values, known: dict[str, str]) -> list[str]:
    out: list[str] = []
    for value in _list(values):
        entry_id = _clean_id(value, known)
        if entry_id and entry_id not in out:
            out.append(entry_id)
    return out


# --- select -------------------------------------------------------------------------

def select_entries(entries: list[dict], posting: str, *, visitor_id: int | None) -> dict:
    """The entries worth drawing on for the posting, in the model's order: real ids only, each once."""
    shown = _bounded(entries)
    rest = "Choose the entries for the job posting below.\n\n" + service._tagged("job_description", posting)
    data = _ask("select", sonnet=False, system=TAILOR_SELECT, schema=schemas.SELECT_SCHEMA,
                content=_content(shown, rest), visitor_id=visitor_id)
    return {"entry_ids": _clean_ids(data.get("entry_ids"), _known(shown))}


# --- find gaps ------------------------------------------------------------------------

def _topic(value) -> str:
    return " ".join(value.lower().split())[:_TOPIC_CHARS].strip() if isinstance(value, str) else ""


def find_gaps(entries: list[dict], posting: str, *, visitor_id: int | None) -> dict:
    """Questions for the person: `gap` (a requirement no entry shows; no entry id) and `number` (an entry that
    needs a figure; its real id). Ids are assigned here; at most MAX_QUESTIONS, each (kind, topic, entry) once."""
    shown = _bounded(entries)
    rest = "Find what the experience bank lacks for the job posting below.\n\n" + service._tagged(
        "job_description", posting
    )
    data = _ask("gaps", sonnet=False, system=TAILOR_GAPS, schema=schemas.GAPS_SCHEMA,
                content=_content(shown, rest), visitor_id=visitor_id)
    known = _known(shown)
    questions, seen = [], set()
    for raw in _list(data.get("questions")):
        if not isinstance(raw, dict) or raw.get("kind") not in ("gap", "number"):
            continue
        kind, topic = raw["kind"], _topic(raw.get("topic"))
        text = service._one_line(raw.get("text"), _QUESTION_CHARS)
        entry_id = _clean_id(raw.get("entry_id"), known) if kind == "number" else None
        if not topic or not text or (kind == "number" and entry_id is None) or (kind, topic, entry_id) in seen:
            continue
        seen.add((kind, topic, entry_id))
        questions.append({"id": uuid.uuid4().hex[:12], "kind": kind, "topic": topic, "entry_id": entry_id,
                          "text": text})
    return {"questions": questions[:MAX_QUESTIONS]}


# --- rewrite ----------------------------------------------------------------------------

def _cited(raw, known: dict[str, str], limit: int, *, drop_long: bool = False) -> dict | None:
    """A bullet or skill with its text cleaned and its citations checked; None when no text or no real id is left."""
    if not isinstance(raw, dict):
        return None
    text = service._one_line(raw.get("text"), 10**6 if drop_long else limit)
    if drop_long and len(text) > limit:
        return None  # half a skill is no use, so it is dropped, not cut (as the tailor keywords are)
    ids = _clean_ids(raw.get("entry_ids"), known)
    return {"text": text, "entry_ids": ids} if text and ids else None


def normalize_draft(data, entries: list[dict]) -> dict:
    """A draft the résumé can hold, where every bullet and skill cites at least one of `entries`: a role must be a
    role entry (once each), a bullet or skill left with no real id is dropped, text is cut to the résumé limits."""
    from apps.resumes.serializers import ResumeContentSerializer

    data = data if isinstance(data, dict) else {}
    limits = service._limits()
    known = _known(entries)
    role_ids = {e["id"] for e in entries if e.get("kind") == "role"}
    roles, seen_roles = [], set()
    for raw in _list(data.get("roles")):
        entry_id = _clean_id(raw.get("entry_id"), known) if isinstance(raw, dict) else None
        if entry_id not in role_ids or entry_id in seen_roles:
            continue
        seen_roles.add(entry_id)
        bullets = [b for b in (_cited(r, known, limits["bullet"]) for r in _list(raw.get("bullets"))) if b]
        roles.append({"entry_id": entry_id, "bullets": bullets[:MAX_BULLETS_PER_ROLE]})
    skills, seen_skills = [], set()
    for raw in _list(data.get("skills")):
        skill = _cited(raw, known, limits["skill"], drop_long=True)
        if skill and skill["text"].lower() not in seen_skills:
            seen_skills.add(skill["text"].lower())
            skills.append(skill)
    summary = service._one_line(data.get("summary"), 10**6)
    return {
        "summary": service._clamp(summary, limits["summary"], at_sentence=True),
        "roles": roles[: ResumeContentSerializer.MAX_ITEMS["workExperience"]],
        "skills": skills[:MAX_SKILLS],
    }


def _notes_text(notes: list[str]) -> str:
    lines = [service._clamp(" ".join(n.split()), _NOTE_CHARS) for n in notes if isinstance(n, str)]
    return "\n".join(f"- {line}" for line in lines if line)


def rewrite(entries: list[dict], posting: str, notes: list[str], *, visitor_id: int | None) -> dict:
    """A tailored draft built only from `entries`, every bullet and skill citing the entries it came from. `notes`
    (fact-check problems, declined topics) go in their own tag; the date is trusted, so it sits outside every tag."""
    shown = _bounded(entries)
    parts = [
        "Write a résumé tailored to the job posting below, from the experience bank above.",
        service._today_line(),
        service._tagged("job_description", posting),
    ]
    notes_text = _notes_text(notes)
    if notes_text:
        parts.append(service._tagged("revision_notes", notes_text))
    data = _ask("rewrite", sonnet=True, system=TAILOR_REWRITE, schema=schemas.REWRITE_SCHEMA,
                content=_content(shown, "\n\n".join(parts)), visitor_id=visitor_id)
    return {"draft": normalize_draft(data, shown)}


# --- the draft as text ------------------------------------------------------------------

def _draft_items(draft: dict) -> list[tuple[str, str, list[str]]]:
    """(reference, text, cited ids) for every claim line: "summary", then b1, b2, ... across the roles, then k1,
    k2, ... for the skills. Rendering and resolving a finding's reference both use this, so they agree."""
    items = [("summary", draft.get("summary") or "", [])]
    bullets = [b for role in _dicts(draft.get("roles")) for b in _dicts(role.get("bullets"))]
    items += [(f"b{i}", b.get("text") or "", _list(b.get("entry_ids"))) for i, b in enumerate(bullets, 1)]
    items += [(f"k{i}", s.get("text") or "", _list(s.get("entry_ids")))
              for i, s in enumerate(_dicts(draft.get("skills")), 1)]
    return items


def _draft_text(draft: dict, entries: list[dict] | None, *, for_check: bool) -> str:
    """The draft as lines. Role headings come from the bank entries (server text, not the model's claims). The
    fact-check copy shows each line's reference and citations; the score copy shows just the résumé."""
    by_id = {e["id"]: e for e in entries or []}
    refs = iter(_draft_items(draft))

    def line(indent: str) -> str:
        ref, text, ids = next(refs)
        if not for_check:
            return f"{indent}{_field(text)}"
        cites = f" (cites: {', '.join(_field(i) for i in ids)})" if ids else ""
        return f"{indent}[{ref}] {_field(text)}{cites}"

    lines = [line("" if for_check else "Summary: ")]
    for role in _dicts(draft.get("roles")):
        entry = by_id.get(role.get("entry_id"))
        heading = f": {_heading(entry)}" if entry else ""
        label = f"Role from entry {_field(role.get('entry_id'))}" if for_check else "Role"
        lines.append(f"\n{label}{heading}")
        lines += [line("  ") for _ in _dicts(role.get("bullets"))]
    skills = _dicts(draft.get("skills"))
    if skills:
        lines.append("\nSkills:")
        lines += [line("  ") for _ in skills]
    return "\n".join(lines)


# --- fact-check ----------------------------------------------------------------------------

def _claim_key(text: str) -> str:
    return " ".join(text.split()).casefold().rstrip(".")


def _resolve_claim(raw: dict, items: list[tuple[str, str, list[str]]]) -> str:
    """The claim as the draft has it, so the graph can find and remove it: the line its reference names, or the line
    whose text matches; for the summary, the model's quoted sentence. Otherwise the model's text, cleaned."""
    by_ref = {ref: text for ref, text, _ in items}
    ref = raw.get("ref").strip().strip("[]").strip().lower() if isinstance(raw.get("ref"), str) else ""
    claim = service._one_line(raw.get("claim"), service._limits()["summary"])
    if ref in by_ref and ref != "summary" and by_ref[ref]:
        return by_ref[ref]
    if ref == "summary":
        return claim or by_ref["summary"]
    by_text = {_claim_key(text): text for _, text, _ in items[1:] if text}
    return by_text.get(_claim_key(claim), claim)


def fact_check(entries: list[dict], draft: dict, *, visitor_id: int | None) -> dict:
    """Claims in the draft the bank doesn't support. Sees only the bank and the draft: no posting, no notes."""
    shown = _bounded(entries)
    rest = "Check the draft below against the experience bank above.\n\n" + service._tagged(
        "draft", _draft_text(draft, shown, for_check=True)
    )
    data = _ask("fact_check", sonnet=True, system=TAILOR_FACT_CHECK, schema=schemas.FACT_CHECK_SCHEMA,
                content=_content(shown, rest), visitor_id=visitor_id)
    known, items = _known(shown), _draft_items(draft)
    findings = []
    for raw in _list(data.get("findings")):
        if not isinstance(raw, dict) or raw.get("problem") not in ("untraceable", "conflict"):
            continue
        claim = _resolve_claim(raw, items)
        if not claim:
            continue
        findings.append({
            "claim": claim,
            "problem": raw["problem"],
            "entry_id": _clean_id(raw.get("entry_id"), known),
            "question": service._one_line(raw.get("question"), _QUESTION_CHARS) or None,
        })
    return {"findings": findings[:MAX_FINDINGS]}


# --- score -------------------------------------------------------------------------------------

def score(draft: dict, posting: str, *, visitor_id: int | None, entries: list[dict] | None = None) -> dict:
    """How well the draft matches the posting (0-100), whether another rewrite could clearly improve it, and
    `advice` for that rewrite: at most MAX_ADVICE one-line hints about what to emphasize, empty when good enough.

    The graph passes the run's `entries` (the same list the rewrite used): the bank goes first, cached, so the
    advice can point only at material the bank already supports, and each role shows its title, employer, and dates.
    When it loops back to rewrite, the graph passes the advice as rewrite notes, alongside the fact-check findings
    and declined topics. Without `entries` the model sees only the draft and the posting.
    """
    rest = (
        "Score the draft below against the job posting below it.\n\n"
        + service._tagged("draft", _draft_text(draft, entries, for_check=False))
        + "\n\n"
        + service._tagged("job_description", posting)
    )
    content = _content(_bounded(entries), rest) if entries else [{"type": "text", "text": rest}]
    data = _ask("score", sonnet=False, system=TAILOR_SCORE, schema=schemas.SCORE_SCHEMA, content=content,
                visitor_id=visitor_id)
    good_enough = data.get("good_enough") is True
    advice = [] if good_enough else [
        line for line in (service._one_line(a, _ADVICE_CHARS) for a in _list(data.get("advice"))) if line
    ]
    return {
        "match_score": service._score(data.get("match_score")),
        "good_enough": good_enough,
        "advice": advice[:MAX_ADVICE],
    }
