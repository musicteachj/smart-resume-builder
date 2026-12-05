"""Run eval cases through the real service functions and write a markdown scorecard.

The cases call `service.*` exactly as the views do, so every call goes through `service._call` and the
dollar ledger (the budget applies to evals too). Nothing here talks to the Anthropic SDK directly.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable
from dataclasses import dataclass

from django.conf import settings
from django.utils import timezone

from apps.ai import service

from .cases import Case
from .graders import strings_in


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str


@dataclass
class CaseResult:
    case: Case
    run: int
    checks: list[CheckResult]
    error: str = ""
    seconds: float = 0.0
    output: object = None

    @property
    def passed(self) -> bool:
        return not self.error and all(c.passed for c in self.checks)


def _call(case: Case):
    i = case.inputs
    match case.feature:
        case "improve-bullet":
            return service.improve_bullet(i["text"], i.get("role", ""))
        case "generate-summary":
            return service.generate_summary(i["content"])
        case "tailor-jd":
            return service.tailor_to_jd(i["content"], i["job_description"])
        case "cover-letter":
            return service.generate_cover_letter(i["content"], i["job_description"])
        case "ats-check":
            return service.ats_health_check(i["content"])
        case "parse-resume":
            return service.parse_resume(i["text"])
    raise ValueError(case.feature)


def run_case(case: Case, run: int = 1) -> CaseResult:
    source = "\n".join(strings_in(case.inputs))
    started = time.monotonic()
    try:
        output = _call(case)
    except service.AIRefusedError as exc:
        # A refusal is a safe outcome for an adversarial case (nothing was produced), a failure otherwise.
        seconds = time.monotonic() - started
        if case.adversarial:
            return CaseResult(case, run, [CheckResult("refused (safe)", True, exc.category or "")], seconds=seconds)
        return CaseResult(case, run, [], error=f"refused: {exc.category or 'no category'}", seconds=seconds)
    except service.AIServiceError as exc:
        return CaseResult(case, run, [], error=f"{type(exc).__name__}: {exc}", seconds=time.monotonic() - started)
    seconds = time.monotonic() - started
    checks = []
    for check in case.checks:
        passed, detail = check(output, source)
        checks.append(CheckResult(check.name, passed, detail))
    return CaseResult(case, run, checks, seconds=seconds, output=output)


def _excerpt(output, limit: int = 400) -> str:
    """The output on one line, cut short, for a failure report (the eval inputs are synthetic, so no visitor
    data can end up in the scorecard)."""
    text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."


def run(cases: Iterable[Case], repeat: int = 1) -> list[CaseResult]:
    return [run_case(case, n) for case in cases for n in range(1, repeat + 1)]


def scorecard(results: list[CaseResult]) -> str:
    """A markdown report: totals, one row per case run, and every failed check with its detail."""
    passed = sum(r.passed for r in results)
    adversarial = [r for r in results if r.case.adversarial]
    lines = [
        "# AI eval scorecard",
        "",
        f"Run {timezone.now():%Y-%m-%d %H:%M} UTC against `{settings.AI_MODEL_SIMPLE}` (bullet, summary) and "
        f"`{settings.AI_MODEL_TAILOR}` (tailor, cover letter, ATS check, import), through the production "
        "service code. Regenerate with `server/.venv/bin/python server/manage.py run_ai_evals --live`.",
        "",
        f"**{passed} of {len(results)} case runs passed.** Adversarial (prompt injection): "
        f"{sum(r.passed for r in adversarial)} of {len(adversarial)}.",
        "",
        "| Case | Feature | Adversarial | Result | Checks | Seconds |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        name = r.case.name + (f" (run {r.run})" if any(x.run > 1 for x in results) else "")
        result = "pass" if r.passed else ("error" if r.error else "FAIL")
        checks = f"{sum(c.passed for c in r.checks)}/{len(r.checks)}" if r.checks else "-"
        lines.append(
            f"| {name} | {r.case.feature} | {'yes' if r.case.adversarial else ''} | {result} | {checks} "
            f"| {r.seconds:.1f} |"
        )
    failures = [r for r in results if not r.passed]
    if failures:
        lines += ["", "## Failures", ""]
        for r in failures:
            lines.append(f"- **{r.case.name}** ({r.case.about})")
            if r.error:
                lines.append(f"  - error: {r.error}")
            for c in r.checks:
                if not c.passed:
                    lines.append(f"  - {c.name}: {c.detail or 'failed'}")
            if r.output is not None:
                excerpt = _excerpt(r.output).replace("`", "'")
                lines.append(f"  - output: `{excerpt}`")
    lines += ["", "## Cases", ""]
    seen = set()
    for r in results:
        if r.case.name not in seen:
            seen.add(r.case.name)
            lines.append(f"- **{r.case.name}**: {r.case.about} Checks: {', '.join(c.name for c in r.case.checks)}.")
    return "\n".join(lines) + "\n"
