"""Run the AI eval cases against the live models and write a scorecard.

    manage.py run_ai_evals                 # list the cases; sends nothing
    manage.py run_ai_evals --live          # run them all (about a dozen paid calls)
    manage.py run_ai_evals --live --feature tailor-jd --repeat 3

Live runs spend real money through the normal dollar ledger, so they are manual, never part of CI
(CI tests the graders and this command against a fake client).
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.ai.evals.cases import CASES, FEATURES
from apps.ai.evals.runner import run, scorecard


class Command(BaseCommand):
    help = "Run the AI eval cases (prompt injection and groundedness included) and write a markdown scorecard."

    def add_arguments(self, parser):
        parser.add_argument("--live", action="store_true", help="Call the models. Without it, only list the cases.")
        parser.add_argument("--feature", choices=FEATURES, action="append", help="Only this feature (repeatable).")
        parser.add_argument("--case", action="append", help="Only the case with this name (repeatable).")
        parser.add_argument("--adversarial", action="store_true", help="Only the adversarial cases.")
        parser.add_argument("--repeat", type=int, default=1, help="Run each case this many times (default 1).")
        parser.add_argument(
            "--out",
            default=str(settings.REPO_ROOT / "docs" / "evals" / "scorecard.md"),
            help="Where to write the scorecard (default docs/evals/scorecard.md). Use - to skip writing.",
        )

    def handle(self, *args, live, feature, case, adversarial, repeat, out, **options):
        cases = [
            c for c in CASES
            if (not feature or c.feature in feature)
            and (not case or c.name in case)
            and (not adversarial or c.adversarial)
        ]
        if not cases:
            raise CommandError("No case matches those filters.")
        if repeat < 1:
            raise CommandError("--repeat must be at least 1.")

        if not live:
            for c in cases:
                flag = " [adversarial]" if c.adversarial else ""
                self.stdout.write(f"{c.name:<24} {c.feature:<18} {c.about}{flag}")
            self.stdout.write(f"\n{len(cases)} cases. Add --live to run them ({len(cases) * repeat} paid calls).")
            return

        path, created = None, False
        if out != "-":
            # Check before the paid calls, not after (in the Docker image the default path isn't writable). Opening
            # for append is a real write check; touch() passes on a read-only file its owner can utime.
            from pathlib import Path

            path = Path(out)
            created = not path.exists()
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a"):
                    pass
            except OSError as exc:
                raise CommandError(f"Can't write the scorecard to {path}: {exc}. Pass --out somewhere writable, or -.")

        try:
            results = run(cases, repeat)
        except BaseException:
            if created:
                path.unlink(missing_ok=True)  # don't leave the empty file the check made
            raise
        for r in results:
            status = "pass" if r.passed else ("error" if r.error else "FAIL")
            style = self.style.SUCCESS if r.passed else self.style.ERROR
            self.stdout.write(style(f"{status:<5}") + f" {r.case.name} ({r.seconds:.1f}s)")
            if r.error:
                self.stdout.write(f"      {r.error}")
            for check in r.checks:
                if not check.passed:
                    self.stdout.write(f"      {check.name}: {check.detail or 'failed'}")

        report = scorecard(results)
        if path is not None:
            path.write_text(report)
            self.stdout.write(f"\nScorecard written to {path}")
        passed = sum(r.passed for r in results)
        self.stdout.write(f"{passed} of {len(results)} passed.")
        if passed < len(results):
            raise CommandError("Some eval cases failed.")
