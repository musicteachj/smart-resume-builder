import uuid

from django.conf import settings
from django.db import models


class BankEntry(models.Model):
    """One item in a user's experience bank: a role, project, skill, education entry, or a
    fact. The tailoring workflow builds resumes from these and cites them by id."""

    class Kind(models.TextChoices):
        ROLE = "role", "Role"
        PROJECT = "project", "Project"
        SKILL = "skill", "Skill"
        EDUCATION = "education", "Education"
        FACT = "fact", "Fact"

    class Source(models.TextChoices):
        RESUME = "resume", "Copied from a resume"
        IMPORT = "import", "Imported"
        ANSWER = "answer", "Answered a question"
        EDITED = "edited", "Edited by hand"
        SEED = "seed", "Demo seed"

    # Listing order of kinds (then `position` within a kind).
    KIND_ORDER = ("role", "project", "education", "skill", "fact")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bank_entries"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    title = models.CharField(max_length=200)
    organization = models.CharField(max_length=200, blank=True)
    location = models.CharField(max_length=120, blank=True)
    start_date = models.CharField(max_length=7, blank=True)  # YYYY-MM or blank
    end_date = models.CharField(max_length=7, blank=True)  # YYYY-MM or blank
    bullets = models.JSONField(default=list, blank=True)
    # Project technologies.
    tags = models.JSONField(default=list, blank=True)
    detail = models.TextField(max_length=1000, blank=True)
    # A fact attached to a role/project/education/skill entry.
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.CASCADE, related_name="children"
    )
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.EDITED)
    source_note = models.CharField(max_length=200, blank=True)
    source_resume = models.ForeignKey(
        "resumes.Resume", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Set only on demo seed entries so questions can be matched to hand-written answers.
    seed_key = models.CharField(max_length=40, blank=True)
    # Keeps fill order stable within a kind.
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "created_at"]
        indexes = [models.Index(fields=["user", "kind"])]

    def __str__(self):
        return f"{self.kind}: {self.title}"
