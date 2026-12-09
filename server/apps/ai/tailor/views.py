"""The streaming tailoring endpoints, under /api/ai/ (so the WAF's expensive-paths rule covers them).

    POST tailor-runs                    start a run: Server-Sent Events until the first pause or the end
    POST tailor-runs/<id>/answers       answer the questions the run is waiting on, then stream to the next pause
    POST tailor-runs/<id>/continue      pick a run up again (a dropped stream, a budget refusal, a failed step)
    GET  tailor-runs/<id>               the run's status, steps, pending questions, and result (JSON)

Every route that drives a run follows the numbered contract in `runs.py`; the step numbers below are its steps.
Everything that can refuse a request (validation, the guest caps, the count, the lease, the budget preflight) is
decided before the stream opens, so a refusal is a normal JSON response with its status code (an error body is JSON
whatever the request's `Accept` asked for). Once the stream is open, a failure is an `error` event.

Counting. A run counts as one AI use (`_gate`) when it starts. The start's bank fill, count, run row, claim, and
preflight share one transaction, so any refusal (another run live, the count, the budget) or error rolls them all
back: no count, no run, and an empty bank stays empty. After that the count is kept. Answers and continue never
count and use their own throttle scope (`tailor-continue`), never `ai-burst`. So a run that failed or was refused
mid-stretch is retried with continue at no count.

Status. The routes decide from the graph's snapshot (contract step 2), never from `status`:
- answers need a graph waiting at `ask` (else 409 `run_not_paused`), and exactly the questions it asked (else 409
  `questions_changed`);
- continue takes any run: a finished one streams its result again (saving it first if a guest cap refused the save,
  contract step 10); one waiting at `ask` streams its questions again, or resumes with the recorded answers when
  every question has one (step 7); anything else continues from its last checkpoint.
`status` is the display: `paused` means nothing drives the run and it waits for the person, with
`pending_questions` set when it waits for answers, and empty when the budget refused a step mid-stretch (contract
step 12: the error event carries the budget code, the run continues later at no count, and the answers already given
are never asked again). `running` with no lease is a dropped stream (step 13).

One live stream per user. A start, answers, or continue is 409 `run_busy` while another of the user's runs holds an
unexpired lease (`runs.claim_live`, under the user's row lock, so two requests at once can't both pass). Each open
stream holds one of the server's request threads, so without this one visitor could take them all, `/health`
included. A start checks before it counts; if it loses the race after counting, its transaction is rolled back
(no count, no run).

Failed runs. Continuing a run released as failed re-runs a paid step at no count, so a run gets
FAILED_CONTINUES_MAX (3) such continues (`TailorRun.failed_continues`); the next is 409 `run_failed`, which says to
start a new run. A continue that makes no model call (`stretch.stretch_from` is empty: only the save is left) is
neither refused nor counted.

The stream runs the graph in a worker thread (`sse.with_heartbeats`), with a heartbeat every 10 s. Each open stream
holds one server thread, its graph thread, and two database connections (the worker's Django connection and the
checkpointer's) for the stretch's length. A response closed before its body was read releases the lease
(`stream.StreamBody`). The driver itself lives in `stream.py`: these views validate, refuse, or hand a claimed run
over to it.

The client (Stage 5) reads these streams with `fetch` and parses the events itself (`TailorStreamEvent` in the
OpenAPI schema types one event as {event, data}). The generated axios calls for the three POST routes buffer the
whole body and must not be used for streaming, and the axios JWT mutator does not apply to `fetch`: the client
attaches the access token and handles a 401 refresh itself.
"""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from langgraph.types import Command
from rest_framework import permissions, status
from rest_framework.exceptions import Throttled
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.resumes.throttles import WriteRateThrottle

from .. import ledger
from ..models import TailorRun
from ..refusals import refusal
from ..usage import record_usage
from ..views import _BUDGET_CODES, _AIView, _gate, _visitor_id
from . import graph, runs, sse, stream, stretch
from .serializers import (
    TailorAnswersSerializer,
    TailorErrorSerializer,
    TailorLimitError,
    TailorRunSerializer,
    TailorRunStartSerializer,
    TailorStreamEvent,
)

Status = TailorRun.Status

NOTHING_TO_TAILOR = (
    "Your experience bank is empty, and this resume has nothing to copy into it. Add a role, project, or skill, "
    "then try again."
)
_CONFLICTS = {
    "run_busy": stream.RUN_BUSY,
    "run_not_paused": "This run isn't waiting for answers.",
    "questions_changed": "These answers don't match the questions this run is asking. Reload the run to see them.",
    "run_failed": "This run has failed too many times to continue. Please start a new run.",
}
WRITES_THROTTLED = "Too many changes in a short time. Try again in a minute."
OTHER_RUN_BUSY = "Another tailoring run is in progress. Wait for it to finish, then try again."
STREAMS_BUSY = "Tailoring is busy right now. Try again in a minute."
# A run released as failed may be continued this many times: each re-runs a paid step at no count.
FAILED_CONTINUES_MAX = 3


# --- refusals ------------------------------------------------------------------------------------------

class _Refused(Exception):
    """Ends the start's transaction with a refusal: everything it did is rolled back, then `response` is sent."""

    def __init__(self, response: Response):
        super().__init__(response.status_code)
        self.response = response


def _streams_busy() -> Response:
    """Every stream slot of this process is taken (`stream.acquire_slot`): nothing was counted, claimed, or saved.
    Its own code, `tailor_busy`, so a client never confuses it with `ai_busy` (a guest's own AI call still running)."""
    return Response({"code": "tailor_busy", "detail": STREAMS_BUSY}, status=status.HTTP_503_SERVICE_UNAVAILABLE,
                    headers={"Retry-After": "60"})


def _with_slot(handler) -> Response:
    """Run `handler(slot)` holding a stream slot, or answer 503 `tailor_busy` when none is free. A response that hands
    the slot to its stream body keeps it until the stream ends; any other exit gives it back here."""
    slot = stream.acquire_slot()
    if slot is None:
        return _streams_busy()
    try:
        return handler(slot)
    finally:
        if not slot.handed:
            slot.release()


def _nothing_to_tailor() -> Response:
    return Response({"code": "nothing_to_tailor", "detail": NOTHING_TO_TAILOR}, status=status.HTTP_400_BAD_REQUEST)


def _conflict(code: str, detail: str | None = None) -> Response:
    return Response({"code": code, "detail": detail or _CONFLICTS[code]}, status=status.HTTP_409_CONFLICT)


def _claim(run: TailorRun) -> tuple[str | None, Response | None]:
    """Contract step 1 with one live stream per user: (token, None), or (None, the 409) saying whether this run or
    another of the user's runs is busy. Same code either way, so a client handles both alike."""
    try:
        token = runs.claim_live(run)
    except runs.AnotherRunLive:
        return None, _conflict("run_busy", OTHER_RUN_BUSY)
    return (token, None) if token else (None, _conflict("run_busy"))


def _preflight(run: TailorRun, snapshot, entries: list[dict], visitor: int | None) -> Response | None:
    """Contract step 5: the budget refusal for driving `run` from `snapshot` with `entries`, or None when it fits (or
    the stretch makes no call). A refusal on the visitor cap says the allowance is used only when this stretch could
    not fit at any size (`stretch.smallest_micros`: an empty bank and posting); otherwise `ai_run_too_large`, since a
    shorter posting or a smaller bank may fit (a non-Latin bank or posting, priced by UTF-8 bytes, is the usual
    case). Both use the spend without the guest's own calls still in flight: a run that would fit once they settle
    is told to wait (`ai_busy`). A refusal inside the stream comes from `service._call`'s own reservation, which
    refuses on the visitor cap only once the guest's settled spend has reached it, so `ai_visitor_used` stays true
    there."""
    amount = runs.preflight_micros(run, snapshot, entries)
    if not amount:
        return None
    scope = ledger.preflight(amount_micros=amount, visitor_id=visitor)
    if scope is None:
        return None
    if scope == "visitor":
        # The guest's own calls still in flight count as spent until they settle: if this run would fit without
        # them, say "wait" (`ai_busy`, as `ledger.reserve` does), not "used" or "too large".
        if ledger.visitor_fits(amount_micros=amount, visitor_id=visitor, settled_only=True):
            return refusal("ai_busy")
        if ledger.visitor_fits(amount_micros=stretch.smallest_micros(snapshot), visitor_id=visitor, settled_only=True):
            return refusal("ai_run_too_large")
    return refusal(_BUDGET_CODES.get(scope, "ai_unavailable"))


def _own_run(request, run_id) -> TailorRun:
    return get_object_or_404(TailorRun, pk=run_id, user=request.user)


# --- OpenAPI -------------------------------------------------------------------------------------------

_STREAM = OpenApiResponse(
    response=TailorStreamEvent,
    description=(
        "A text/event-stream of Server-Sent Events, each `event: <name>` and one `data:` line of JSON: `run` "
        "{run_id} (first, on a start), `step` {step, summary}, `questions` {questions} (the run pauses), `result` "
        "{result, result_resume_id}, `error` {code, detail}, and a `: heartbeat` comment every 10 s while a step runs. "
        "The schema is one event as {event, data}, for the client's parser. Read the stream with fetch: the generated "
        "call buffers the whole body."
    ),
)
_NOT_YOURS = OpenApiResponse(description="No such run of yours.")
_INVALID = OpenApiResponse(OpenApiTypes.OBJECT, description="A validation error, a guest cap (`demo_limit`), or "
                                                            "`nothing_to_tailor`.")
_REFUSED = OpenApiResponse(TailorErrorSerializer, description="`ai_off` or `ai_daily_used` (the budget), or "
                                                              "`tailor_busy`: every tailoring stream slot of the "
                                                              "server is taken (with Retry-After).")
_BUSY = OpenApiResponse(TailorErrorSerializer, description="`run_busy`, `run_not_paused`, `questions_changed`, or "
                                                           "`run_failed`.")
_LIMITED = OpenApiResponse(TailorErrorSerializer, description="`ai_rate_limited`, `ai_visitor_used`, "
                                                              "`ai_run_too_large` (this run's worst case is larger "
                                                              "than what's left of the guest's allowance), or "
                                                              "`ai_busy`.")


class _TailorView(_AIView):
    """Auth, the AI refusal on a throttle, and JSON for every non-stream response."""

    def perform_content_negotiation(self, request, force=False):
        # A client reading the stream asks for text/event-stream; a refusal before the stream opens is still JSON.
        return super().perform_content_negotiation(request, force=True)


class _TailorResumeView(_TailorView):
    """Answers and continue: never counted, and their own throttle scope (not `ai-burst`)."""

    throttle_scope = "tailor-continue"


class TailorRunStartView(_TailorView):
    @extend_schema(
        operation_id="tailor_run_start",
        description=(
            "Start a tailoring run on the experience bank (filled from the résumé when empty) and stream it to its "
            "first pause or its end. Counts as one AI use. A refusal before the stream opens is a JSON error."
        ),
        request=TailorRunStartSerializer,
        responses={
            (200, "text/event-stream"): _STREAM,
            400: _INVALID,
            401: OpenApiResponse(TailorErrorSerializer, description="`session_ended`: the account was removed (a demo "
                                                                    "guest that ended or expired)."),
            409: OpenApiResponse(TailorErrorSerializer, description="`run_busy`: another of your runs is streaming."),
            429: OpenApiResponse(TailorLimitError, description="A throttle or budget refusal ({code, detail}), or "
                                                               "an account over its AI count ({detail, scope, "
                                                               "ai_usage})."),
            503: _REFUSED,
        },
        tags=["ai"],
    )
    def post(self, request):
        body = TailorRunStartSerializer(data=request.data, context={"request": request})
        body.is_valid(raise_exception=True)
        user = request.user
        resume, posting = body.validated_data["resume_id"], body.validated_data["job_description"]
        runs.check_can_start(user)  # step 0
        return _with_slot(lambda slot: self._start(user, resume, posting, slot))

    def _start(self, user, resume, posting, slot):
        visitor = _visitor_id(user)
        # One transaction from the bank fill to the stream: any refusal (or error) rolls back the fill, the count,
        # and the run together, so a refused start leaves the bank and the count as they were. Nothing in it waits
        # on a model call (the preflight only reads), and it commits before the stream starts.
        try:
            with transaction.atomic():
                entries = stream.bank_for(user, resume)
                if not entries:
                    raise _Refused(_nothing_to_tailor())  # no count
                if runs.live_run_exists(user):
                    raise _Refused(_conflict("run_busy", OTHER_RUN_BUSY))  # before counting
                over, _reservation = _gate(user)
                if over is not None:
                    raise _Refused(over)
                run = TailorRun.objects.create(user=user, source_resume=resume,
                                               job_title=runs.job_title_from(posting), job_description=posting)
                token, busy = _claim(run)  # step 1: the race-safe check
                if busy is not None:
                    raise _Refused(busy)
                snapshot = stream.read_snapshot(run)  # step 2
                budget = _preflight(run, snapshot, entries, visitor)  # step 5
                if budget is not None:
                    raise _Refused(budget)
                # One row per run, when it starts (the count is kept from here on; a failed run is logged by
                # `stream.drive` and retried with continue).
                record_usage(user, stream.FEATURE, input_length=len(posting), output_length=0, success=True)
                lead = (sse.event("run", {"run_id": str(run.id)}),)
                events = stream.drive(run, token, graph.initial_state(posting, entries, visitor_id=visitor), lead=lead)
        except _Refused as refused:
            return refused.response
        return stream.stream_response(events, run=run, token=token, idle_status=Status.RUNNING, slot=slot)


class TailorRunAnswersView(_TailorResumeView):
    @extend_schema(
        operation_id="tailor_run_answers",
        description=(
            "Answer every question the run is waiting on (a declined one included), save the answers to the bank, "
            "and stream the run to its next pause or its end. Not counted as an AI use."
        ),
        request=TailorAnswersSerializer,
        responses={(200, "text/event-stream"): _STREAM, 400: _INVALID, 404: _NOT_YOURS, 409: _BUSY, 429: _LIMITED,
                   503: _REFUSED},
        tags=["ai"],
    )
    def post(self, request, run_id):
        body = TailorAnswersSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        answers = body.validated_data["answers"]
        run = _own_run(request, run_id)
        return _with_slot(lambda slot: self._answer(request, run, answers, slot))

    def _answer(self, request, run, answers, slot):
        token, busy = _claim(run)  # step 1
        if busy is not None:
            return busy
        handed_over = False
        try:
            snapshot = stream.read_snapshot(run)  # step 2
            try:
                questions = runs.paused_questions(run, snapshot)  # step 4
            except runs.RunNotPaused:
                return _conflict("run_not_paused")
            if {a["question_id"] for a in answers} != {q["id"] for q in questions}:
                return _conflict("questions_changed")
            payload = runs.apply_answers(run, snapshot, answers)  # a ValidationError is the 400
            budget = _preflight(run, snapshot, payload["entries"], _visitor_id(request.user))  # step 5
            if budget is not None:
                return budget  # the answers are saved: a retry resumes with them
            handed_over = True
            events = stream.drive(run, token, Command(resume=payload), resuming=True)
            return stream.stream_response(events, run=run, token=token, idle_status=run.status, slot=slot)
        finally:
            if not handed_over:
                runs.release(run, token, run.status)


class TailorRunContinueView(_TailorResumeView):
    @extend_schema(
        operation_id="tailor_run_continue",
        description=(
            "Pick a run up again after a dropped stream, a budget refusal, or a failed step, and stream it to its "
            "next pause or its end. A run waiting for answers streams its questions; a finished run, its result. "
            "Not counted as an AI use."
        ),
        request=None,
        responses={
            (200, "text/event-stream"): _STREAM,
            400: OpenApiResponse(TailorErrorSerializer, description="`nothing_to_tailor`: a run that never started, "
                                                                    "with an empty bank."),
            404: _NOT_YOURS,
            409: _BUSY,
            429: _LIMITED,
            503: _REFUSED,
        },
        tags=["ai"],
    )
    def post(self, request, run_id):
        run = _own_run(request, run_id)
        # A response with nothing paid to stream (a finished run's result, questions only) holds the slot only
        # while this view decides, and gives it back before it answers.
        return _with_slot(lambda slot: self._continue(request, run, slot))

    def _continue(self, request, run, slot):
        token, busy = _claim(run)  # step 1
        if busy is not None:
            return busy
        handed_over = False
        try:
            if stream.is_done(run):  # step 3
                runs.release(run, token, Status.DONE)
                handed_over = True
                return stream.stream_response(iter([sse.event("result", stream.result_payload(run))]), heartbeats=False)
            snapshot = stream.read_snapshot(run)  # step 2
            visitor = _visitor_id(request.user)
            entries = runs.bank_entries(run.user)  # read once (step 5)
            resuming = lost_pause = False
            try:
                questions = runs.paused_questions(run, snapshot) if tuple(snapshot.next or ()) == ("ask",) else None
            except runs.RunNotPaused:
                # At `ask` with no interrupt written (`ask` raised, or a worker died before it ran): continuing from
                # the checkpoint runs `ask` again, which pauses with its questions. That makes no model call, so it
                # is free: no failed-run cap or counter, no budget preflight.
                questions, lost_pause = None, True
            if questions is not None:  # step 7
                if any(q["id"] not in (run.answers or {}) for q in questions):
                    run.pending_questions = questions
                    TailorRun.objects.filter(pk=run.pk).update(pending_questions=questions,
                                                               updated_at=timezone.now())
                    runs.release(run, token, Status.PAUSED)
                    handed_over = True
                    event = sse.event("questions", {"questions": stream.shown_questions(questions, request.user)})
                    return stream.stream_response(iter([event]), heartbeats=False)
                payload = runs.resume_payload(run, snapshot, entries)
                graph_input, entries, resuming = Command(resume=payload), payload["entries"], True
            elif stream.finished(snapshot):
                graph_input = stream.NOTHING_TO_RUN  # step 10: only the result is left to save
            elif stream.never_started(snapshot):
                if not entries:  # nothing to send: no paid call on an empty bank
                    return _nothing_to_tailor()
                graph_input = graph.initial_state(run.job_description, entries, visitor_id=visitor)
            else:
                graph_input = None  # from the last checkpoint
            # The cap is for paid retries: a stretch with no model call (only the save is left) is never refused by
            # it and never counted toward it.
            paid_retry = run.status == Status.FAILED and not lost_pause and bool(stretch.stretch_from(snapshot))
            if paid_retry and run.failed_continues >= FAILED_CONTINUES_MAX:
                return _conflict("run_failed")
            budget = None if lost_pause else _preflight(run, snapshot, entries, visitor)  # step 5
            if budget is not None:
                return budget
            handed_over = True
            events = stream.drive(run, token, graph_input, resuming=resuming, paid_retry=paid_retry)
            return stream.stream_response(events, run=run, token=token, idle_status=run.status, slot=slot)
        finally:
            if not handed_over:
                runs.release(run, token, run.status)


class TailorRunDetailView(APIView):
    """GET a run (never throttled); DELETE it (a write: the per-user `writes` throttle, like bank and resume CRUD,
    with its own 429 copy rather than the AI refusal). Both are the owner's only."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [WriteRateThrottle]  # skips GET (safe methods)

    def handle_exception(self, exc):
        if isinstance(exc, Throttled):
            return Response({"code": "rate_limited", "detail": WRITES_THROTTLED},
                            status=status.HTTP_429_TOO_MANY_REQUESTS,
                            headers={"Retry-After": str(int(exc.wait or 60))})
        return super().handle_exception(exc)

    @extend_schema(
        operation_id="tailor_run_retrieve",
        description="A tailoring run's status, steps, pending questions, and result.",
        responses={200: TailorRunSerializer, 404: _NOT_YOURS},
        tags=["ai"],
    )
    def get(self, request, run_id):
        run = _own_run(request, run_id)
        return Response(TailorRunSerializer({
            "id": run.id,
            "status": run.status,
            "job_title": run.job_title,
            "job_description": run.job_description,
            "created_at": run.created_at,
            "source_resume_id": run.source_resume_id,
            "steps": run.steps or [],
            "pending_questions": stream.shown_questions(run.pending_questions, request.user),
            "result": run.result or None,
            "result_resume_id": run.result_resume_id,
            "live": run.lease_until is not None and run.lease_until > timezone.now(),
        }).data)

    @extend_schema(
        operation_id="tailor_run_destroy",
        description="Delete a tailoring run that is not running. The tailored resume it saved stays.",
        responses={
            204: None,
            404: _NOT_YOURS,
            409: OpenApiResponse(TailorErrorSerializer, description="`run_busy`: the run is streaming."),
            429: OpenApiResponse(TailorErrorSerializer, description="`rate_limited`: too many writes in a short time "
                                                                    "(the per-user `writes` throttle)."),
        },
        tags=["ai"],
    )
    def delete(self, request, run_id):
        _own_run(request, run_id)
        # The same locks, in the same order, as `runs.claim_live` (the user's row, then the run's), so a delete
        # and a claim are serialized: a delete never removes a run a stream just took, and no deadlock.
        with transaction.atomic():
            get_user_model().objects.select_for_update(no_key=True).filter(pk=request.user.pk).first()
            run = TailorRun.objects.select_for_update().filter(pk=run_id, user=request.user).first()
            if run is None:
                return Response(status=status.HTTP_404_NOT_FOUND)
            if run.lease_until is not None and run.lease_until > timezone.now():
                return _conflict("run_busy")
            run.delete()  # its checkpoint thread goes on commit (`runs.delete_checkpoint_thread`)
        return Response(status=status.HTTP_204_NO_CONTENT)
