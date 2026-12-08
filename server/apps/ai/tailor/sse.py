"""Server-Sent Events for the tailoring stream: the event format, and heartbeats while a step runs.

An event is `event: <name>\\ndata: <json>\\n\\n`. The JSON is one line (`json.dumps` escapes a newline inside a value),
so a value can never end an event early. A heartbeat is an SSE comment (`: heartbeat`), which a client ignores; it
keeps proxies and the load balancer from closing an idle connection during a model call that takes up to 100 s, and
it is the write that lets the server notice a client that went away.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
from collections.abc import Iterator

from django.db import connections

logger = logging.getLogger(__name__)

HEARTBEAT = ": heartbeat\n\n"
HEARTBEAT_SECONDS = 10


def event(name: str, data) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


def with_heartbeats(events: Iterator[str], interval_s: float = HEARTBEAT_SECONDS) -> Iterator[str]:
    """Yield `events`, produced in a worker thread, with a heartbeat after every `interval_s` without one.

    The worker thread owns everything `events` does: it advances the iterator (so a graph's steps run there), and it
    closes its own database connection when it ends, so no connection outlives the work. The end of the stream is
    queued whatever that cleanup does, so the reader never heartbeats on after the worker has ended, and a failure
    the reader can no longer see (it has gone) is logged.

    When the reader goes away (this generator is closed: the client disconnected and the server closed the
    response), the worker is told to stop. It finishes the item it is producing (a step that is running completes
    and is checkpointed), then closes `events` at its next yield instead of asking for more, so the source's own
    `finally` runs in the worker and decides what the stop means. It is logged, never silent. The worker is a
    daemon thread, so a process shutting down does not wait for a model call; the run's lease covers that case.

    The reader (the server's request thread) does no database work while it streams, so its idle connections are
    closed when the stream starts (never one inside a transaction): an open stream holds the worker's connection and
    whatever `events` opens, not a third, idle one for the stream's length.

    An exception from `events` is raised to the reader."""
    for conn in connections.all(initialized_only=True):
        if not conn.in_atomic_block:
            conn.close()
    items: queue.Queue = queue.Queue()
    stop = threading.Event()
    done = object()

    def work() -> None:
        error = None
        try:
            source = iter(events)
            try:
                for item in source:
                    items.put((item, None))
                    if stop.is_set():
                        logger.info("A tailoring stream's reader went away; stopped after the step in progress")
                        break
            finally:
                close = getattr(source, "close", None)
                if close is not None:
                    close()
        except BaseException as exc:  # handed to the reader, which raises it
            error = exc
            if stop.is_set():  # nobody reads the queue any more: say it here
                logger.error("A tailoring stream failed after its reader went away", exc_info=exc)
        finally:
            try:
                connections.close_all()  # this thread's connections only (Django's are per thread)
            except Exception:
                logger.exception("A tailoring stream's worker could not close its database connections")
            items.put((done, error))  # always: the reader must never wait on a worker that has ended

    worker = threading.Thread(target=work, name="tailor-stream", daemon=True)
    worker.start()
    try:
        while True:
            try:
                item, error = items.get(timeout=interval_s)
            except queue.Empty:
                yield HEARTBEAT
                continue
            if item is done:
                if error is not None:
                    raise error
                return
            yield item
    finally:
        stop.set()
