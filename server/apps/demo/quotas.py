"""Per-guest storage caps, so one guest can't fill the disk.

Guests only: accounts are never capped. The three limits are settings
(`DEMO_GUEST_MAX_RESUMES`, `DEMO_GUEST_MAX_CONTENT_BYTES`, `DEMO_GUEST_MAX_STORAGE_BYTES`).
"""

import json

from django.conf import settings
from django.db import connection
from rest_framework import status
from rest_framework.exceptions import APIException

STORAGE_COPY = (
    "This demo has reached its storage limit (tailoring runs count toward it too). Delete a resume, some saved "
    "versions, or some experience bank entries to keep editing."
)
CONTENT_COPY = "This resume is larger than the demo allows. Remove some text to keep saving."


def resume_count_copy() -> str:
    return f"This demo can hold up to {settings.DEMO_GUEST_MAX_RESUMES} resumes. Delete one to make room."


class DemoLimitReached(APIException):
    """A guest hit one of the demo's caps. Body: `{"detail": <copy>, "code": "demo_limit"}`."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "demo_limit"

    def __init__(self, detail: str):
        self.detail = {"detail": detail, "code": "demo_limit"}


def guest_storage_bytes(user_id: int, *, except_run=None) -> int:
    """Bytes of résumé and version `content`, cover letter text, experience bank entries, and tailoring runs one user
    stores.

    A bank entry counts every column that holds its text: title, organization, location, the two dates, bullets,
    technologies (`tags`), detail, and the source note (which an answer fills with the job title and the question).
    A tailoring run counts every column the visitor or the model writes (the job title and posting, the pending
    questions, the answers, the steps, and the result), plus every column of its LangGraph checkpoint rows: the
    checkpoint tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`) key a run's rows by `thread_id`, the
    run's id as text, and they hold the posting, the bank, and every draft the run wrote. They are summed column by
    column (LangGraph's `langgraph.checkpoint.postgres` schema; a nullable column counts 0 when null):
    `pg_column_size` of a column reads its stored size, while a whole row (`t.*`) would be built and every TOASTed
    blob read back, on every guest autosave. A finished run's checkpoints are deleted once its result is saved.
    `except_run` (a run id) leaves that one run's row and checkpoints out: the save-time check of a run must not
    refuse it for its own storage.
    """
    sql = """
        SELECT
          COALESCE((SELECT SUM(pg_column_size(content)) FROM resumes_resume WHERE user_id = %(u)s), 0)
        + COALESCE((SELECT SUM(pg_column_size(content)) FROM resumes_resumeversion WHERE user_id = %(u)s), 0)
        + COALESCE((SELECT SUM(pg_column_size(body) + pg_column_size(job_description))
                    FROM resumes_coverletter WHERE user_id = %(u)s), 0)
        + COALESCE((SELECT SUM(pg_column_size(title) + pg_column_size(organization) + pg_column_size(location)
                               + pg_column_size(start_date) + pg_column_size(end_date) + pg_column_size(bullets)
                               + pg_column_size(tags) + pg_column_size(detail) + pg_column_size(source_note))
                    FROM bank_bankentry WHERE user_id = %(u)s), 0)
        + COALESCE((SELECT SUM(pg_column_size(job_title) + pg_column_size(job_description)
                               + pg_column_size(pending_questions) + pg_column_size(answers) + pg_column_size(steps)
                               + pg_column_size(result))
                    FROM ai_tailorrun WHERE user_id = %(u)s AND id::text IS DISTINCT FROM %(r)s), 0)
        + COALESCE((SELECT SUM(pg_column_size(c.thread_id) + pg_column_size(c.checkpoint_ns)
                               + pg_column_size(c.checkpoint_id) + COALESCE(pg_column_size(c.parent_checkpoint_id), 0)
                               + COALESCE(pg_column_size(c.type), 0) + pg_column_size(c.checkpoint)
                               + pg_column_size(c.metadata))
                    FROM checkpoints c
                    WHERE c.thread_id IN (SELECT id::text FROM ai_tailorrun WHERE user_id = %(u)s)
                      AND c.thread_id IS DISTINCT FROM %(r)s), 0)
        + COALESCE((SELECT SUM(pg_column_size(b.thread_id) + pg_column_size(b.checkpoint_ns)
                               + pg_column_size(b.channel) + pg_column_size(b.version) + pg_column_size(b.type)
                               + COALESCE(pg_column_size(b.blob), 0))
                    FROM checkpoint_blobs b
                    WHERE b.thread_id IN (SELECT id::text FROM ai_tailorrun WHERE user_id = %(u)s)
                      AND b.thread_id IS DISTINCT FROM %(r)s), 0)
        + COALESCE((SELECT SUM(pg_column_size(w.thread_id) + pg_column_size(w.checkpoint_ns)
                               + pg_column_size(w.checkpoint_id) + pg_column_size(w.task_id) + pg_column_size(w.idx)
                               + pg_column_size(w.channel) + COALESCE(pg_column_size(w.type), 0)
                               + pg_column_size(w.blob) + pg_column_size(w.task_path))
                    FROM checkpoint_writes w
                    WHERE w.thread_id IN (SELECT id::text FROM ai_tailorrun WHERE user_id = %(u)s)
                      AND w.thread_id IS DISTINCT FROM %(r)s), 0)
    """
    with connection.cursor() as cursor:
        cursor.execute(sql, {"u": user_id, "r": str(except_run) if except_run else None})
        return int(cursor.fetchone()[0])


def check_guest_write(user, *, adding_resume: bool = False, except_run=None) -> None:
    """Refuse a write that a guest's caps don't allow. A no-op for accounts. `except_run`: see
    `guest_storage_bytes`."""
    if not getattr(user, "is_guest", False):
        return
    if adding_resume:
        from apps.resumes.models import Resume

        if Resume.objects.filter(user=user).count() >= settings.DEMO_GUEST_MAX_RESUMES:
            raise DemoLimitReached(resume_count_copy())
    if guest_storage_bytes(user.pk, except_run=except_run) >= settings.DEMO_GUEST_MAX_STORAGE_BYTES:
        raise DemoLimitReached(STORAGE_COPY)


def content_too_large(value) -> bool:
    size = len(json.dumps(value, ensure_ascii=False, default=str).encode())
    return size > settings.DEMO_GUEST_MAX_CONTENT_BYTES
