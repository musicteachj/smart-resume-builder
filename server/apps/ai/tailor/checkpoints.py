"""LangGraph checkpoint storage in the app's own Postgres.

The saver gets its own psycopg connection per use (LangGraph needs autocommit,
no prepared statements, and dict rows), built from Django's settings so tests
reach pytest-django's test database. No Django transaction wraps it.
"""

from contextlib import contextmanager

import psycopg
from django.db import connection
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row


# libpq options Django's OPTIONS may carry that the saver's own connection must honor too.
_LIBPQ_OPTIONS = (
    "connect_timeout", "sslmode", "sslrootcert", "sslcert", "sslkey",
    "target_session_attrs", "options", "application_name",
)


def conninfo() -> str:
    settings = connection.settings_dict
    return make_conninfo(
        dbname=settings["NAME"],
        user=settings.get("USER") or None,
        password=settings.get("PASSWORD") or None,
        host=settings.get("HOST") or None,
        port=settings.get("PORT") or None,
        **{k: v for k, v in (settings.get("OPTIONS") or {}).items() if k in _LIBPQ_OPTIONS},
    )


@contextmanager
def open_saver():
    with psycopg.connect(conninfo(), autocommit=True, prepare_threshold=0, row_factory=dict_row) as conn:
        yield PostgresSaver(conn)


def delete_thread(thread_id: str) -> None:
    with open_saver() as saver:
        saver.delete_thread(thread_id)


_CHECKPOINT_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")


def delete_orphan_threads() -> int:
    """Delete every checkpoint thread no tailoring run owns, and return how many threads that was.

    A run's thread is deleted with the run, but a stream's worker can still finish the step it was running after
    that (a guest removed mid-stream) and write one more checkpoint into the deleted thread. Run hourly by
    `cleanup_demo`. Safe against live runs: a run's row is committed before its first checkpoint is written, so a
    thread whose run exists is never matched."""
    orphan = "NOT EXISTS (SELECT 1 FROM ai_tailorrun r WHERE r.id::text = {t}.thread_id)"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(DISTINCT thread_id) FROM ("
            + " UNION ALL ".join(f"SELECT thread_id FROM {t} WHERE {orphan.format(t=t)}" for t in _CHECKPOINT_TABLES)
            + ") AS orphans"
        )
        threads = int(cursor.fetchone()[0])
        for table in _CHECKPOINT_TABLES:
            cursor.execute(f"DELETE FROM {table} WHERE {orphan.format(t=table)}")
    return threads
