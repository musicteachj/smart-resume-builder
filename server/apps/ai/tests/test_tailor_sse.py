"""The SSE helpers for the tailoring stream: the event format, and heartbeats from a worker thread."""

import json
import threading

import pytest
from django.db import connections

from apps.ai.tailor import sse


def test_event_format():
    text = sse.event("step", {"step": "select", "summary": "Picked 2 of 5 entries\nnext"})
    assert text.startswith("event: step\ndata: ")
    assert text.endswith("\n\n")
    data_line = text.split("\n")[1]
    assert json.loads(data_line[len("data: "):]) == {"step": "select", "summary": "Picked 2 of 5 entries\nnext"}
    assert text.count("\n") == 3  # one data line: a newline in a value is escaped, so it can't end the event


def test_heartbeat_is_a_comment():
    assert sse.HEARTBEAT == ": heartbeat\n\n"


def test_heartbeat_between_slow_events():
    """A gated source stands in for a slow step: the source can't move on until the reader has seen a heartbeat,
    so a heartbeat must come between the two events whatever the timing. With fast events and a long interval,
    no heartbeat is sent."""
    gate = threading.Event()

    def slow():
        yield "a"
        assert gate.wait(timeout=5)
        yield "b"

    stream = sse.with_heartbeats(slow(), interval_s=0.01)
    assert next(stream) == "a"
    assert next(stream) == sse.HEARTBEAT  # the "step" is still running
    gate.set()
    rest = list(stream)
    assert rest[-1] == "b"
    assert set(rest[:-1]) <= {sse.HEARTBEAT}

    assert list(sse.with_heartbeats(iter(["x", "y"]), interval_s=10)) == ["x", "y"]


def test_an_error_in_the_source_reaches_the_reader():
    def broken():
        yield "a"
        raise RuntimeError("boom")

    stream = sse.with_heartbeats(broken(), interval_s=10)
    assert next(stream) == "a"
    with pytest.raises(RuntimeError, match="boom"):
        next(stream)


def test_closing_the_stream_stops_the_source_after_the_item_in_progress():
    """A reader that goes away (a dropped connection): the worker finishes the item it is producing, then closes the
    source at its next yield (so the source's `finally` runs in the worker), and asks for nothing more."""
    started, release, closed = threading.Event(), threading.Event(), threading.Event()
    produced = []

    def source():
        try:
            yield "first"
            started.set()
            assert release.wait(timeout=5)
            produced.append("second")
            yield "second"
            produced.append("third")  # never reached: the source is closed at the yield above
            yield "third"
        finally:
            closed.set()

    stream = sse.with_heartbeats(source(), interval_s=10)
    assert next(stream) == "first"
    assert started.wait(timeout=5)
    stream.close()  # the reader is gone while "second" is being produced
    release.set()
    assert closed.wait(timeout=5)
    assert produced == ["second"]


@pytest.mark.django_db(transaction=True)
def test_the_worker_closes_its_database_connection():
    seen = {}

    def source():
        conn = connections["default"]  # this thread's own wrapper (a proxy would resolve in the reader's thread)
        conn.ensure_connection()
        seen["conn"] = conn
        seen["thread"] = threading.current_thread()
        yield "x"

    assert list(sse.with_heartbeats(source(), interval_s=10)) == ["x"]
    seen["thread"].join(timeout=5)
    assert not seen["thread"].is_alive()
    assert seen["thread"] is not threading.current_thread()
    assert seen["conn"].connection is None  # the worker's own connection, closed in the worker


@pytest.mark.django_db(transaction=True)
def test_the_reader_closes_its_idle_connection_while_it_streams():
    """The reader thread does no database work while it streams, so an open stream holds two connections (the
    worker's and the checkpointer's), not three."""
    reader = connections["default"]
    reader.ensure_connection()
    stream = sse.with_heartbeats(iter(["x"]), interval_s=10)
    assert next(stream) == "x"
    assert reader.connection is None
    list(stream)


@pytest.mark.django_db
def test_the_reader_keeps_a_connection_inside_a_transaction():
    reader = connections["default"]
    assert reader.in_atomic_block  # the test's own transaction
    assert list(sse.with_heartbeats(iter(["x"]), interval_s=10)) == ["x"]
    assert reader.connection is not None


def test_the_reader_gets_the_end_even_if_closing_connections_fails(monkeypatch, caplog):
    """M2: the end of the stream is queued whatever the worker's cleanup does, so the reader never heartbeats
    forever; the cleanup failure is logged."""
    def broken():
        raise RuntimeError("socket gone")

    monkeypatch.setattr(sse.connections, "close_all", broken)
    stream = sse.with_heartbeats(iter(["x"]), interval_s=0.01)
    seen = []
    for item in stream:
        seen.append(item)
        assert len(seen) < 500, "the stream never ended"
    assert [i for i in seen if i != sse.HEARTBEAT] == ["x"]
    assert "socket gone" in caplog.text or "close its database connections" in caplog.text


def test_an_error_after_the_reader_left_is_logged(caplog):
    """M2: nobody reads the queue once the reader is gone, so the worker logs what it sees."""
    release, finished = threading.Event(), threading.Event()

    def source():
        try:
            yield "a"
            assert release.wait(timeout=5)
            raise RuntimeError("late failure")
        finally:
            finished.set()

    stream = sse.with_heartbeats(source(), interval_s=10)
    assert next(stream) == "a"
    stream.close()
    release.set()
    assert finished.wait(timeout=5)
    deadline = threading.Event()
    for _ in range(250):
        if "late failure" in caplog.text:
            break
        deadline.wait(0.02)
    assert "late failure" in caplog.text
