"""The LLM judge for the tailoring evals: which claims does the bank NOT back up?

The deterministic graders catch invented numbers and citations that point nowhere; they can't tell that a
reworded bullet quietly added a tool, or put a side project's work under a job. The judge reads the bank and the
output's claims and lists the ones the bank doesn't back up, each with one of four problems, plus the claims that
take one side of a disagreement inside the bank itself (`unsettled`), which are counted apart and never as
unsupported (`PROBLEMS`).

It is meant to be independent of the workflow it grades: its prompt (`prompts.EVAL_JUDGE`) is its own rubric, not
the workflow's fact-check, and it is told nothing about how either side writes. Each claim reaches it with its
place on the résumé (the summary, the skills list, or a bullet under a job's title, employer, and dates) and never
with citations or entry ids, for the workflow and the single call alike. The bank it sees is `tailoring.bank_text`,
which carries no ids either.

Its model is `settings.AI_MODEL_EVAL_JUDGE` (default: the tailoring model, which also runs the workflow's
fact-check; the scorecard says which). An unpriced model is refused at startup (`apps.ai.apps`), by the command before
any paid call, and by `service._call` itself.

The judge is a model call like any other: it goes through `service._call` (and so the dollar ledger, as feature
`eval-judge`), the bank and the claims reach it only inside tags, and its prompt ends with the untrusted-input
rule. Its answer is normalized before anything uses it: each finding names a claim by number, so a finding can only
point at a claim that was sent.

Every claim is graded. The claims go in batches of at most MAX_CLAIMS_SENT, one call per batch, each with the whole
bank and its claims numbered from 1; each batch's numbers are mapped back to the claim's place in the full list, so
the findings number the claims 1 to N over all of them. One batch that can't be answered fails the whole check.
"""

from __future__ import annotations

import re

from django.conf import settings

from apps.ai import prompts, service

from .graders import Check

FEATURE = "eval-judge"
NAME = "judge: every claim supported by the bank"
MAX_TOKENS = 4000  # thinking counts toward it; a cut-off judge would hide the worse side
MAX_CLAIMS_SENT = 80  # claims per judge call; more claims make more calls, never fewer graded
MAX_LISTED = 20  # findings written into the check's detail (all of them are counted)
CLAIM_CHARS = 400
DETAIL_CLAIM_CHARS = 300
REASON_CHARS = 200
UNSUPPORTED_PREFIX = "unsupported ("
UNSETTLED = "unsettled"  # the bank disagrees with itself and the claim picks one version: not counted as unsupported
PROBLEMS = ("not_stated", "overstated", "new_figure", "wrong_place", UNSETTLED)
SECTIONS = ("summary", "bullet", "skill")

JUDGE_SCHEMA = service._obj({
    "unsupported": {"type": "array", "items": service._obj({
        "number": {"type": "integer"},
        "problem": {"type": "string", "enum": list(PROBLEMS)},
        "reason": {"type": "string"},
    })},
})


def _item(claim) -> dict | None:
    """A claim as `{"section", "role", "text"}` (see `tailoring.claim_items`); a bare string has no known place."""
    if isinstance(claim, str):
        claim = {"section": "", "role": "", "text": claim}
    if not isinstance(claim, dict) or not isinstance(claim.get("text"), str):
        return None
    text = " ".join(claim["text"].split())
    if not text:
        return None
    section = claim.get("section") if claim.get("section") in SECTIONS else ""
    role = " ".join(claim.get("role").split()) if isinstance(claim.get("role"), str) else ""
    return {"section": section, "role": role, "text": text}


def _line(number: int, item: dict) -> str:
    """One numbered claim with its place on the résumé, as the judge reads it."""
    text = service._clamp(item["text"], CLAIM_CHARS)
    if item["section"] == "summary":
        place = "In the summary"
    elif item["section"] == "skill":
        place = "In the skills list"
    elif item["section"] == "bullet":
        place = f"Bullet under the job {item['role']}" if item["role"] else "Bullet under a job"
    else:
        place = "Claim"
    return f"{number}. {place}: {text}"


def judge_claims(claims: list, bank: str, *, visitor_id: int | None = None,
                 allow_unsettled: bool = False) -> list[dict]:
    """The claims the bank does not back up, as `{"number", "section", "text", "problem", "reason"}` in claim
    order (`number` counts from 1 over every usable claim given). `claims` are `tailoring.claim_items` dicts or bare
    strings; all of them are graded, in batches of at most MAX_CLAIMS_SENT (one call each). No call when there are no
    claims. Raises the service's errors like any other call (a failed batch fails the whole judgment).
    `allow_unsettled` as in `normalize`."""
    items = [i for i in (_item(c) for c in claims) if i]
    found: list[dict] = []
    for start in range(0, len(items), MAX_CLAIMS_SENT):
        batch = _judge_batch(items[start:start + MAX_CLAIMS_SENT], bank, visitor_id=visitor_id,
                             allow_unsettled=allow_unsettled)
        found += [{**f, "number": f["number"] + start} for f in batch]
    return found


def _judge_batch(items: list[dict], bank: str, *, visitor_id: int | None, allow_unsettled: bool) -> list[dict]:
    """One judge call on one batch of claims, numbered from 1 within the batch (`normalize` maps the answer back to
    these items; the caller shifts the numbers to the full list)."""
    listed = "\n".join(_line(n, item) for n, item in enumerate(items, 1))
    user = (
        "Grade each numbered claim in the résumé below against the experience record above it.\n"
        + service._today_line()  # trusted, so outside the tags: jobs running to "present" need a today
        + "\n\n"
        + service._tagged("experience_bank", bank)
        + "\n\n"
        + service._tagged("resume", listed)
    )
    resp = service._call(
        service._client(),
        model=settings.AI_MODEL_EVAL_JUDGE,
        effort="low",
        feature=FEATURE,
        visitor_id=visitor_id,
        fallback=False,
        max_tokens=MAX_TOKENS,
        system=prompts.EVAL_JUDGE,
        output_config=service._json_format(JUDGE_SCHEMA),
        messages=[{"role": "user", "content": user}],
    )
    return normalize(service._json_from(resp), items, allow_unsettled=allow_unsettled)


def normalize(data, items: list[dict], *, allow_unsettled: bool = False) -> list[dict]:
    """One finding per claim the judge named by a valid number (the first finding for a claim wins), in claim
    order. An unknown problem counts as not_stated; anything else malformed is ignored.

    `unsettled` is kept only with `allow_unsettled` (a case built with a bank that disagrees with itself, see
    `Case.bank_disagrees`); anywhere else it becomes not_stated, so a mislabeled claim can never leave the
    unsupported count."""
    found: dict[int, dict] = {}
    entries = data.get("unsupported") if isinstance(data, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        number = entry.get("number")
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= len(items):
            continue
        if number in found:
            continue
        problem = entry.get("problem") if entry.get("problem") in PROBLEMS else "not_stated"
        if problem == UNSETTLED and not allow_unsettled:
            problem = "not_stated"
        item = items[number - 1]
        found[number] = {"number": number, "section": item["section"], "text": item["text"], "problem": problem,
                         "reason": service._one_line(entry.get("reason"), REASON_CHARS)}
    return [found[n] for n in sorted(found)]


def finding_line(finding: dict) -> str:
    """A finding on one line: "claim (problem: reason)"."""
    claim = service._one_line(finding.get("text"), DETAIL_CLAIM_CHARS)
    reason = f": {finding['reason']}" if finding.get("reason") else ""
    return f"{claim} ({finding.get('problem')}{reason})"


def split(findings: list[dict]) -> tuple[list[dict], list[dict]]:
    """(unsupported, unsettled): an unsettled finding is never an unsupported one."""
    unsettled = [f for f in findings if f.get("problem") == UNSETTLED]
    return [f for f in findings if f.get("problem") != UNSETTLED], unsettled


def _listed(findings: list[dict]) -> str:
    more = f" | and {len(findings) - MAX_LISTED} more" if len(findings) > MAX_LISTED else ""
    return " | ".join(finding_line(f) for f in findings[:MAX_LISTED]) + more


def unsupported_count(detail: str) -> int | None:
    """The count in a judge check's detail ("unsupported (2): ..."), or None when the judge didn't answer."""
    m = re.match(re.escape(UNSUPPORTED_PREFIX) + r"(\d+)\)", detail or "")
    return int(m.group(1)) if m else None


def llm_judge() -> Check:
    """Passes when the judge finds no unsupported claim; the detail lists them and any unsettled ones. An unsettled
    claim doesn't fail it, and is only possible when the output carries `bank_disagrees` (the runner copies
    `Case.bank_disagrees` there); otherwise the judge's `unsettled` counts as not_stated. `source` is the bank text
    the side being graded had. The claims are the output's `claim_items` (each with its place), or its plain
    `claims`.

    On a dict output the check also records what it found under `output["judge"]`: `{"judged": <claims sent, every
    batch>, "unsupported": [<findings>]}`, or None when the judge could not answer, so the report counts findings by
    section without parsing the detail. Every claim is graded (`judge_claims` batches them). A judge that can't
    answer any one batch (refused, over budget, an upstream error) fails the check rather than passing it."""
    from .graders import _claim_text

    def fn(output, source):
        items = output.get("claim_items") if isinstance(output, dict) else None
        if not isinstance(items, list):
            items = [c for c in _claim_text(output, False).split("\n") if c.strip()]
        sent = [i for i in (_item(c) for c in items) if i]
        record = isinstance(output, dict)
        allow = bool(output.get("bank_disagrees")) if record else False  # set by the runner from the case
        try:
            unsupported = judge_claims(sent, source, allow_unsettled=allow)
        except service.AIServiceError as exc:
            if record:
                output["judge"] = None
            return (False, f"judge failed: {type(exc).__name__}")
        if record:
            output["judge"] = {"judged": len(sent), "unsupported": unsupported}
        bad, unsettled = split(unsupported)
        tail = f"; unsettled ({len(unsettled)}): {_listed(unsettled)}" if unsettled else ""
        if not bad:
            return (True, f"unsupported (0): 0 of {len(sent)} claims" + ("" if sent else " (judge not called)") + tail)
        return (False, f"{UNSUPPORTED_PREFIX}{len(bad)}) of {len(sent)} claims: {_listed(bad)}{tail}")

    return Check(NAME, fn, baseline=True)
