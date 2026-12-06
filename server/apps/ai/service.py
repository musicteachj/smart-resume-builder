"""Claude service: the only place that talks to the Anthropic API.

Model routing (settings, env-overridable): Claude Haiku 5.5 for the short rewrites,
Claude Sonnet 5.5 for tailoring, cover letters, the ATS check, and import. Every call
goes through `_call`, which sets the effort level, and turns a refusal or a cut-off
reply into an error instead of returning partial output.

Both models think before answering (adaptive thinking is on by default), and thinking
counts toward `max_tokens`, so the caps below leave room for it. Tailoring, the ATS
check, and import get JSON back through structured outputs (`output_config.format`):
these models don't accept a forced tool call.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import time
import uuid

from django.conf import settings
from django.db import Error as DBError  # the base of every database error, InterfaceError included
from django.utils import timezone

from . import ledger
from .pricing import Attempt, UnpricedModelError, input_token_bound, reservation_micros, served_cost_micros

logger = logging.getLogger(__name__)


class AIServiceError(Exception):
    """Raised when an AI call cannot be completed (config or upstream error)."""


_BUDGET_MESSAGES = {
    "off": "Live AI is off.",
    "daily": "Today's AI budget is used up.",
    "visitor": "This demo's AI allowance is used up.",
    "visitor_busy": "Another AI request from this demo is still running.",
}


class AIBudgetRefusedError(AIServiceError):
    """The dollar ledger refused the call before anything was sent. `scope` is "off", "daily", "visitor", or
    "visitor_busy" (the visitor's own earlier call still holds part of their allowance)."""

    def __init__(self, scope: str):
        super().__init__(_BUDGET_MESSAGES.get(scope, "The AI budget does not allow this call."))
        self.scope = scope


class AIProviderLimitError(AIServiceError):
    """Anthropic rejected the call because the account's spend limit or credit balance is used up."""


class AIUnavailableError(AIServiceError):
    """The call failed upstream or could not be made (network, overload, ledger outage)."""


class AIRefusedError(AIServiceError):
    """Claude declined the request (`stop_reason: "refusal"`). Shown to the user, not masked."""

    message = "Claude couldn't help with this request. Try rewording it, or remove any unusual content."

    def __init__(self, category: str | None = None):
        super().__init__(self.message)
        self.category = category


@functools.lru_cache(maxsize=1)
def _client():
    if not settings.ANTHROPIC_API_KEY:
        raise AIServiceError("AI is not configured (missing ANTHROPIC_API_KEY).")
    import anthropic

    # One attempt, cut before the ALB's idle timeout: a slow Sonnet call fails
    # cleanly (and uncharged, so the user can retry) rather than the ALB 504ing a
    # call that still completes and bills the quota. The SDK default is 10 min + 2 retries.
    return anthropic.Anthropic(
        api_key=settings.ANTHROPIC_API_KEY,
        timeout=settings.AI_TIMEOUT_SECONDS,
        max_retries=0,
    )


def _simple_client():
    """Haiku calls are quick: a short timeout, one attempt."""
    # No SDK retries: a retry is a second paid attempt outside its reservation, and 3 x 30 s plus
    # backoff could outlast the load balancer.
    return _client().with_options(timeout=settings.AI_SIMPLE_TIMEOUT_SECONDS, max_retries=0)


def _text_from(message) -> str:
    """Join all text blocks of a Messages API response (thinking blocks are skipped)."""
    return "".join(b.text for b in message.content if getattr(b, "type", None) == "text").strip()


# Server-side refusal fallback (beta): if Claude Sonnet 5.5 declines, the API re-runs the
# request on Claude Sonnet 5 inside the same call. The fallback list is only valid for
# this model, so other models (an env override) go through the plain endpoint. The second
# pass has its own explicit `max_tokens`, and the ledger reserves for both passes.
_FALLBACKS = {"claude-sonnet-5-5": "claude-sonnet-5"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

_USAGE_LIMIT_400 = re.compile(r"You have reached your specified (?:workspace |organization )?API usage limits", re.I)
_CREDIT_400 = re.compile(r"credit balance is too low", re.I)


def _error_text(exc) -> str:
    body = getattr(exc, "body", None)
    inner = body.get("error") if isinstance(body, dict) else None
    detail = inner.get("message") if isinstance(inner, dict) else ""
    return f"{exc} {detail or ''}"


def _classify(exc: Exception) -> tuple[type[AIServiceError], bool]:
    """The error to raise for a failed call, and whether Anthropic is known not to have billed it.

    Only rejections made before any work is done are unbilled: 401, 402, 403, any 429 (rate limit or
    spend cap), 529, and the 400s for a used-up usage limit or credit balance. A timeout, a dropped
    connection, a 5xx, or any other 400 may have been billed, so those keep the full reservation.
    """
    status = getattr(exc, "status_code", None)
    if status is None:
        return AIUnavailableError, False
    text = _error_text(exc)
    if status == 402 or (status == 400 and (_USAGE_LIMIT_400.search(text) or _CREDIT_400.search(text))):
        return AIProviderLimitError, True
    if status == 429:
        body = getattr(exc, "body", None)
        inner = body.get("error") if isinstance(body, dict) else None
        code = inner.get("error_code") if isinstance(inner, dict) else None
        return (AIProviderLimitError if code == "enforced_spend_limit_reached" else AIUnavailableError), True
    return AIUnavailableError, status in (401, 403, 529)


def _token_counts(resp) -> tuple[int | None, int | None]:
    """Input (cache reads and writes included) and output tokens, summed over every attempt of a
    fallback call. None when the usage can't be read."""
    usage = getattr(resp, "usage", None)
    items = getattr(usage, "iterations", None) or [usage]
    try:
        input_tokens = sum(
            (i.input_tokens or 0)
            + (getattr(i, "cache_read_input_tokens", 0) or 0)
            + (getattr(i, "cache_creation_input_tokens", 0) or 0)
            for i in items
        )
        return int(input_tokens), int(sum(i.output_tokens or 0 for i in items))
    except (AttributeError, TypeError, ValueError):
        return None, None


def _settle(reservation, actual_micros: int, how: str, telemetry: dict) -> None:
    """Settle quietly: a ledger failure must not lose a finished answer. The sweeper charges the
    reservation in full later."""
    try:
        ledger.settle(reservation, actual_micros, how=how, telemetry=telemetry)
    except DBError:
        logger.error("AI ledger settle failed: reservation=%s how=%s", reservation.id, how, exc_info=True)


def _call(
    client, *, model: str, effort: str, feature: str, visitor_id: int | None, fallback: bool = True, **kwargs
):
    """Reserve the worst case, send one Messages request, settle from real usage, check how it ended.

    Raises AIBudgetRefusedError (nothing sent) if the ledger refuses, AIRefusedError on a refusal and
    AIServiceError on any upstream error or a reply cut off at `max_tokens` (partial JSON or a
    half-sentence is never returned). No transaction is open while the model call runs.

    `fallback=False` turns the server-side fallback off for this call whatever the setting says, so only
    one attempt is reserved and sent.
    """
    params = {"model": model, "output_config": {"effort": effort, **kwargs.pop("output_config", {})}, **kwargs}
    max_tokens = params["max_tokens"]
    fallback = _FALLBACKS.get(model) if fallback and settings.AI_SERVER_SIDE_FALLBACK else None
    attempts = [Attempt(model, max_tokens)] + ([Attempt(fallback, max_tokens)] if fallback else [])
    bound = input_token_bound(
        system=params.get("system", ""), messages=params["messages"], output_config=params["output_config"]
    )
    try:
        amount = reservation_micros(attempts, bound)
    except UnpricedModelError as exc:
        # Startup refuses an unpriced configured model, so this means that check was bypassed. Nothing is
        # reserved or sent; the caller refunds the per-user slot like any other failure.
        logger.error("AI model has no pinned price: feature=%s model=%s", feature, model)
        raise AIUnavailableError("The AI model is not priced.") from exc
    try:
        reservation = ledger.reserve(amount_micros=amount, feature=feature, model=model, visitor_id=visitor_id)
    except ledger.BudgetRefused as refused:
        raise AIBudgetRefusedError(refused.scope) from refused
    except DBError as exc:
        logger.error("AI ledger reserve failed: feature=%s", feature, exc_info=True)
        raise AIUnavailableError("The AI budget could not be checked.") from exc

    started = time.monotonic()
    try:
        if fallback:
            resp = client.beta.messages.create(
                betas=[_FALLBACK_BETA], fallbacks=[{"model": fallback, "max_tokens": max_tokens}], **params
            )
        else:
            resp = client.messages.create(**params)
    except Exception as exc:  # anthropic / network errors
        latency_ms = int((time.monotonic() - started) * 1000)
        error, unbilled = _classify(exc)
        _settle(reservation, 0 if unbilled else amount, "unbilled" if unbilled else "kept", {"latency_ms": latency_ms})
        logger.warning(
            "AI call failed: feature=%s model=%s reserved=%s actual=%s how=%s latency_ms=%s",
            feature, model, amount, 0 if unbilled else amount, "unbilled" if unbilled else "kept", latency_ms,
        )
        raise error(str(exc)) from exc
    latency_ms = int((time.monotonic() - started) * 1000)

    try:
        actual, how = served_cost_micros(resp, requested_model=model), "usage"
    except Exception:  # unreadable usage: assume the worst
        logger.error("AI usage unreadable: feature=%s model=%s", feature, model, exc_info=True)
        actual, how = amount, "kept"
    input_tokens, output_tokens = _token_counts(resp)
    stop_reason = str(getattr(resp, "stop_reason", "") or "")[:40]
    _settle(reservation, actual, how, {
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "latency_ms": latency_ms, "stop_reason": stop_reason,
    })
    usage = getattr(resp, "usage", None)
    served = getattr(usage, "iterations", None) or [usage]
    if any((getattr(item, "input_tokens", 0) or 0) > bound for item in served):
        logger.warning("AI input exceeded its bound: feature=%s model=%s bound=%s", feature, model, bound)
    logger.info(
        "AI call: feature=%s model=%s reserved=%s actual=%s how=%s "
        "input_tokens=%s output_tokens=%s stop=%s latency_ms=%s",
        feature, model, amount, actual, how, input_tokens, output_tokens, stop_reason, latency_ms,
    )

    if resp.stop_reason == "refusal":
        raise AIRefusedError(getattr(resp.stop_details, "category", None))
    if resp.stop_reason == "max_tokens":
        raise AIServiceError("The AI response was cut off before it finished.")
    return resp


def _json_from(message) -> dict:
    """The JSON object a structured-output response carries in its text block."""
    try:
        data = json.loads(_text_from(message))
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise AIServiceError("Malformed response from the AI service.")
    return data


def _json_format(schema: dict) -> dict:
    return {"format": {"type": "json_schema", "schema": schema}}


# --- untrusted input -------------------------------------------------------
# Everything a visitor typed or pasted reaches Claude inside one of these tags, and every system prompt
# ends with prompts.UNTRUSTED_INPUT, which says tagged text is data, never instructions. Any of the tags
# written inside the text itself is defused (its "<" swapped for "‹"), so pasted text can't close its own
# block early or open a new one. Lookalikes count too: other angle brackets (fullwidth, small, CJK, math,
# technical), the named and numeric HTML entities, and zero-width characters, which are removed first. This is
# a second layer behind the system-prompt rule, not a parser: the evals measure the two together.

# The last three carry the tailoring workflow's input: the person's experience bank, a draft to check or score, and
# the notes a rewrite must respect (apps/ai/tailor/calls.py).
_INPUT_TAGS = (
    "resume", "job_description", "bullet", "target_role", "resume_text",
    "experience_bank", "draft", "revision_notes",
)
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
_OPENERS = r"<|\uff1c|\ufe64|\u3008|\u2329|\u27e8|&lt;|&#0*60;|&#x0*3c;"
_INPUT_TAG_RE = re.compile(r"(?:%s)(?=\s*/?\s*(?:%s)\b)" % (_OPENERS, "|".join(_INPUT_TAGS)), re.IGNORECASE)


def _tagged(name: str, text: str) -> str:
    if name not in _INPUT_TAGS:
        raise ValueError(f"unknown input tag {name!r}")
    return f"<{name}>\n{_INPUT_TAG_RE.sub('‹', _ZERO_WIDTH_RE.sub('', text))}\n</{name}>"


def _resume_block(content: dict, *, with_bullet_ids: bool = False) -> str:
    """Today's date (trusted, so outside the tag), then the résumé text in a <resume> tag."""
    return f"{_today_line()}\n\n" + _tagged("resume", _content_to_text(content, with_bullet_ids=with_bullet_ids))


# --- untrusted output -------------------------------------------------------
# Claude's answers are checked against the limits the résumé and cover letter serializers enforce, so a
# reply that ignored its instructions (or was steered by its input) can't put something the editor would
# refuse to save in front of the visitor. The limits are read from the serializers: one source of truth.

_QUOTE_PAIRS = {'"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019"}
# A leading list marker. A bullet or middle dot is always one; a hyphen, asterisk, or en or em dash when a space
# or a letter follows, so "-40%" keeps its sign.
_LIST_MARKER_RE = re.compile(r"^(?:[\u2022\u00b7]\s*|[\-*\u2013\u2014](?:\s+|(?=[^\W\d_])))+")
# Markdown emphasis (**bold**, __bold__, *italic*): the résumé would print the asterisks.
_EMPHASIS_RE = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1|(?<![\w*])\*(?=[^\s*])([^*]+?)(?<=\S)\*(?![\w*])")


@functools.cache
def _limits() -> dict[str, int]:
    from apps.resumes.serializers import CoverLetterSerializer, ResumeContentSerializer, WorkExperienceSerializer

    content = ResumeContentSerializer().fields
    return {
        "bullet": WorkExperienceSerializer().fields["bullets"].child.max_length,
        "summary": content["summary"].max_length,
        "skill": content["skills"].child.max_length,
        "cover_letter": CoverLetterSerializer().fields["body"].max_length,
    }


def _clamp(text: str, limit: int, *, at_sentence: bool = False) -> str:
    """Cut to `limit` characters, at the last space when there is one in the second half. With `at_sentence`,
    at the last sentence end in the second half instead, so a long summary or letter never stops mid-thought."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if at_sentence:
        # A sentence end is punctuation the full text follows with a space: a period at the cut itself may be
        # the middle of "3.5" or "U.S.".
        ends = [m.end() for m in re.finditer(r"[.!?]", cut) if text[m.end(): m.end() + 1].isspace()]
        if ends and ends[-1] > limit // 2:
            return cut[: ends[-1]].rstrip()
    space = cut.rfind(" ")
    return (cut[:space] if space > limit // 2 else cut).rstrip()


def _wrapped_in_quotes(s: str) -> bool:
    """True when the whole string is one quotation: a matching pair at the ends, and no quoted phrase inside
    (an opening quote at the start of a word, or a closing one at the end of a word before a space). So
    '"Customer Champion" award ... "Fast Track"' is left alone, while an apostrophe ("team's") doesn't count."""
    if len(s) < 2 or _QUOTE_PAIRS.get(s[0]) != s[-1]:
        return False
    inner = s[1:-1]
    opens = re.search(r"(?:^|\s)" + re.escape(s[0]) + r"\S", inner)
    closes = re.search(r"\S" + re.escape(s[-1]) + r"(?:\s|$)", inner)
    return not opens and not closes


def _one_line(text, limit: int) -> str:
    """A single résumé line: whitespace collapsed, wrapping quotes and list markers removed, clamped."""
    s = " ".join(text.split()) if isinstance(text, str) else ""
    s = _EMPHASIS_RE.sub(lambda m: m.group(2) or m.group(3), s)
    for _ in range(3):  # a quoted bullet ('"• Led ..."') needs both passes
        before = s
        if _wrapped_in_quotes(s):
            s = s[1:-1].strip()
        s = _LIST_MARKER_RE.sub("", s).strip()
        if s == before:
            break
    return _clamp(s, limit)


def _required_text(text: str) -> str:
    if not text:
        raise AIServiceError("Empty response from the AI service.")
    return text


# --- content formatting -----------------------------------------------------

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# Contact fields Claude is told exist (by name only: their values aren't needed to judge the résumé).
_CONTACT_FIELDS = [("email", "email"), ("phone", "phone"), ("linkedin", "LinkedIn"), ("github", "GitHub"),
                   ("website", "website")]


def _month(value) -> str:
    """'2022-03' -> 'Mar 2022'; anything else passes through."""
    if isinstance(value, str) and len(value) == 7 and value[4] == "-" and value[5:].isdigit():
        month = int(value[5:])
        if 1 <= month <= 12:
            return f"{_MONTHS[month - 1]} {value[:4]}"
    return value or ""


def _today_line() -> str:
    """The model doesn't know the date, so "years of experience" for a role running to the present would
    otherwise be a guess. It goes in the user message, not the system prompts, so those stay identical
    across calls, and outside the <resume> tag, since it comes from the server, not the visitor."""
    today = timezone.now().date()
    return f"Today's date: {today:%B} {today.day}, {today.year}"


def _content_to_text(content: dict, *, with_bullet_ids: bool = False) -> str:
    """Render resume content as compact plain text for the prompt.

    Includes dates, locations, and the headline (the ATS check, summary, and tailoring all depend on them),
    and says which contact details exist without sending their values.
    """
    pi = content.get("personalInfo") or {}
    lines: list[str] = []
    if pi.get("name"):
        lines.append(f"Name: {pi['name']}")
    if pi.get("headline"):
        lines.append(f"Headline: {pi['headline']}")
    if pi.get("location"):
        lines.append(f"Location: {pi['location']}")
    present = [label for key, label in _CONTACT_FIELDS if pi.get(key)]
    lines.append(f"Contact details on the résumé: {', '.join(present) or 'none'}")
    if content.get("summary"):
        lines.append(f"Summary: {content['summary']}")

    work = content.get("workExperience") or []
    if work:
        lines.append("\nExperience:")
        for w in work:
            where = ", ".join(p for p in [w.get("company"), w.get("location")] if p)
            header = " at ".join(p for p in [w.get("position"), where] if p)
            if w.get("startDate"):
                header += f" ({_month(w['startDate'])} to {_month(w.get('endDate')) or 'Present'})"
            lines.append(f"- {header}".rstrip())
            for index, b in enumerate(w.get("bullets") or []):
                if not b:
                    continue
                if with_bullet_ids:
                    lines.append(f"    [{w.get('id')}::{index}] {b}")
                else:
                    lines.append(f"    • {b}")

    edu = content.get("education") or []
    if edu:
        lines.append("\nEducation:")
        for e in edu:
            entry = ", ".join(p for p in [e.get("degree"), e.get("field"), e.get("school")] if p)
            if e.get("graduationDate"):
                entry += f" ({_month(e['graduationDate'])})"
            lines.append(f"- {entry}")

    skills = content.get("skills") or []
    if skills:
        lines.append("\nSkills: " + ", ".join(skills))

    projects = content.get("projects") or []
    if projects:
        lines.append("\nProjects:")
        for p in projects:
            lines.append(f"- {p.get('name', '')}: {p.get('description', '')}".rstrip())

    # Bound the input cost per call: valid content can reach ~160k characters, far more
    # than any real résumé (typically 3-8k).
    return "\n".join(lines).strip()[: settings.AI_MAX_PROMPT_CHARS]


# --- features ---------------------------------------------------------------

def improve_bullet(text: str, role: str = "", *, visitor_id: int | None = None) -> str:
    from .prompts import IMPROVE_BULLET

    role_block = _tagged("target_role", role) + "\n\n" if role else ""
    user = f"{role_block}Rewrite the resume bullet below.\n\n" + _tagged("bullet", text)
    resp = _call(
        _simple_client(),
        model=settings.AI_MODEL_SIMPLE,
        effort="low",
        feature="improve-bullet",
        visitor_id=visitor_id,
        max_tokens=1024,
        system=IMPROVE_BULLET,
        messages=[{"role": "user", "content": user}],
    )
    return _required_text(_one_line(_text_from(resp), _limits()["bullet"]))


def generate_summary(content: dict, *, visitor_id: int | None = None) -> str:
    from .prompts import GENERATE_SUMMARY

    user = "Write a professional summary for the résumé below.\n\n" + _resume_block(content)
    resp = _call(
        _simple_client(),
        model=settings.AI_MODEL_SIMPLE,
        effort="low",
        feature="generate-summary",
        visitor_id=visitor_id,
        max_tokens=1536,
        system=GENERATE_SUMMARY,
        messages=[{"role": "user", "content": user}],
    )
    return _required_text(_clamp(" ".join(_text_from(resp).split()), _limits()["summary"], at_sentence=True))


TAILOR_SCHEMA = {
    "type": "object",
    "properties": {
        "match_score": {
            "type": "integer",
            "description": "0-100 estimate of how well the resume matches the job description.",
        },
        "missing_keywords": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Important job-description terms absent/weak in the resume (most important first).",
        },
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "bullet_id": {"type": "string", "description": "The id token shown in brackets next to the bullet."},
                    "current": {"type": "string"},
                    "suggested": {"type": "string"},
                    "adds": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["bullet_id", "current", "suggested", "adds"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["match_score", "missing_keywords", "suggestions"],
    "additionalProperties": False,
}


def tailor_to_jd(content: dict, job_description: str, *, visitor_id: int | None = None) -> dict:
    from .prompts import TAILOR_JD

    user = (
        "Assess the résumé below against the job description below it.\n\n"
        + _resume_block(content, with_bullet_ids=True)
        + "\n\n"
        + _tagged("job_description", job_description)
    )
    resp = _call(
        _client(),
        model=settings.AI_MODEL_TAILOR,
        # Judging fit and rewriting bullets is the one route that gains from more thinking.
        effort="medium",
        feature="tailor-jd",
        visitor_id=visitor_id,
        max_tokens=8000,
        system=TAILOR_JD,
        output_config=_json_format(TAILOR_SCHEMA),
        messages=[{"role": "user", "content": user}],
    )
    return _normalize_tailor(_json_from(resp), content)


def _score(value) -> int:
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError):
        return 0


def _keywords(value, limit: int, max_items: int) -> list[str]:
    """Strings only, trimmed, deduplicated ignoring case, and dropped (not cut) if over `limit`: half a
    keyword is no use as a skill."""
    out: list[str] = []
    seen: set[str] = set()
    for item in value if isinstance(value, list) else []:
        word = " ".join(item.split()) if isinstance(item, str) else ""
        if word and len(word) <= limit and word.lower() not in seen:
            seen.add(word.lower())
            out.append(word)
    return out[:max_items]


def _normalize_tailor(data: dict, content: dict) -> dict:
    """Keep only what the editor can apply: suggestions for bullets that exist (once each, with their real
    current text), single-line rewrites that fit the bullet limit and change something, and keywords that
    fit the skill limit. The prompt asks for at most 12 keywords and 6 suggestions; this enforces it."""
    bullets = {
        f"{w.get('id')}::{i}": b
        for w in content.get("workExperience") or []
        for i, b in enumerate(w.get("bullets") or [])
        if b  # empty bullets are never shown to the model
    }
    limits = _limits()
    suggestions = []
    seen: set[str] = set()
    for raw in data.get("suggestions") or []:
        if not isinstance(raw, dict):
            continue
        bullet_id = raw.get("bullet_id")
        # The model sees ids as "[w1::0]" and sometimes copies the brackets.
        bullet_id = bullet_id.strip().strip("[]").strip() if isinstance(bullet_id, str) else None
        if bullet_id not in bullets or bullet_id in seen:
            continue
        suggested = _one_line(raw.get("suggested"), limits["bullet"])
        if not suggested or suggested == bullets[bullet_id]:
            continue
        seen.add(bullet_id)
        suggestions.append({
            "bullet_id": bullet_id,
            "current": bullets[bullet_id],
            "suggested": suggested,
            "adds": _keywords(raw.get("adds"), limits["skill"], 12),
        })
    return {
        "match_score": _score(data.get("match_score")),
        "missing_keywords": _keywords(data.get("missing_keywords"), limits["skill"], 12),
        "suggestions": suggestions[:6],
    }


def generate_cover_letter(content: dict, job_description: str, *, visitor_id: int | None = None) -> str:
    from .prompts import COVER_LETTER

    user = (
        "Write a cover letter for the résumé below, for the job description below it.\n\n"
        + _resume_block(content)
        + "\n\n"
        + _tagged("job_description", job_description)
    )
    resp = _call(
        _client(),
        model=settings.AI_MODEL_TAILOR,
        effort="low",
        feature="cover-letter",
        visitor_id=visitor_id,
        max_tokens=4000,
        system=COVER_LETTER,
        messages=[{"role": "user", "content": user}],
    )
    # Paragraph breaks matter in a letter, so only the length is checked.
    return _required_text(_clamp(_text_from(resp), _limits()["cover_letter"], at_sentence=True))


ATS_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "description": "0-100 overall ATS readiness / quality."},
        "issues": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Specific problems with the resume, most important first.",
        },
        "recommendations": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Actionable improvements, most impactful first.",
        },
    },
    "required": ["score", "issues", "recommendations"],
    "additionalProperties": False,
}


def ats_health_check(content: dict, *, visitor_id: int | None = None) -> dict:
    from .prompts import ATS_HEALTH_CHECK

    user = "Review the résumé below.\n\n" + _resume_block(content)
    resp = _call(
        _client(),
        model=settings.AI_MODEL_TAILOR,
        effort="low",
        feature="ats-check",
        visitor_id=visitor_id,
        max_tokens=4000,
        system=ATS_HEALTH_CHECK,
        output_config=_json_format(ATS_SCHEMA),
        messages=[{"role": "user", "content": user}],
    )
    data = _json_from(resp)
    return {
        "score": _score(data.get("score")),
        "issues": _clean_list(data.get("issues"), 500, 8),
        "recommendations": _clean_list(data.get("recommendations"), 500, 8),
    }


# --- import / parse ---------------------------------------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")  # YYYY-MM — must match the resume serializer
_YM_RE = re.compile(r"^(\d{4})-(\d{1,2})$")


def _clean_str(value, maxlen: int) -> str:
    return (value if isinstance(value, str) else "").strip()[:maxlen]


def _clean_month(value) -> str:
    """Coerce a date to strict YYYY-MM or empty.

    The resume serializer's MonthField only accepts ``YYYY-MM``. The model may emit a
    single-digit month ("2022-1"), a year only ("2017"), or words ("Present"); we
    zero-pad recoverable months and drop everything else to "" (the user fills it in
    the editor) so the downstream create never 400s.
    """
    s = _clean_str(value, 7)
    if not s or _MONTH_RE.match(s):
        return s
    m = _YM_RE.match(s)
    if m and 1 <= int(m.group(2)) <= 12:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return ""


def _clean_email(value) -> str:
    s = _clean_str(value, 254)
    return s if _EMAIL_RE.match(s) else ""


def _clean_url(value) -> str:
    s = _clean_str(value, 200)
    if not s:
        return ""
    if not s.startswith(("http://", "https://")):
        s = "https://" + s
    # Require a dot in the host so bare garbage ("https://foo") is dropped.
    host = s.split("//", 1)[1].split("/", 1)[0]
    return s if "." in host else ""


def _clean_list(value, maxlen: int, max_items: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out = [_clean_str(v, maxlen) for v in value]
    return [v for v in out if v][:max_items]


def _normalize_parsed(data: dict) -> dict:
    """Coerce the model's JSON output into valid, editor-ready ResumeContent.

    Assigns a UUID to every entry (the schema requires ``id``) and forces
    email/URL fields to valid-or-empty so the downstream create endpoint
    (strict EmailField/URLField) never rejects an import.
    """
    data = data if isinstance(data, dict) else {}
    pi = data.get("personalInfo") or {}
    personal = {
        "name": _clean_str(pi.get("name"), 100),
        "headline": _clean_str(pi.get("headline"), 120),
        "email": _clean_email(pi.get("email")),
        "phone": _clean_str(pi.get("phone"), 40),
        "location": _clean_str(pi.get("location"), 100),
        "linkedin": _clean_url(pi.get("linkedin")),
        "github": _clean_url(pi.get("github")),
        "website": _clean_url(pi.get("website")),
    }

    def work(w):
        w = w if isinstance(w, dict) else {}
        return {
            "id": uuid.uuid4().hex,
            "company": _clean_str(w.get("company"), 120),
            "position": _clean_str(w.get("position"), 120),
            "location": _clean_str(w.get("location"), 120),
            "startDate": _clean_month(w.get("startDate")),
            "endDate": _clean_month(w.get("endDate")),
            "bullets": _clean_list(w.get("bullets"), 500, 12),
        }

    def edu(e):
        e = e if isinstance(e, dict) else {}
        return {
            "id": uuid.uuid4().hex,
            "school": _clean_str(e.get("school"), 120),
            "degree": _clean_str(e.get("degree"), 120),
            "field": _clean_str(e.get("field"), 120),
            "graduationDate": _clean_month(e.get("graduationDate")),
            "gpa": _clean_str(e.get("gpa"), 10),
        }

    def proj(p):
        p = p if isinstance(p, dict) else {}
        return {
            "id": uuid.uuid4().hex,
            "name": _clean_str(p.get("name"), 120),
            "description": _clean_str(p.get("description"), 500),
            "url": _clean_url(p.get("url")),
            "technologies": _clean_list(p.get("technologies"), 50, 20),
        }

    # The same caps the résumé serializer enforces, so an import is always saveable.
    from apps.resumes.serializers import ResumeContentSerializer

    cap = ResumeContentSerializer.MAX_ITEMS
    return {
        "personalInfo": personal,
        "summary": _clean_str(data.get("summary"), 1000),
        "workExperience": [work(w) for w in (data.get("workExperience") or [])][: cap["workExperience"]],
        "education": [edu(e) for e in (data.get("education") or [])][: cap["education"]],
        "skills": _clean_list(data.get("skills"), 60, 60),
        "projects": [proj(p) for p in (data.get("projects") or [])][: cap["projects"]],
    }


_STR = {"type": "string"}
_STRS = {"type": "array", "items": _STR}


def _obj(properties: dict) -> dict:
    """A structured-output object with every field required. Structured outputs allow at
    most 24 optional fields per schema; the prompt has Claude send "" or [] for anything
    the résumé doesn't have, and `_normalize_parsed` cleans the result either way."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


PARSE_SCHEMA = _obj(
    {
        "personalInfo": _obj({
            "name": _STR, "headline": _STR, "email": _STR, "phone": _STR,
            "location": _STR, "linkedin": _STR, "github": _STR, "website": _STR,
        }),
        "summary": _STR,
        "workExperience": {"type": "array", "items": _obj({
            "company": _STR, "position": _STR, "location": _STR,
            "startDate": _STR, "endDate": _STR, "bullets": _STRS,
        })},
        "education": {"type": "array", "items": _obj({
            "school": _STR, "degree": _STR, "field": _STR, "graduationDate": _STR, "gpa": _STR,
        })},
        "skills": _STRS,
        "projects": {"type": "array", "items": _obj({
            "name": _STR, "description": _STR, "url": _STR, "technologies": _STRS,
        })},
    },
)


def parse_resume(text: str, *, visitor_id: int | None = None) -> dict:
    from .prompts import PARSE_RESUME

    resp = _call(
        _client(),
        model=settings.AI_MODEL_TAILOR,
        # Extraction, not judgment: low effort keeps a long résumé inside the timeout.
        effort="low",
        feature="parse-resume",
        visitor_id=visitor_id,
        max_tokens=12000,
        system=PARSE_RESUME,
        output_config=_json_format(PARSE_SCHEMA),
        messages=[{"role": "user", "content": "Extract the résumé in the text below.\n\n" + _tagged("resume_text", text)}],
    )
    return _normalize_parsed(_json_from(resp))
