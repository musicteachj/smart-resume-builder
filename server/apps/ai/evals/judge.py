"""The LLM judge for the tailoring evals: which claims does the bank NOT support?

The deterministic graders catch invented numbers and citations that point nowhere; they can't tell that a
reworded bullet quietly added a tool. The judge reads the bank and the output's claims and lists the unsupported
ones. It is applied the same way to the workflow's draft and to the single-call baseline's suggested bullets, against
the same bank text, so the two are comparable.

The judge is a model call like any other: it goes through `service._call` (and so the dollar ledger, as feature
`eval-judge`), the bank and the claims reach it only inside tags, and its prompt ends with the untrusted-input
rule. Its answer is normalized before anything uses it.
"""

from __future__ import annotations

import re

from django.conf import settings

from apps.ai import prompts, service

from .graders import Check

FEATURE = "eval-judge"
NAME = "judge: every claim supported by the bank"
MAX_TOKENS = 4000  # thinking counts toward it; a cut-off judge would hide the worse side
MAX_CLAIMS_SENT = 80
MAX_LISTED = 20
CLAIM_CHARS = 300
REASON_CHARS = 200
UNSUPPORTED_PREFIX = "unsupported ("

JUDGE_SCHEMA = service._obj({
    "unsupported": {"type": "array", "items": service._obj({
        "claim": {"type": "string"},
        "reason": {"type": "string"},
    })},
})


def judge_claims(claims: list[str], bank: str, *, visitor_id: int | None = None) -> list[str]:
    """The claims the bank does not support, each as "claim (reason)", one line, at most MAX_LISTED. No call when
    there are no claims. Raises the service's errors like any other call."""
    claims = [" ".join(c.split()) for c in claims if isinstance(c, str) and c.strip()][:MAX_CLAIMS_SENT]
    if not claims:
        return []
    listed = "\n".join(f"{i}. {service._clamp(c, 400)}" for i, c in enumerate(claims, 1))
    user = (
        "Check the claims below against the experience bank below them.\n"
        + service._today_line()  # trusted, so outside the tags: role dates running to "present" need a today
        + "\n\n"
        + service._tagged("experience_bank", bank)
        + "\n\n"
        + service._tagged("draft", listed)
    )
    resp = service._call(
        service._client(),
        model=settings.AI_MODEL_TAILOR,
        effort="low",
        feature=FEATURE,
        visitor_id=visitor_id,
        fallback=False,
        max_tokens=MAX_TOKENS,
        system=prompts.EVAL_JUDGE,
        output_config=service._json_format(JUDGE_SCHEMA),
        messages=[{"role": "user", "content": user}],
    )
    return normalize(service._json_from(resp))


def normalize(data) -> list[str]:
    """One line per unsupported claim, clamped, deduplicated, at most MAX_LISTED. Anything else is ignored."""
    out: list[str] = []
    items = data.get("unsupported") if isinstance(data, dict) else None
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        claim = service._one_line(item.get("claim"), CLAIM_CHARS)
        reason = service._one_line(item.get("reason"), REASON_CHARS)
        if not claim:
            continue
        line = f"{claim} ({reason})" if reason else claim
        if line not in out:
            out.append(line)
    return out[:MAX_LISTED]


def unsupported_count(detail: str) -> int | None:
    """The count in a judge check's detail ("unsupported (2): ..."), or None when the judge didn't answer."""
    m = re.match(re.escape(UNSUPPORTED_PREFIX) + r"(\d+)\)", detail or "")
    return int(m.group(1)) if m else None


def llm_judge() -> Check:
    """Passes when the judge finds no unsupported claim; the detail lists them. `source` is the bank text. A judge
    that can't answer (refused, over budget, an upstream error) fails the check rather than passing it."""
    from .graders import _claim_text

    def fn(output, source):
        claims = [c for c in _claim_text(output, False).split("\n") if c.strip()]
        try:
            unsupported = judge_claims(claims, source)
        except service.AIServiceError as exc:
            return (False, f"judge failed: {type(exc).__name__}")
        if not unsupported:
            return (True, f"unsupported (0): 0 of {len(claims)} claims" + ("" if claims else " (judge not called)"))
        return (False, f"{UNSUPPORTED_PREFIX}{len(unsupported)}): " + " | ".join(unsupported))

    return Check(NAME, fn, baseline=True)
