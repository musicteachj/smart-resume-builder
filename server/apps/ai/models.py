import uuid

from django.conf import settings
from django.db import models


class AIUsageLog(models.Model):
    """One row per AI call (success or failure) — cost-protection audit trail."""

    FEATURE_CHOICES = [
        ("improve-bullet", "Improve bullet"),
        ("generate-summary", "Generate summary"),
        ("tailor-jd", "Tailor to job description"),
        ("parse-resume", "Parse résumé"),
        ("cover-letter", "Cover letter"),
        ("ats-check", "ATS health check"),
        ("tailor-run", "Tailoring run"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_usage_logs",
    )
    feature = models.CharField(max_length=32, choices=FEATURE_CHOICES)
    input_length = models.PositiveIntegerField(default=0)
    output_length = models.PositiveIntegerField(default=0)
    success = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "created_at"])]

    def __str__(self):
        return f"{self.feature} by {self.user_id} ({'ok' if self.success else 'fail'})"


class AIBudgetDay(models.Model):
    """One UTC day of the AI dollar ledger, in micro-dollars."""

    day = models.DateField(primary_key=True)
    settled_micros = models.BigIntegerField(default=0)
    reserved_micros = models.BigIntegerField(default=0)

    def __str__(self):
        return f"{self.day}: {self.settled_micros} settled, {self.reserved_micros} reserved"


class AIReservation(models.Model):
    """The most one model call could cost, held until it settles. Deliberately no foreign key to User."""

    SETTLED_HOW_CHOICES = [
        ("usage", "Billed from usage"),
        ("unbilled", "Never billed"),
        ("kept", "Kept at the reservation"),
        ("swept", "Swept as stale"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    day = models.DateField(db_index=True)
    amount_micros = models.BigIntegerField()
    actual_micros = models.BigIntegerField(null=True)
    visitor_id = models.BigIntegerField(null=True)
    feature = models.CharField(max_length=32)
    model = models.CharField(max_length=64)
    created_at = models.DateTimeField()
    settled_at = models.DateTimeField(null=True)
    settled_how = models.CharField(max_length=10, choices=SETTLED_HOW_CHOICES, blank=True)
    # Telemetry, filled in when the call settles (blank or null for a swept reservation, and tokens are null
    # for a call that failed upstream). Counts and timings only: never prompt or résumé text. Nullable or
    # with a database default, so tasks still running the previous release keep inserting rows while a
    # deploy rolls out after the migration.
    input_tokens = models.IntegerField(null=True)  # every attempt, cache reads and writes included
    output_tokens = models.IntegerField(null=True)  # thinking included
    latency_ms = models.IntegerField(null=True)
    stop_reason = models.CharField(max_length=40, blank=True, db_default="")

    class Meta:
        indexes = [
            models.Index(
                fields=["created_at"],
                name="ai_reservation_open_idx",
                condition=models.Q(settled_at__isnull=True),
            ),
        ]

    def __str__(self):
        return f"{self.feature} {self.amount_micros} on {self.day}"


class TailorRun(models.Model):
    """One run of the tailoring workflow. The id is also the LangGraph thread id, so deleting the run
    deletes its checkpoints (see `runs.delete_checkpoint_thread`)."""

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        PAUSED = "paused", "Waiting for answers"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="tailor_runs")
    source_resume = models.ForeignKey(
        "resumes.Resume", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    job_title = models.CharField(max_length=150)
    job_description = models.CharField(max_length=8000)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    # An exclusive lease: one worker drives a run at a time. `runs.claim` sets a fresh token with the expiry, and only
    # the holder of that token can `runs.renew` or `runs.release` it.
    lease_until = models.DateTimeField(null=True, blank=True)
    lease_token = models.UUIDField(null=True, blank=True)
    # How many times a run released as failed was continued: each re-runs a paid step at no count, so it is capped.
    failed_continues = models.PositiveSmallIntegerField(default=0, db_default=0)
    pending_questions = models.JSONField(default=list, blank=True)
    # Every answered pause's answers, by question id: {"kind", "topic", "has_experience", "text", "entry_id_saved"}
    # (`runs.apply_answers`), kept for the record and so a retry rebuilds the same resume payload.
    answers = models.JSONField(default=dict, blank=True)
    steps = models.JSONField(default=list, blank=True)  # [{"step", "summary", "at"}]
    result = models.JSONField(default=dict, blank=True)  # draft, removed, match_score, findings
    result_resume = models.ForeignKey(
        "resumes.Resume", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "created_at"])]

    def __str__(self):
        return f"{self.job_title} ({self.status})"
