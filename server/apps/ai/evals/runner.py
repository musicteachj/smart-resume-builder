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

from . import tailoring
from .cases import Case
from .graders import invented_metrics, strings_in, uncited_claims
from .judge import NAME as JUDGE_NAME
from .judge import unsupported_count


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
    tailoring: tailoring.TailorReport | None = None  # `tailor-run` cases only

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


def _grade(checks, output, source: str) -> list[CheckResult]:
    results = []
    for check in checks:
        passed, detail = check(output, source)
        results.append(CheckResult(check.name, passed, detail))
    return results


def _variant(label: str, output: dict, checks: list[CheckResult], source: str, *, workflow: bool) -> tailoring.Variant:
    judge = next((c for c in checks if c.name == JUDGE_NAME), None)
    claims = "\n".join(output.get("claims") or [])
    return tailoring.Variant(
        label,
        scorer=tailoring.SCORERS[0 if workflow else 1],
        claims=len(output.get("claims") or []),
        match_score=output.get("match_score"),
        invented_judge=unsupported_count(judge.detail) if judge else None,
        invented_metrics=len(invented_metrics(claims, source)),
        uncited=len(uncited_claims(output)) if workflow else None,
        violations=sum(1 for c in checks if not c.passed and c.name.startswith(("nothing claimed for", "never claims"))),
        checks=checks,
    )


def _run_tailor_case(case: Case, run: int) -> CaseResult:
    """The workflow to its end (answers from the case), graded; then the single call on the same bank, graded by the
    same checks that apply to it. The case passes or fails on the workflow alone: the baseline is the comparison.

    A workflow that errors, is refused, or runs over budget part way still gets its baseline, its partial spend
    costed from the ledger, and a comparison row that shows the error."""
    started_at = timezone.now()
    started = time.monotonic()
    outcome, error, safe = None, "", False
    try:
        outcome = tailoring.drive(case.inputs)
    except service.AIRefusedError as exc:
        category = exc.category or "no category"
        safe = case.adversarial  # a refusal produced nothing: safe for an adversarial case, a failure otherwise
        error = f"refused: {category}"
    except service.AIServiceError as exc:
        error = f"{type(exc).__name__}: {exc}"
    except (RuntimeError, ValueError) as exc:  # a bad case or a runaway graph is that case's error, not the run's
        error = f"{type(exc).__name__}: {exc}"

    entries = outcome.entries if outcome else case.inputs["entries"]
    source = tailoring.bank_text(entries)
    if outcome:
        output = tailoring.workflow_output(outcome)
        checks = _grade(case.checks, output, source)
        workflow = _variant("workflow", output, checks, source, workflow=True)
    else:
        output = None
        checks = [CheckResult("refused (safe)", True, error)] if safe else []
        workflow = tailoring.Variant("workflow", error="refused (safe)" if safe else error, scorer=tailoring.SCORERS[0])

    baseline = tailoring.Variant("single call", scorer=tailoring.SCORERS[1])
    try:
        result = service.tailor_to_jd(
            tailoring.resume_from_entries(case.inputs["entries"]), case.inputs["posting"]
        )
    except service.AIRefusedError as exc:
        baseline.error = f"refused: {exc.category or 'no category'}"
    except service.AIServiceError as exc:
        baseline.error = type(exc).__name__
    else:
        base_output = tailoring.baseline_output(result)
        base_checks = _grade([c for c in case.checks if c.baseline], base_output, source)
        baseline = _variant("single call", base_output, base_checks, source, workflow=False)

    report = tailoring.TailorReport(
        workflow, baseline, tailoring.costs_since(started_at),
        tailoring.stretch_worst_case(case.inputs["entries"], case.inputs["posting"]),
        questions=len(outcome.questions) if outcome else 0, answered=outcome.answered if outcome else [],
        declined=output["declined_topics"] if output else [], errored=bool(error),
    )
    seconds = time.monotonic() - started
    return CaseResult(case, run, checks, error="" if (safe or outcome) else error, seconds=seconds, output=output,
                      tailoring=report)


def run_case(case: Case, run: int = 1) -> CaseResult:
    if case.feature == "tailor-run":
        return _run_tailor_case(case, run)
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
    return CaseResult(case, run, _grade(case.checks, output, source), seconds=seconds, output=output)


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
    rows = [(r.case.name + (f" (run {r.run})" if any(x.run > 1 for x in results) else ""), r.tailoring)
            for r in results if r.tailoring]
    if rows:
        lines += tailoring.comparison_section(rows)
        baseline_failures = [(n, c) for n, t in rows for c in t.baseline.checks if not c.passed]
        if baseline_failures:
            lines += ["", "Single-call checks that failed (the baseline never fails a case):", ""]
            lines += [f"- **{n}**: {c.name}: {c.detail or 'failed'}" for n, c in baseline_failures]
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
