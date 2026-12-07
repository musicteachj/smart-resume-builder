"""The tailoring run driver: what the streaming endpoints (`views.py`) hand a claimed run to.

`drive` runs one stretch of a run (the `runs.py` contract, steps 6 to 10, 12, and 13) and yields its Server-Sent
Events; `stream_response` wraps it as the streaming response (heartbeats from `sse.with_heartbeats`, and a lease
released even if the body is never read); `bank_for` reads, and if empty fills, the bank a new run uses. The views
only validate, refuse, or hand a claimed run over to these.
"""

import logging
from contextlib import closing

from django.db import transaction
from django.db.models import F
from django.http import StreamingHttpResponse
from django.utils import timezone

from apps.bank.from_resume import fill
from apps.bank.models import BankEntry
from apps.demo.quotas import DemoLimitReached
from apps.demo.sample_tailoring import suggested_answer

from ..models import TailorRun
from ..refusals import REFUSALS
from ..service import AIBudgetRefusedError, AIServiceError
from ..views import _ai_error
from . import checkpoints, graph, runs, sse, stretch
from .serializers import TailorResultSerializer

logger = logging.getLogger(__name__)

FEATURE = "tailor-run"
Status = TailorRun.Status
RUN_BUSY = "This run is already going in another tab or request. Wait for it to finish, then try again."

# Nothing for the graph to run: it has finished, and only its result is left to save (contract step 10).
NOTHING_TO_RUN = object()


# --- helpers -------------------------------------------------------------------------------------------

def _config(run: TailorRun) -> dict:
    return {"configurable": {"thread_id": str(run.id)}}


def read_snapshot(run: TailorRun):
    """The graph's state for `run`'s thread (contract step 2: read while holding the lease)."""
    with checkpoints.open_saver() as saver:
        return graph.build(saver).get_state(_config(run))


def never_started(snapshot) -> bool:
    configurable = (getattr(snapshot, "config", None) or {}).get("configurable") or {}
    return snapshot.created_at is None or not configurable.get("checkpoint_id")


def finished(snapshot) -> bool:
    """The graph ran to its end (contract step 3: `next` empty, and not the never-started or died-after-writes
    look-alikes, which `stretch_from` still prices)."""
    return not snapshot.next and not stretch.stretch_from(snapshot)


def is_done(run: TailorRun) -> bool:
    return run.status == Status.DONE and bool(run.result_resume_id)


def shown_questions(questions: list[dict], user) -> list[dict]:
    """Questions as the client gets them: the graph's fields, plus the demo's sample answer for a guest."""
    return [
        {"id": q.get("id"), "kind": q.get("kind"), "topic": q.get("topic"), "entry_id": q.get("entry_id"),
         "text": q.get("text"), "suggested_answer": suggested_answer(q, user)}
        for q in questions or []
    ]


def result_payload(run: TailorRun) -> dict:
    return {
        "result": TailorResultSerializer(run.result).data if run.result else None,
        "result_resume_id": str(run.result_resume_id) if run.result_resume_id else None,
    }


def _error(exc: BaseException) -> str:
    """The `error` event for a failure inside the stream. The detail is always the table copy (exception text can
    expose internals and only goes to the log), as for the JSON endpoints."""
    if isinstance(exc, DemoLimitReached):
        data = {"code": "demo_limit", "detail": str(exc.detail["detail"])}
    elif isinstance(exc, AIServiceError):
        body = _ai_error(exc, FEATURE).data  # logs it
        data = {"code": body.get("code", "ai_refused"), "detail": str(body["detail"])}
    else:
        logger.exception("Tailor run failed: %s", type(exc).__name__)
        data = {"code": "ai_unavailable", "detail": REFUSALS["ai_unavailable"][1]}
    return sse.event("error", data)


class StreamBody:
    """The streaming body. `StreamingHttpResponse` registers its `close`, which the server calls when the response
    ends. Read: closing it closes the heartbeat stream (the reader went away, contract step 13). Never read (a
    failure between the view and the first byte): the driver never started, so its `finally` would never run; the
    lease it was handed is released here instead, with the status the run had (`idle_status`), so continue works at
    once rather than after LEASE_SECONDS."""

    def __init__(self, events, *, run: TailorRun | None = None, token: str | None = None,
                 idle_status: str | None = None, heartbeats: bool = True):
        self._events = events
        self._body = sse.with_heartbeats(events, interval_s=sse.HEARTBEAT_SECONDS) if heartbeats else iter(events)
        self._run, self._token, self._idle_status = run, token, idle_status
        self._started = False

    def __iter__(self):
        return self

    def __next__(self):
        self._started = True
        return next(self._body)

    def close(self) -> None:
        if self._started:
            close = getattr(self._body, "close", None)
            if close is not None:
                close()
            return
        close = getattr(self._events, "close", None)
        if close is not None:
            close()  # a generator that never started: nothing runs
        if self._run is not None:
            runs.release(self._run, self._token, self._idle_status)


def stream_response(events, *, run: TailorRun | None = None, token: str | None = None, idle_status: str | None = None,
            heartbeats: bool = True) -> StreamingHttpResponse:
    body = StreamBody(events, run=run, token=token, idle_status=idle_status, heartbeats=heartbeats)
    response = StreamingHttpResponse(body, content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"  # no proxy buffering: each event goes out as it is written
    return response


def _steps_in(update) -> list[dict]:
    """The `last_step` of each node in one `stream_mode="updates"` chunk (an interrupt chunk has none)."""
    steps = []
    for node, values in (update or {}).items():
        if node.startswith("__") or not isinstance(values, dict):
            continue
        step = values.get("last_step")
        if isinstance(step, dict) and step.get("step"):
            steps.append({"step": str(step["step"]), "summary": str(step.get("summary") or "")})
    return steps


def past_ask(app, config) -> bool:
    """Contract step 9: whether the graph, read back from the saver, has left `ask`."""
    return tuple(app.get_state(config).next or ()) != ("ask",)


def _record_step(run: TailorRun, token: str, step: dict) -> None:
    run.steps = [*(run.steps or []), {**step, "at": timezone.now().isoformat()}]
    TailorRun.objects.filter(pk=run.pk, lease_token=token).update(steps=run.steps, updated_at=timezone.now())


def _end_of_stretch(run: TailorRun, snapshot) -> tuple[str, str]:
    """Contract step 10: the status the stretch leaves the run in, and the stream's last event."""
    if tuple(snapshot.next or ()) == ("ask",):
        questions = runs.paused_questions(run, snapshot)
        run.pending_questions = questions
        TailorRun.objects.filter(pk=run.pk).update(pending_questions=questions, updated_at=timezone.now())
        return Status.PAUSED, sse.event("questions", {"questions": shown_questions(questions, run.user)})
    if finished(snapshot):
        runs.save_result(run, snapshot.values)  # DemoLimitReached: the run fails with its graph finished
        return Status.DONE, sse.event("result", result_payload(run))
    raise RuntimeError(f"The graph stopped at {tuple(snapshot.next)!r} without a pause")


def drive(run: TailorRun, token: str, graph_input, *, resuming: bool = False, lead: tuple[str, ...] = (),
           paid_retry: bool = False):
    """Drive one stretch of `run` (contract steps 6 to 10 and 12 to 13), yielding its events. Runs in the stream's
    worker thread; the caller holds the lease (`token`) and hands it over with this generator, which releases it.
    `paid_retry` (a continue of a failed run that will call a model) uses one of the run's retries, counted here,
    when the stretch really starts: a response that is never read uses none."""
    final_status = None
    owned = True
    unmarked = resuming  # step 9: `mark_resumed` once the graph is seen past `ask`
    try:
        yield from lead
        with checkpoints.open_saver() as saver:
            app = graph.build(saver)
            config = _config(run)
            if graph_input is not NOTHING_TO_RUN:
                if paid_retry:
                    run.failed_continues += 1
                    TailorRun.objects.filter(pk=run.pk).update(failed_continues=F("failed_continues") + 1)
                stream = app.stream(graph_input, config, stream_mode="updates", durability="sync")
                with closing(stream):
                    for update in stream:
                        for step in _steps_in(update):
                            _record_step(run, token, step)
                            yield sse.event("step", step)
                        if not runs.renew(run, token):  # step 8: another worker took the run over
                            owned = False
                            logger.warning("Tailor run %s was taken over by another worker; stopped", run.pk)
                            yield sse.event("error", {"code": "run_busy", "detail": RUN_BUSY})
                            return
                        if unmarked and past_ask(app, config):
                            runs.mark_resumed(run)
                            unmarked = False
            snapshot = app.get_state(config)
            if unmarked and tuple(snapshot.next or ()) != ("ask",):
                runs.mark_resumed(run)
            final_status, last = _end_of_stretch(run, snapshot)
        yield last
    except GeneratorExit:
        # Step 13: the reader went away. The step in progress has finished and been checkpointed; the run is
        # released as running (never failed), so continue can pick it up at once.
        if final_status is None:
            final_status = Status.RUNNING
            if unmarked and owned and tuple(read_snapshot(run).next or ()) != ("ask",):
                runs.mark_resumed(run)  # step 9, re-read: no stale questions on a run that has moved on
        raise
    except AIBudgetRefusedError as exc:
        final_status = Status.PAUSED  # step 12: resumable later, at no count
        if unmarked:
            # A refused step is a model call, and `ask` makes none: the graph has left `ask` even if this stream
            # never saw its checkpoint, so the questions are no longer pending.
            runs.mark_resumed(run)
        yield _error(exc)
    except Exception as exc:
        final_status = Status.FAILED
        logger.warning("Tailor run %s failed: %s", run.pk, type(exc).__name__)
        yield _error(exc)
    finally:
        if owned:
            runs.release(run, token, final_status or Status.FAILED)


def bank_for(user, resume) -> list[dict]:
    """The bank this run will use, read once (contract step 5). An empty bank is first filled from the résumé, under
    the user's row lock, as the bank API's fill does."""
    entries = runs.bank_entries(user)
    if entries:
        return entries
    with transaction.atomic():
        type(user).objects.select_for_update().get(pk=user.pk)
        if not BankEntry.objects.filter(user=user).exists():
            fill(user, resume)
    return runs.bank_entries(user)
