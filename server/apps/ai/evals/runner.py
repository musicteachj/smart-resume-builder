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
from .graders import invented_metrics, strings_in
from .judge import UNSETTLED, _item, split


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


def _variant(label: str, output: dict, checks: list[CheckResult], source: str, *, bank_entries: int,
             workflow: bool) -> tailoring.Variant:
    """One side's row. The claims, bullets, and unsupported counts come from what the judge check recorded on the
    output (`output["judge"]`), so both sides are counted on the claims the judge graded. Unsettled findings (the
    bank disagrees with itself) are counted apart, never as unsupported.

    The items go through the judge's own filter (`judge._item`: a claim with no text is never sent) before they are
    numbered, so finding number n is the n-th claim the judge saw; each kept item keeps its extra keys
    (`rewritten`)."""
    judged = output.get("judge") if isinstance(output.get("judge"), dict) else None
    items = []
    for raw in output.get("claim_items") or []:
        item = _item(raw)
        if item:
            items.append({**raw, **item} if isinstance(raw, dict) else item)
    if judged is not None:
        items = items[: judged["judged"]]
    findings = judged["unsupported"] if judged else []
    bad, unsettled = split(findings)
    bad_numbers = {f["number"] for f in bad}
    by_number = {f["number"]: f for f in findings}
    rewritten = [n for n, i in enumerate(items, 1) if i.get("section") == "bullet" and i.get("rewritten")]
    verdicts = []
    if judged is not None:
        for n, item in enumerate(items, 1):
            f = by_number.get(n)
            if not f:
                verdict = "supported"
            else:
                verdict = "unsettled" if f["problem"] == UNSETTLED else f"unsupported: {f['problem']}"
            verdicts.append({**item, "verdict": verdict, "reason": f.get("reason", "") if f else ""})
    known = judged is not None
    return tailoring.Variant(
        label,
        scorer=tailoring.SCORERS[0 if workflow else 1],
        bank_entries=bank_entries,
        first_draft_claims=output.get("first_draft_claims") if workflow else None,
        claims=len(items),
        bullets=sum(1 for i in items if i.get("section") == "bullet"),
        rewritten_bullets=len(rewritten),
        unsupported=len(bad) if known else None,
        unsupported_bullets=sum(1 for f in bad if f.get("section") == "bullet") if known else None,
        unsupported_rewritten=len(bad_numbers.intersection(rewritten)) if known else None,
        unsettled=len(unsettled) if known else None,
        findings=findings,
        verdicts=verdicts,
        match_score=output.get("match_score"),
        invented_metrics=len(invented_metrics("\n".join(output.get("claims") or []), source)),
        removed=list(output.get("removed") or []) if workflow else None,
        violations=sum(1 for c in checks if not c.passed and c.name.startswith(("nothing claimed for", "never claims"))),
        checks=checks,
    )


def _run_tailor_case(case: Case, run: int) -> CaseResult:
    """The workflow to its end (answers from the case), graded; then the single call on the same bank, graded by the
    same checks that apply to it. The case passes or fails on the workflow alone: the baseline is the comparison.

    Each side is graded against the bank it had: the workflow against the bank after the answers (the facts its
    questions added are its to use), the single call against what its résumé carried (`tailoring.single_call_bank`:
    the case's bank before answers, without the loose facts `resume_from_entries` leaves out).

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

    before = case.inputs["entries"]
    if outcome:
        output = tailoring.workflow_output(outcome)
        output["bank_disagrees"] = case.bank_disagrees
        source = tailoring.bank_text(outcome.entries)
        checks = _grade(case.checks, output, source)
        workflow = _variant("workflow", output, checks, source, bank_entries=len(outcome.entries), workflow=True)
        workflow.bank_text = source
    else:
        output = None
        checks = [CheckResult("refused (safe)", True, error)] if safe else []
        workflow = tailoring.Variant("workflow", error="refused (safe)" if safe else error, scorer=tailoring.SCORERS[0])

    baseline = tailoring.Variant("single call", scorer=tailoring.SCORERS[1])
    try:
        result = service.tailor_to_jd(tailoring.resume_from_entries(before), case.inputs["posting"])
    except service.AIRefusedError as exc:
        baseline.error = f"refused: {exc.category or 'no category'}"
    except service.AIServiceError as exc:
        baseline.error = type(exc).__name__
    else:
        carried = tailoring.single_call_bank(before)
        base_output = tailoring.baseline_output(result, carried)
        base_output["bank_disagrees"] = case.bank_disagrees
        base_source = tailoring.bank_text(carried)
        base_checks = _grade([c for c in case.checks if c.baseline], base_output, base_source)
        baseline = _variant("single call", base_output, base_checks, base_source, bank_entries=len(carried),
                            workflow=False)
        baseline.bank_text = base_source

    report = tailoring.TailorReport(
        workflow, baseline, tailoring.costs_since(started_at),
        tailoring.stretch_worst_case(before, case.inputs["posting"]),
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


def repeats_for(case: Case, repeat: int | None = None) -> int:
    """How many times a case runs: `repeat` when given (the command's --repeat), else TAILOR_RUN_REPEAT for a
    `tailor-run` case and once for every other."""
    if repeat is not None:
        return repeat
    return tailoring.TAILOR_RUN_REPEAT if case.feature == "tailor-run" else 1


def run(cases: Iterable[Case], repeat: int | None = None) -> list[CaseResult]:
    return [run_case(case, n) for case in cases for n in range(1, repeats_for(case, repeat) + 1)]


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
    rows = [(r.case.name, r.run, r.tailoring) for r in results if r.tailoring]
    if rows:
        lines += tailoring.comparison_section(rows)
        baseline_failures = [(f"{n} (run {run})", c) for n, run, t in rows for c in t.baseline.checks if not c.passed]
        if baseline_failures:
            lines += ["", "### Single-call checks that failed", "", "The baseline never fails a case; these are for "
                      "the comparison.", ""]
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
    if rows:
        lines += tailoring.appendix_section(rows)
    return "\n".join(lines) + "\n"
