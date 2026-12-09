"""The streaming tailoring endpoints under /api/ai/tailor-runs: start, answers, continue, and status.

The model is a scripted fake client (no network); everything else is real: the dollar ledger, the usage counters,
LangGraph's Postgres checkpointer, and the worker thread each stream runs its graph in. So these tests use
transactional databases (the worker thread has its own connection)."""

import json
import secrets
import threading
import time
import uuid
from unittest import mock
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from langgraph.graph import END, START, StateGraph
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle
from typing_extensions import TypedDict

from apps.ai import ledger, service
from apps.ai.models import AIUsageLog, TailorRun
from apps.ai.refusals import REFUSALS
from apps.ai.tailor import checkpoints, graph, runs, stretch
from apps.ai.tailor import stream as tailor_stream
from apps.ai.tailor.views import TailorRunContinueView
from apps.bank.from_resume import entries_from_resume
from apps.bank.models import BankEntry
from apps.demo.quotas import DemoLimitReached, guest_storage_bytes
from apps.demo.sample_tailoring import SAMPLE_ANSWERS
from apps.resumes.models import Resume

from .fakes import THINKING, _response, _text

pytestmark = pytest.mark.django_db(transaction=True)

URL = "/api/ai/tailor-runs"
SAME_RUN_BUSY = "This run is already going in another tab or request. Wait for it to finish, then try again."
OTHER_RUN_BUSY = "Another tailoring run is in progress. Wait for it to finish, then try again."
POSTING = "Platform Engineer at Zephyrcorp.\nMust have Terraform and Python."
CONTENT = {
    "personalInfo": {"name": "Maya Chen", "email": "maya@example.com"},
    "summary": "Backend engineer.",
    "workExperience": [{"id": "w1", "company": "Northwind", "position": "Backend Engineer", "location": "Remote",
                        "startDate": "2022-03", "endDate": None, "bullets": ["Built billing APIs in Python."]}],
    "education": [],
    "skills": ["Python"],
    "projects": [],
}


# --- the scripted model --------------------------------------------------------------------------------

class _Model:
    """A fake Anthropic client serving both entry points from one script. An entry may be a response, an exception
    (raised), or a callable returning either (called when its turn comes, in the stream's worker thread)."""

    def __init__(self):
        self.script = []
        self.calls = []
        self.messages = self
        self.beta = SimpleNamespace(messages=self)
        self._lock = threading.Lock()

    def with_options(self, **_kwargs):
        return self

    def create(self, **kwargs):
        with self._lock:
            self.calls.append(kwargs)
            n = len(self.calls)
        if n > len(self.script):
            raise AssertionError(f"Model call #{n} is beyond the script of {len(self.script)}.")
        item = self.script[n - 1]
        if callable(item):
            item = item()
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture
def model(monkeypatch):
    fake = _Model()
    monkeypatch.setattr(service, "_client", lambda: fake)
    return fake


def _haiku(payload):
    return _response(THINKING, _text(json.dumps(payload)), model="claude-haiku-5-5")


def _sonnet(payload):
    return _response(THINKING, _text(json.dumps(payload)))


def _id(user, kind):
    return str(BankEntry.objects.filter(user=user, kind=kind).values_list("id", flat=True).first())


def _select(user):
    return lambda: _haiku({"entry_ids": [_id(user, "role"), _id(user, "skill")]})


def _gaps(*topics):
    return _haiku({"questions": [{"kind": "gap", "topic": t, "entry_id": "", "text": f"Have you used {t}?"}
                                 for t in topics]})


def _rewrite(user):
    def reply():
        role, skill = _id(user, "role"), _id(user, "skill")
        return _sonnet({
            "summary": "Backend engineer who ships Python services.",
            "roles": [{"entry_id": role, "bullets": [{"text": "Built billing APIs in Python.", "entry_ids": [role]}]}],
            "skills": [{"text": "Python", "entry_ids": [skill]}],
        })
    return reply


FACT_OK = _sonnet({"findings": []})
SCORE_OK = _haiku({"match_score": 85, "good_enough": True, "advice": []})


def _gated(gate, item):
    def reply():
        assert gate.wait(timeout=10)
        return item() if callable(item) else item
    return reply


# --- helpers -------------------------------------------------------------------------------------------

@pytest.fixture
def resume(user):
    return Resume.objects.create(user=user, title="Base", content=CONTENT)


@pytest.fixture
def api(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.fixture
def guest_setup(guest, settings):
    settings.AI_VISITOR_BUDGET_USD = Decimal("0.60")  # production's value (James, 2026-12-08), set explicitly
    client = APIClient()
    client.force_authenticate(user=guest)
    return client, Resume.objects.create(user=guest, title="Sample", content=CONTENT)


def _start(client, resume, posting=POSTING, **extra):
    return client.post(URL, {"resume_id": str(resume.id), "job_description": posting}, format="json", **extra)


def _answers(client, run_id, answers):
    return client.post(f"{URL}/{run_id}/answers", {"answers": answers}, format="json")


def _continue(client, run_id):
    return client.post(f"{URL}/{run_id}/continue", format="json")


def _parse(chunk):
    text = chunk.decode() if isinstance(chunk, bytes) else chunk
    if text.startswith(":"):
        return None  # a heartbeat
    name_line, data_line = text.rstrip("\n").split("\n")
    assert name_line.startswith("event: ") and data_line.startswith("data: ")
    return name_line[len("event: "):], json.loads(data_line[len("data: "):])


def _events(response):
    assert response.status_code == 200, getattr(response, "data", response)
    return [e for e in map(_parse, response.streaming_content) if e]


def _next_event(chunks):
    while True:
        event = _parse(next(chunks))
        if event:
            return event


def _names(events):
    return [name for name, _ in events]


def _steps(events):
    return [data["step"] for name, data in events if name == "step"]


def _wait_for(check, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


def _released(run_id):
    return lambda: TailorRun.objects.get(pk=run_id).lease_token is None


def _graph_state(run_id):
    with checkpoints.open_saver() as saver:
        return graph.build(saver).get_state({"configurable": {"thread_id": str(run_id)}})


def _paused(client, owner, resume, model, topics=("terraform",)):
    model.script += [_select(owner), _gaps(*topics)]
    events = _events(_start(client, resume))
    assert _names(events)[-1] == "questions"
    return events[0][1]["run_id"], events[-1][1]["questions"]


def _checkpoint_rows(run_id) -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT (SELECT COUNT(*) FROM checkpoints WHERE thread_id = %(t)s)"
            " + (SELECT COUNT(*) FROM checkpoint_blobs WHERE thread_id = %(t)s)"
            " + (SELECT COUNT(*) FROM checkpoint_writes WHERE thread_id = %(t)s)", {"t": str(run_id)})
        return cursor.fetchone()[0]


@pytest.fixture(autouse=True)
def _free_stream_slots():
    """Each test starts and ends with every per-process stream slot free."""
    tailor_stream._reset_slots()
    yield
    tailor_stream._reset_slots()


def _counts(user):
    user.refresh_from_db()
    return user.ai_calls_today, user.ai_calls_this_month


# --- the brief's tests -----------------------------------------------------------------------------------

def test_start_streams_steps_then_questions(api, user, resume, model):
    model.script += [_select(user), _gaps("terraform")]
    response = _start(api, resume)
    assert response["Content-Type"].startswith("text/event-stream")
    events = _events(response)
    assert _names(events) == ["run", "step", "step", "questions"]
    run_id = events[0][1]["run_id"]
    assert _steps(events) == ["select", "find_gaps"]
    assert all(data["summary"] for name, data in events if name == "step")
    (question,) = events[-1][1]["questions"]
    assert (question["kind"], question["topic"], question["suggested_answer"]) == ("gap", "terraform", None)

    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.lease_token, run.lease_until) == ("paused", None, None)
    assert [s["step"] for s in run.steps] == ["select", "find_gaps"] and all(s["at"] for s in run.steps)
    assert [q["id"] for q in run.pending_questions] == [question["id"]]
    assert run.job_title == "Platform Engineer at Zephyrcorp." and run.source_resume_id == resume.id
    assert BankEntry.objects.filter(user=user).count() == 2  # the empty bank was filled from the résumé
    assert len(model.calls) == 2

    status = api.get(f"{URL}/{run_id}")
    assert status.status_code == 200
    body = status.json()
    assert body["id"] == run_id and body["status"] == "paused"
    assert [s["step"] for s in body["steps"]] == ["select", "find_gaps"]
    assert body["pending_questions"] == [question]
    assert body["result"] is None and body["result_resume_id"] is None


def test_answers_resume_to_result(api, user, resume, model):
    run_id, (question,) = _paused(api, user, resume, model)
    model.script += [_rewrite(user), FACT_OK, SCORE_OK]
    events = _events(_answers(api, run_id, [{"question_id": question["id"], "has_experience": True,
                                             "text": "Two years of Terraform at Northwind."}]))
    assert _names(events) == ["step"] * 5 + ["result"]
    assert _steps(events) == ["ask", "rewrite", "fact_check", "score", "finish"]
    result = events[-1][1]
    tailored = Resume.objects.get(pk=result["result_resume_id"], user=user)
    assert tailored.title == "Tailored: Platform Engineer at Zephyrcorp."
    assert result["result"]["match_score"] == 85
    assert result["result"]["draft"]["skills"] == [{"text": "Python", "entry_ids": [_id(user, "skill")]}]

    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.lease_token, run.pending_questions) == ("done", None, [])
    assert run.answers[question["id"]]["has_experience"] is True
    fact = BankEntry.objects.get(user=user, kind="fact")
    assert fact.detail == "Two years of Terraform at Northwind." and fact.source == "answer"
    assert [s["step"] for s in run.steps][-1] == "finish" and len(run.steps) == 7

    body = api.get(f"{URL}/{run_id}").json()
    assert body["status"] == "done" and body["result_resume_id"] == str(tailored.id)
    assert body["result"]["match_score"] == 85 and body["pending_questions"] == []


def test_start_counts_once_and_answers_do_not(guest, guest_setup, model):
    client, resume = guest_setup
    assert _counts(guest) == (0, 0)
    run_id, (question,) = _paused(client, guest, resume, model)
    assert _counts(guest) == (1, 1)
    # A guest's question carries the demo's hand-written answer, in the stream and in the status.
    assert question["suggested_answer"] == SAMPLE_ANSWERS["topic:terraform"]
    assert client.get(f"{URL}/{run_id}").json()["pending_questions"][0]["suggested_answer"] == \
        SAMPLE_ANSWERS["topic:terraform"]

    # Continue while the questions are unanswered: the questions again, nothing runs.
    events = _events(_continue(client, run_id))
    assert _names(events) == ["questions"] and events[0][1]["questions"] == [question]
    assert len(model.calls) == 2

    model.script += [_rewrite(guest), FACT_OK, SCORE_OK]
    events = _events(_answers(client, run_id, [{"question_id": question["id"], "has_experience": True,
                                                "text": question["suggested_answer"]}]))
    assert _names(events)[-1] == "result"
    # Continue on a finished run: its result again, no model call.
    events = _events(_continue(client, run_id))
    assert _names(events) == ["result"] and events[0][1]["result_resume_id"]
    assert len(model.calls) == 5

    assert _counts(guest) == (1, 1)
    assert list(AIUsageLog.objects.filter(user=guest).values_list("feature", "success")) == [("tailor-run", True)]


@pytest.mark.parametrize(("name", "value", "code"), [
    ("AI_VISITOR_BUDGET_USD", "0.15", "ai_visitor_used"),  # a cap below one start's worst case
    ("AI_MONTHLY_BUDGET_USD", "0.20", "ai_daily_used"),  # the day's room is below it
])
def test_preflight_refusal_is_429_and_refunds_count(guest, guest_setup, model, settings, name, value, code):
    client, resume = guest_setup
    setattr(settings, name, Decimal(value))
    response = _start(client, resume)
    assert response.status_code == REFUSALS[code][0]
    assert response.json() == {"detail": REFUSALS[code][1], "code": code}
    assert _counts(guest) == (0, 0)
    assert not TailorRun.objects.exists()
    assert model.calls == []


# --- the visitor-cap refusal says whether the allowance is used or only this run is too large (Ruling R80) ---

def _spend(guest, micros):
    get_user_model().objects.filter(pk=guest.pk).update(demo_ai_spent_micros=micros)


def _cap():
    return int(django_settings.AI_VISITOR_BUDGET_USD * 1_000_000)


def _smallest_start():
    return stretch.cost_micros("select", 0, stretch.input_bound([], ""))


def test_a_fresh_guest_with_a_non_latin_bank_gets_run_too_large(guest, guest_setup, model):
    """Input is priced by UTF-8 bytes: a Cyrillic bank costs about twice what the same length in English does, so its
    worst case passes the $0.60 cap before the guest spent anything. The allowance is not used, so the copy says the
    run is too large, not that the allowance is gone."""
    client, resume = guest_setup
    for i in range(12):
        BankEntry.objects.create(user=guest, kind="project", title=f"Проект {i}", detail="Ж" * 1000, position=i)
    entries = runs.bank_entries(guest)
    assert stretch.cost_micros("select", 0, stretch.input_bound(entries, POSTING)) > _cap() > _smallest_start()
    response = _start(client, resume)
    assert response.status_code == 429
    assert response.json() == {"detail": REFUSALS["ai_run_too_large"][1], "code": "ai_run_too_large"}
    assert _counts(guest) == (0, 0)
    assert not TailorRun.objects.exists()
    assert model.calls == []


@pytest.mark.parametrize(("over_by", "code"), [(0, "ai_run_too_large"), (1, "ai_visitor_used")])
def test_a_start_says_used_only_when_no_run_could_fit(guest, guest_setup, model, over_by, code):
    """What's left is exactly the smallest run's worst case (an empty bank and posting): this run, a little larger,
    is too large. One micro-dollar less and no run of any size fits: the allowance is used."""
    client, resume = guest_setup
    _spend(guest, _cap() - _smallest_start() + over_by)
    response = _start(client, resume)
    assert response.status_code == 429
    assert response.json() == {"detail": REFUSALS[code][1], "code": code}
    assert _counts(guest) == (0, 0)
    assert not TailorRun.objects.exists()
    assert model.calls == []


@pytest.mark.parametrize(("over_by", "code"), [(0, "ai_run_too_large"), (1, "ai_visitor_used")])
def test_answers_refused_on_the_visitor_cap_say_which(guest, guest_setup, model, over_by, code):
    client, resume = guest_setup
    run_id, (question,) = _paused(client, guest, resume, model)
    _spend(guest, _cap() - stretch.smallest_micros(_graph_state(run_id)) + over_by)
    response = _answers(client, run_id, [{"question_id": question["id"], "has_experience": True,
                                          "text": "Two years of Terraform."}])
    assert response.status_code == 429
    assert response.json() == {"detail": REFUSALS[code][1], "code": code}
    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.lease_token) == ("paused", None)
    assert question["id"] in run.answers  # saved: a retry resumes with them
    assert len(model.calls) == 2


@pytest.mark.parametrize(("over_by", "code"), [(0, "ai_run_too_large"), (1, "ai_visitor_used")])
def test_continue_refused_on_the_visitor_cap_says_which(guest, guest_setup, model, monkeypatch, over_by, code):
    client, resume = guest_setup
    reserve = ledger.reserve

    def refuse_the_rewrite(**kwargs):
        if kwargs["feature"] == "tailor-rewrite":
            raise ledger.BudgetRefused("daily")
        return reserve(**kwargs)

    monkeypatch.setattr(ledger, "reserve", refuse_the_rewrite)
    model.script += [_select(guest), _gaps()]
    events = _events(_start(client, resume))
    assert events[-1][1]["code"] == "ai_daily_used"
    run_id = events[0][1]["run_id"]
    snapshot = _graph_state(run_id)
    assert snapshot.next == ("rewrite",)
    _spend(guest, _cap() - stretch.smallest_micros(snapshot) + over_by)
    response = _continue(client, run_id)
    assert response.status_code == 429
    assert response.json() == {"detail": REFUSALS[code][1], "code": code}
    assert TailorRun.objects.get(pk=run_id).status == "paused"
    assert len(model.calls) == 2


@pytest.mark.parametrize(("settled", "code"), [
    (0, "ai_busy"),  # a fresh guest with an ATS check still running: wait for it, the allowance is not used
    (None, "ai_visitor_used"),  # even with that call settled at nothing, no run of any size fits
])
def test_a_guests_own_call_in_flight_is_not_spent_allowance(guest, guest_setup, model, settled, code):
    client, resume = guest_setup
    if settled is None:
        _spend(guest, _cap() - _smallest_start() + 1)
    hold = ledger.reserve(amount_micros=350_000, feature="ats-check", model=django_settings.AI_MODEL_TAILOR,
                          visitor_id=guest.pk)
    response = _start(client, resume)
    assert response.status_code == 429
    assert response.json() == {"detail": REFUSALS[code][1], "code": code}
    assert not TailorRun.objects.exists() and model.calls == []
    if code == "ai_busy":
        ledger.settle(hold, 20_000, how="usage")  # the call finishes: the run now fits
        model.script += [_select(guest), _gaps("terraform")]
        assert _names(_events(_start(client, resume)))[-1] == "questions"


def test_start_with_nothing_to_tailor_is_400(api, user, model):
    empty = Resume.objects.create(user=user, title="Empty", content={"personalInfo": {}, "workExperience": []})
    response = _start(api, empty, HTTP_ACCEPT="text/event-stream")  # an error is still JSON, whatever was asked for
    assert response.status_code == 400
    assert response["Content-Type"] == "application/json"
    assert response.json()["code"] == "nothing_to_tailor"
    assert _counts(user) == (0, 0)
    assert not TailorRun.objects.exists() and not BankEntry.objects.exists()


def test_posting_over_limit_is_400(api, user, resume, model):
    for posting in ("x" * 8001, "   "):
        response = _start(api, resume, posting)
        assert response.status_code == 400
        assert "job_description" in response.json()
    other = get_user_model().objects.create_user(email="o@example.com", name="Other", password="sup3rSecret!")
    theirs = Resume.objects.create(user=other, title="Theirs", content=CONTENT)
    assert _start(api, theirs).status_code == 400  # someone else's résumé "does not exist"
    assert _counts(user) == (0, 0)
    assert not TailorRun.objects.exists()
    model.script += [_select(user), _gaps("terraform")]
    assert _names(_events(_start(api, resume, "y" * 8000)))[-1] == "questions"  # the limit itself is fine


def test_concurrent_continue_is_409(api, user, resume, model):
    gate = threading.Event()
    model.script += [_select(user), _gated(gate, _gaps("terraform"))]
    chunks = iter(_start(api, resume).streaming_content)
    name, data = _next_event(chunks)
    assert name == "run"
    run_id = data["run_id"]
    assert _next_event(chunks)[0] == "step"  # select done; find_gaps is running
    busy = _continue(api, run_id)
    assert busy.status_code == 409 and busy.json() == {"code": "run_busy", "detail": SAME_RUN_BUSY}
    busy = _answers(api, run_id, [{"question_id": "x", "has_experience": False, "text": ""}])
    assert busy.status_code == 409 and busy.json() == {"code": "run_busy", "detail": SAME_RUN_BUSY}
    gate.set()
    rest = [e for e in map(_parse, chunks) if e]
    assert _names(rest) == ["step", "questions"]
    assert TailorRun.objects.get(pk=run_id).status == "paused"


def test_disconnect_leaves_run_resumable(api, user, resume, model):
    gate = threading.Event()
    model.script += [_select(user), _gated(gate, _gaps()), _rewrite(user), FACT_OK, SCORE_OK]
    response = _start(api, resume)
    chunks = iter(response.streaming_content)
    run_id = _next_event(chunks)[1]["run_id"]
    assert _next_event(chunks) == ("step", {"step": "select", "summary": "Picked 2 of 2 entries"})
    response.close()  # the client went away while find_gaps runs
    gate.set()
    _wait_for(_released(run_id))  # the step in progress finished, then the worker stopped
    run = TailorRun.objects.get(pk=run_id)
    assert run.status == "running"  # not failed: the graph stopped between steps
    assert [s["step"] for s in run.steps] == ["select", "find_gaps"]
    assert len(model.calls) == 2

    # A worker that died holding the lease: continue waits for the lease to expire, then finishes the run.
    assert runs.claim(run)
    assert _continue(api, run_id).status_code == 409
    TailorRun.objects.filter(pk=run_id).update(lease_until=timezone.now() - timedelta(seconds=1))
    events = _events(_continue(api, run_id))
    assert _steps(events) == ["rewrite", "fact_check", "score", "finish"]
    assert _names(events)[-1] == "result"
    assert TailorRun.objects.get(pk=run_id).status == "done"
    assert len(model.calls) == 5


def test_other_users_run_is_404(api, model):
    other = get_user_model().objects.create_user(email="o@example.com", name="Other", password="sup3rSecret!")
    run = TailorRun.objects.create(user=other, job_title="X", job_description="X", status="paused")
    assert api.get(f"{URL}/{run.id}").status_code == 404
    assert _answers(api, run.id, [{"question_id": "q", "has_experience": False, "text": ""}]).status_code == 404
    assert _continue(api, run.id).status_code == 404
    run.refresh_from_db()
    assert run.lease_token is None  # never claimed


def test_stream_keeps_csp_header(api, user, resume, model, settings):
    settings.DEBUG = False
    model.script += [_select(user), _gaps("terraform")]
    response = _start(api, resume)
    assert "default-src 'self'" in response["Content-Security-Policy"]
    assert response["Content-Type"].startswith("text/event-stream")
    assert response["Cache-Control"] == "no-cache"
    assert response["X-Accel-Buffering"] == "no"
    assert _names(_events(response))[-1] == "questions"


# --- the addendum: budget refusals, the one bank read, guest storage --------------------------------------

def test_a_budget_refusal_mid_stretch_pauses_and_continues_the_next_day_with_no_count(guest, guest_setup, model,
                                                                                        monkeypatch):
    client, resume = guest_setup
    refusing = threading.Event()
    refusing.set()
    reserve = ledger.reserve

    def refuse_the_rewrite(**kwargs):
        if refusing.is_set() and kwargs["feature"] == "tailor-rewrite":
            raise ledger.BudgetRefused("daily")
        return reserve(**kwargs)

    monkeypatch.setattr(ledger, "reserve", refuse_the_rewrite)
    model.script += [_select(guest), _gaps(), _rewrite(guest), FACT_OK, SCORE_OK]
    events = _events(_start(client, resume))
    assert _names(events) == ["run", "step", "step", "error"]
    assert events[-1][1] == {"code": "ai_daily_used", "detail": REFUSALS["ai_daily_used"][1]}
    run_id = events[0][1]["run_id"]
    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.pending_questions, run.lease_token) == ("paused", [], None)
    assert _graph_state(run_id).next == ("rewrite",)
    # Paused by the budget, not waiting for answers: there is nothing to answer.
    refused = _answers(client, run_id, [{"question_id": "q", "has_experience": False, "text": ""}])
    assert refused.status_code == 409 and refused.json()["code"] == "run_not_paused"

    refusing.clear()
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    monkeypatch.setattr(ledger, "utcnow", lambda: tomorrow)
    events = _events(_continue(client, run_id))
    assert _steps(events) == ["rewrite", "fact_check", "score", "finish"]
    assert _names(events)[-1] == "result"
    assert _counts(guest) == (1, 1)
    assert len(model.calls) == 5


def test_a_bank_edit_after_pricing_cannot_enlarge_what_the_run_is_sent(api, user, resume, model, monkeypatch):
    """Review carry-over (a): each request reads the bank once, and prices and sends that one list. Entries added
    in another tab while a request runs (here: during its preflight, and between the answers' bank read and the
    pricing) are never in what the graph gets unless they were priced too."""
    priced = []
    price = stretch.preflight_micros

    def spy(snapshot, bank, posting, **kwargs):
        priced.append([e["id"] for e in bank])
        return price(snapshot, bank, posting, **kwargs)

    added = []

    def edit_in_another_tab():
        entry = BankEntry.objects.create(user=user, kind="project", title=f"Added in another tab {len(added)}",
                                         detail="z" * 900, position=50 + len(added))
        added.append(str(entry.id))

    preflight, apply_answers = ledger.preflight, runs.apply_answers

    def edit_then_preflight(**kwargs):
        edit_in_another_tab()
        return preflight(**kwargs)

    def answer_then_edit(*args, **kwargs):
        payload = apply_answers(*args, **kwargs)
        edit_in_another_tab()
        return payload

    monkeypatch.setattr(stretch, "preflight_micros", spy)
    monkeypatch.setattr(ledger, "preflight", edit_then_preflight)
    monkeypatch.setattr(runs, "apply_answers", answer_then_edit)
    monkeypatch.setattr(runs, "delete_checkpoints_on_commit", lambda run: None)  # read the finished state below
    run_id, (question,) = _paused(api, user, resume, model)
    state = _graph_state(run_id).values
    assert state["initial_ids"] == [e["id"] for e in state["entries"]] == priced[0]
    assert added[0] not in priced[0]

    model.script += [_rewrite(user), FACT_OK, SCORE_OK]
    events = _events(_answers(api, run_id, [{"question_id": question["id"], "has_experience": True,
                                             "text": "Two years of Terraform."}]))
    assert _names(events)[-1] == "result"
    sent = [e["id"] for e in _graph_state(run_id).values["entries"]]
    assert sent == priced[1]
    # The first edit was there when the answers read the bank; the next two came after that read.
    assert added[0] in sent and added[1] not in sent and added[2] not in sent


def test_answers_must_name_exactly_the_questions_shown(api, user, resume, model):
    run_id, questions = _paused(api, user, resume, model, topics=("terraform", "kafka"))
    first = questions[0]["id"]
    for answers in (
        [{"question_id": first, "has_experience": False, "text": ""}],  # one missing
        [{"question_id": q["id"], "has_experience": False, "text": ""} for q in questions]
        + [{"question_id": "other", "has_experience": False, "text": ""}],  # one extra
    ):
        response = _answers(api, run_id, answers)
        assert response.status_code == 409 and response.json()["code"] == "questions_changed"
    response = _answers(api, run_id, [{"question_id": q["id"], "has_experience": True, "text": "   "}
                                      for q in questions])
    assert response.status_code == 400
    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.lease_token, run.answers) == ("paused", None, {})
    assert not BankEntry.objects.filter(kind="fact").exists()


def test_a_run_refused_at_save_is_saved_by_continue(guest, guest_setup, model, settings):
    """Contract step 10: a guest who filled the résumé cap while the run was going gets an error, and the finished
    graph is saved by `continue` once there is room, with no model call."""
    client, resume = guest_setup
    settings.DEMO_GUEST_MAX_RESUMES = 2
    extra = []

    def score_while_another_resume_appears():
        extra.append(Resume.objects.create(user=guest, title="Made in another tab", content=CONTENT))
        return SCORE_OK

    model.script += [_select(guest), _gaps(), _rewrite(guest), FACT_OK, score_while_another_resume_appears]
    events = _events(_start(client, resume))
    assert _names(events)[-1] == "error" and events[-1][1]["code"] == "demo_limit"
    run_id = events[0][1]["run_id"]
    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.result_resume_id) == ("failed", None)
    assert _checkpoint_rows(run_id) > 0  # PR #76 item 2: kept until the result is saved
    extra[0].delete()
    events = _events(_continue(client, run_id))
    assert _names(events) == ["result"]
    assert TailorRun.objects.get(pk=run_id).status == "done"
    assert _checkpoint_rows(run_id) == 0
    assert len(model.calls) == 5


class _Blob(TypedDict):
    text: str


def _seed_thread(thread_id, text):
    builder = StateGraph(_Blob)
    builder.add_node("n", lambda s: {"text": s["text"] + "!"})
    builder.add_edge(START, "n")
    builder.add_edge("n", END)
    with checkpoints.open_saver() as saver:
        builder.compile(checkpointer=saver).invoke({"text": text}, {"configurable": {"thread_id": thread_id}})


def test_guest_storage_counts_tailor_runs_and_their_checkpoints(guest, settings):
    """Review carry-over (b)."""
    before = guest_storage_bytes(guest.pk)
    run = TailorRun.objects.create(user=guest, job_title="Job", job_description=secrets.token_hex(3000),
                                   answers={"q": {"text": secrets.token_hex(500)}})
    with_run = guest_storage_bytes(guest.pk)
    assert with_run - before >= 3000
    _seed_thread(str(run.id), secrets.token_hex(3000))
    _seed_thread(secrets.token_hex(8), secrets.token_hex(3000))  # someone else's thread does not count
    with_checkpoints = guest_storage_bytes(guest.pk)
    assert with_checkpoints - with_run >= 3000

    settings.DEMO_GUEST_MAX_STORAGE_BYTES = with_checkpoints
    with pytest.raises(DemoLimitReached):
        runs.check_can_start(guest)
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = with_checkpoints + 1
    runs.check_can_start(guest)

    run.delete()  # the run and, once the deletion commits, its checkpoints
    assert guest_storage_bytes(guest.pk) == before


def test_a_guests_storage_grows_with_a_run_and_then_refuses_a_start(guest, guest_setup, model, settings):
    client, resume = guest_setup
    model.script += [_select(guest), _gaps("terraform")]
    BankEntry.objects.bulk_create(entries_from_resume(resume))  # filled first, so only the run adds storage
    before = guest_storage_bytes(guest.pk)
    events = _events(_start(client, resume))
    assert _names(events)[-1] == "questions"
    after = guest_storage_bytes(guest.pk)
    assert after > before + len(POSTING)  # the run row and its checkpoints
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = after
    refused = _start(client, resume)
    assert refused.status_code == 400 and refused.json()["code"] == "demo_limit"
    assert TailorRun.objects.count() == 1 and _counts(guest) == (1, 1)


def test_answers_and_continue_have_their_own_throttle(api, user, resume, model, monkeypatch):
    """Continuing a run never trips `ai-burst` (it is not an AI use); it has its own scope, refused with the AI
    rate-limit copy."""
    assert django_settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["tailor-continue"] == "60/hour"
    assert TailorRunContinueView.throttle_scope == "tailor-continue"
    cache.clear()
    monkeypatch.setattr(SimpleRateThrottle, "THROTTLE_RATES",
                        {"ai-burst": "1/hour", "tailor-continue": "2/hour", "writes": None})
    run_id, _ = _paused(api, user, resume, model)  # the one ai-burst request
    for _ in range(2):
        assert _names(_events(_continue(api, run_id))) == ["questions"]
    refused = _continue(api, run_id)
    assert refused.status_code == 429 and refused.json()["code"] == "ai_rate_limited"
    assert _start(api, resume).json()["code"] == "ai_rate_limited"  # ai-burst is spent by the start alone
    cache.clear()



# --- round 1 fixes ---------------------------------------------------------------------------------------

def test_one_live_stream_per_user(api, user, resume, model):
    """I1: while one of a user's runs holds a live lease, a start, answers, or continue on another of their runs is
    409 `run_busy` (one visitor can't take every server thread). The refused start is not counted."""
    paused_id, (question,) = _paused(api, user, resume, model)
    gate = threading.Event()
    model.script += [_select(user), _gated(gate, _gaps("kafka"))]
    chunks = iter(_start(api, resume).streaming_content)
    live_id = _next_event(chunks)[1]["run_id"]
    assert _next_event(chunks)[0] == "step"  # the live run is inside find_gaps
    before = _counts(user)
    for response in (_start(api, resume), _continue(api, paused_id),
                     _answers(api, paused_id, [{"question_id": question["id"], "has_experience": False, "text": ""}])):
        assert response.status_code == 409
        assert response.json() == {"code": "run_busy", "detail": OTHER_RUN_BUSY}  # N1: says which run is busy
    assert _counts(user) == before
    assert {str(i) for i in TailorRun.objects.values_list("id", flat=True)} == {paused_id, live_id}
    assert TailorRun.objects.get(pk=paused_id).lease_token is None  # never claimed
    # Someone else is not affected.
    other = get_user_model().objects.create_user(email="o@example.com", name="Other", password="sup3rSecret!")
    other_api = APIClient()
    other_api.force_authenticate(user=other)
    assert _start(other_api, resume).status_code == 400  # not their résumé: refused for that, not for the lease
    gate.set()
    assert _names([e for e in map(_parse, chunks) if e]) == ["step", "questions"]
    assert _names(_events(_continue(api, paused_id))) == ["questions"]  # free again once the stream ended


def test_claims_for_one_user_are_serialized(user):
    """I1, the race: two requests claim two of one user's runs at the same moment. The first is held after its
    check, inside its claim; unlocked, the second would pass the check and claim too. The user-row lock makes the
    second wait, then see the first's live lease."""
    first_run = TailorRun.objects.create(user=user, job_title="A", job_description="a")
    second_run = TailorRun.objects.create(user=user, job_title="B", job_description="b")
    first_inside, second_done = threading.Event(), threading.Event()
    claim = runs.claim
    tokens, errors = {}, []

    def held_claim(run):
        if threading.current_thread().name == "first":
            first_inside.set()
            second_done.wait(timeout=1.5)  # long enough for an unlocked second claim to finish first
        return claim(run)

    def take(name, run_id):
        try:
            tokens[name] = runs.claim_live(TailorRun.objects.get(pk=run_id))
        except runs.AnotherRunLive:
            tokens[name] = None
        except Exception as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(exc)
        finally:
            if name == "second":
                second_done.set()
            connection.close()

    with mock.patch.object(runs, "claim", held_claim):
        first = threading.Thread(target=take, args=("first", first_run.pk), name="first")
        first.start()
        assert first_inside.wait(timeout=5)
        second = threading.Thread(target=take, args=("second", second_run.pk), name="second")
        second.start()
        first.join(timeout=10)
        second.join(timeout=10)
    assert not errors
    assert tokens["first"] and tokens["second"] is None


def test_a_stream_never_read_releases_its_lease(api, user, resume, model):
    """M1: a response closed before its body was ever iterated releases the run as running, so continue works at
    once instead of after LEASE_SECONDS."""
    response = _start(api, resume)
    run = TailorRun.objects.get()
    assert run.lease_token is not None
    response.close()
    run.refresh_from_db()
    assert (run.status, run.lease_token) == ("running", None)
    assert model.calls == []
    model.script += [_select(user), _gaps("terraform")]
    assert _names(_events(_continue(api, run.pk)))[-1] == "questions"


def test_a_lost_lease_ends_the_stream_with_run_busy(api, user, resume, model, monkeypatch):
    """M3: when another worker took the run over, the stream says so, and the lease (not ours) is not released."""
    model.script += [_select(user)]
    monkeypatch.setattr(runs, "renew", lambda run, token: False)
    events = _events(_start(api, resume))
    assert _names(events) == ["run", "step", "error"]
    assert events[-1][1]["code"] == "run_busy"
    assert TailorRun.objects.get().lease_token is not None


def test_a_budget_refusal_right_after_answers_clears_the_questions(api, user, resume, model, monkeypatch):
    """M4: the refusal comes before the stream saw the graph past `ask` (LangGraph yields a step's update before its
    checkpoint); the run is still left with no pending questions, since `ask` makes no call."""
    run_id, (question,) = _paused(api, user, resume, model)
    reserve = ledger.reserve

    def refuse_the_rewrite(**kwargs):
        if kwargs["feature"] == "tailor-rewrite":
            raise ledger.BudgetRefused("daily")
        return reserve(**kwargs)

    monkeypatch.setattr(ledger, "reserve", refuse_the_rewrite)
    monkeypatch.setattr(tailor_stream, "past_ask", lambda app, config: False)
    events = _events(_answers(api, run_id, [{"question_id": question["id"], "has_experience": False, "text": ""}]))
    assert events[-1] == ("error", {"code": "ai_daily_used", "detail": REFUSALS["ai_daily_used"][1]})
    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.pending_questions) == ("paused", [])


def test_a_failed_run_can_be_continued_three_times(api, user, resume, model, settings, caplog):
    """M5 and M7: each continue of a failed run re-runs a paid step at no count, so a failed run gets three; the
    fourth is a 409 that says to start a new run. A failed run is logged."""
    settings.AI_MONTHLY_BUDGET_USD = Decimal("100")
    model.script += [_select(user), _gaps(), RuntimeError("down")]
    events = _events(_start(api, resume))
    assert events[-1][0] == "error"
    run_id = events[0][1]["run_id"]
    assert TailorRun.objects.get(pk=run_id).status == "failed"
    assert f"Tailor run {run_id} failed" in caplog.text
    for attempt in range(1, 4):
        model.script.append(RuntimeError("down"))
        assert _names(_events(_continue(api, run_id))) == ["error"]
        run = TailorRun.objects.get(pk=run_id)
        assert (run.status, run.failed_continues) == ("failed", attempt)
    refused = _continue(api, run_id)
    assert refused.status_code == 409 and refused.json()["code"] == "run_failed"
    assert "start a new run" in refused.json()["detail"].lower()
    assert len(model.calls) == 6
    assert TailorRun.objects.get(pk=run_id).lease_token is None


def test_a_failure_after_the_count_refunds_it(api, user, resume, model, monkeypatch):
    """M8: anything that fails between the count and the stream fails closed: no run, no count."""
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(graph, "initial_state", boom)
    with pytest.raises(RuntimeError, match="boom"):
        _start(api, resume)
    assert _counts(user) == (0, 0)
    assert not TailorRun.objects.exists()


def test_openapi_documents_each_stream_route(settings):
    """M6: each route lists only the codes it can return, GET its 404, the count's 429 shape, and the stream's
    events as a component the client can import."""
    from drf_spectacular.generators import SchemaGenerator

    schema = SchemaGenerator().get_schema(request=None, public=True)
    paths = schema["paths"]

    def codes(path, method="post"):
        return set(paths[path][method]["responses"])

    assert codes("/api/ai/tailor-runs") == {"200", "400", "401", "409", "429", "503"}
    assert codes("/api/ai/tailor-runs/{run_id}/answers") == {"200", "400", "404", "409", "429", "503"}
    assert codes("/api/ai/tailor-runs/{run_id}/continue") == {"200", "400", "404", "409", "429", "503"}
    for path in ("/api/ai/tailor-runs", "/api/ai/tailor-runs/{run_id}/answers", "/api/ai/tailor-runs/{run_id}/continue"):
        assert "tailor_busy" in paths[path]["post"]["responses"]["503"]["description"]  # PR #76 item 1
    session = paths["/api/ai/tailor-runs"]["post"]["responses"]["401"]["content"]["application/json"]["schema"]
    assert session == {"$ref": "#/components/schemas/TailorError"}
    assert codes("/api/ai/tailor-runs/{run_id}", "get") == {"200", "404"}
    limit = paths["/api/ai/tailor-runs"]["post"]["responses"]["429"]["content"]["application/json"]["schema"]
    assert limit == {"$ref": "#/components/schemas/TailorLimitError"}
    components = schema["components"]["schemas"]
    assert len(components["TailorLimitError"]["oneOf"]) == 2
    event = components["TailorStreamEvent"]
    assert event["discriminator"]["propertyName"] == "event"
    assert set(event["discriminator"]["mapping"]) == {"run", "step", "questions", "result", "error"}
    stream = paths["/api/ai/tailor-runs"]["post"]["responses"]["200"]["content"]["text/event-stream"]["schema"]
    assert stream == {"$ref": "#/components/schemas/TailorStreamEvent"}


def test_a_failed_run_at_the_cap_can_still_save_its_finished_result(guest, guest_setup, model, settings):
    """The continue cap is for paid retries: a continue that makes no model call (the graph has finished and only
    the save is left) is neither refused by it nor counted toward it."""
    client, resume = guest_setup
    settings.DEMO_GUEST_MAX_RESUMES = 2
    extra = []

    def score_while_another_resume_appears():
        extra.append(Resume.objects.create(user=guest, title="Made in another tab", content=CONTENT))
        return SCORE_OK

    model.script += [_select(guest), _gaps(), _rewrite(guest), FACT_OK, score_while_another_resume_appears]
    events = _events(_start(client, resume))
    run_id = events[0][1]["run_id"]
    TailorRun.objects.filter(pk=run_id).update(failed_continues=3)
    assert TailorRun.objects.get(pk=run_id).status == "failed"
    extra[0].delete()
    events = _events(_continue(client, run_id))
    assert _names(events) == ["result"]
    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.failed_continues) == ("done", 3)
    assert len(model.calls) == 5



def test_the_claim_locks_the_user_row_without_blocking_its_foreign_keys(user):
    """N2: `FOR NO KEY UPDATE` serializes claims (it conflicts with itself) without blocking inserts of rows that
    reference the user, which a plain `FOR UPDATE` would (a résumé autosave, a usage log row)."""
    from django.test.utils import CaptureQueriesContext

    run = TailorRun.objects.create(user=user, job_title="A", job_description="a")
    with CaptureQueriesContext(connection) as queries:
        assert runs.claim_live(run)
    locks = [q["sql"] for q in queries.captured_queries if "FOR " in q["sql"] and "UPDATE" in q["sql"]]
    assert len(locks) == 1 and "FOR NO KEY UPDATE" in locks[0] and '"accounts_user"' in locks[0]


def test_an_unread_continue_uses_no_retry(api, user, resume, model, settings):
    """N3: the failed-continue counter moves only when the driver starts the paid stretch, so a response closed
    before its body was read leaves the run's retries as they were."""
    settings.AI_MONTHLY_BUDGET_USD = Decimal("100")
    model.script += [_select(user), _gaps(), RuntimeError("down")]
    run_id = _events(_start(api, resume))[0][1]["run_id"]
    assert TailorRun.objects.get(pk=run_id).status == "failed"
    unread = _continue(api, run_id)
    assert unread.status_code == 200
    unread.close()
    run = TailorRun.objects.get(pk=run_id)
    assert (run.failed_continues, run.lease_token, run.status) == (0, None, "failed")
    model.script.append(RuntimeError("down"))
    assert _names(_events(_continue(api, run_id))) == ["error"]
    assert TailorRun.objects.get(pk=run_id).failed_continues == 1


# --- stage fix wave ----------------------------------------------------------------------------------------

def test_continue_recovers_a_run_stopped_at_ask_before_its_interrupt(api, user, resume, model, monkeypatch):
    """Item 1: the graph stands at `ask` with no interrupt written (`ask` raised, or a worker died before it ran).
    Answers say 409 (never 500), and continue runs `ask` again so the run pauses with its questions."""
    ask = graph.ask

    def broken_ask(state):
        raise RuntimeError("ask died")

    monkeypatch.setattr(graph, "ask", broken_ask)
    model.script += [_select(user), _gaps("terraform")]
    events = _events(_start(api, resume))
    assert events[-1][0] == "error"
    run_id = events[0][1]["run_id"]
    snapshot = _graph_state(run_id)
    assert snapshot.next == ("ask",)
    with pytest.raises(runs.RunNotPaused):
        runs.paused_questions(TailorRun.objects.get(pk=run_id), snapshot)
    refused = _answers(api, run_id, [{"question_id": "x", "has_experience": False, "text": ""}])
    assert refused.status_code == 409 and refused.json()["code"] == "run_not_paused"

    monkeypatch.setattr(graph, "ask", ask)
    events = _events(_continue(api, run_id))
    assert _names(events) == ["questions"]
    assert [q["topic"] for q in events[0][1]["questions"]] == ["terraform"]
    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.lease_token) == ("paused", None)
    assert len(model.calls) == 2


@pytest.mark.parametrize("refusal", ["busy", "gate", "preflight"])
def test_a_refused_start_leaves_an_empty_bank_empty(guest, guest_setup, model, settings, refusal):
    """Item 2: the bank is filled from the résumé only for a start that goes ahead."""
    client, resume = guest_setup
    if refusal == "busy":
        TailorRun.objects.create(user=guest, job_title="Live", job_description="x", lease_token=uuid.uuid4(),
                                 lease_until=timezone.now() + timedelta(seconds=60))
    elif refusal == "gate":
        get_user_model().objects.filter(pk=guest.pk).update(ai_calls_this_month=settings.AI_GUEST_CALL_LIMIT)
    else:
        settings.AI_VISITOR_BUDGET_USD = Decimal("0.15")
    response = _start(client, resume)
    assert response.status_code in (409, 429)
    assert not BankEntry.objects.filter(user=guest).exists()
    assert model.calls == []


def test_continue_on_a_never_started_run_with_an_empty_bank_is_400(api, user, resume, model):
    """Item 3."""
    run = TailorRun.objects.create(user=user, source_resume=resume, job_title="Job", job_description="A posting")
    response = _continue(api, run.pk)
    assert response.status_code == 400 and response.json()["code"] == "nothing_to_tailor"
    run.refresh_from_db()
    assert run.lease_token is None
    assert model.calls == []


def test_a_dropped_answers_stream_leaves_no_stale_questions(api, user, resume, model, monkeypatch):
    """Item 4: the stream drops after the graph has left `ask`, before the driver saw its checkpoint; the run is
    released as running with no pending questions."""
    run_id, (question,) = _paused(api, user, resume, model)
    gate = threading.Event()
    model.script += [_gated(gate, _rewrite(user)), FACT_OK, SCORE_OK]
    monkeypatch.setattr(tailor_stream, "past_ask", lambda app, config: False)
    response = _answers(api, run_id, [{"question_id": question["id"], "has_experience": False, "text": ""}])
    chunks = iter(response.streaming_content)
    assert _next_event(chunks)[1]["step"] == "ask"
    response.close()
    gate.set()
    _wait_for(_released(run_id))
    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.pending_questions) == ("running", [])
    assert api.get(f"{URL}/{run_id}").json()["pending_questions"] == []


def test_the_save_does_not_count_the_runs_own_storage(guest, guest_setup, model, settings):
    """Item 5: a guest just under the storage cap at the start is not refused at the save by the run's own row and
    checkpoints (the résumé-count check stays)."""
    client, resume = guest_setup
    BankEntry.objects.bulk_create(entries_from_resume(resume))
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = guest_storage_bytes(guest.pk) + 1
    model.script += [_select(guest), _gaps(), _rewrite(guest), FACT_OK, SCORE_OK]
    events = _events(_start(client, resume))
    assert _names(events)[-1] == "result", events[-1]
    assert TailorRun.objects.get().status == "done"


def test_recovering_a_lost_ask_pause_is_free(guest, guest_setup, model, settings, monkeypatch):
    """Re-review S2: re-running `ask` only pauses (no model call), so recovering a run stopped at `ask` without its
    interrupt skips the failed-run cap, its counter, and the budget preflight."""
    client, resume = guest_setup
    ask = graph.ask

    def broken_ask(state):
        raise RuntimeError("ask died")

    monkeypatch.setattr(graph, "ask", broken_ask)
    model.script += [_select(guest), _gaps("terraform")]
    run_id = _events(_start(client, resume))[0][1]["run_id"]
    monkeypatch.setattr(graph, "ask", ask)
    TailorRun.objects.filter(pk=run_id).update(failed_continues=3)
    settings.AI_VISITOR_BUDGET_USD = Decimal("0")  # the visitor's allowance is used up
    events = _events(_continue(client, run_id))
    assert _names(events) == ["questions"]
    run = TailorRun.objects.get(pk=run_id)
    assert (run.status, run.failed_continues, run.lease_token) == ("paused", 3, None)
    assert len(model.calls) == 2



# --- PR #76 high review ------------------------------------------------------------------------------------

def _second_user_client():
    other = get_user_model().objects.create_user(email="second@example.com", name="Second", password="sup3rSecret!")
    client = APIClient()
    client.force_authenticate(user=other)
    return other, client, Resume.objects.create(user=other, title="Theirs", content=CONTENT)


BUSY_DETAIL = "Tailoring is busy right now. Try again in a minute."


def test_concurrent_streams_are_capped_per_process(api, user, resume, model, settings):
    """Item 1: with the cap at 1, a second user's start while a stream runs is 503 `tailor_busy`, not counted, and
    makes no run; the slot frees when the first stream ends."""
    settings.TAILOR_STREAMS_PER_PROCESS = 1
    other, other_api, theirs = _second_user_client()
    gate = threading.Event()
    model.script += [_select(user), _gated(gate, _gaps("terraform"))]
    chunks = iter(_start(api, resume).streaming_content)
    assert _next_event(chunks)[0] == "run"
    busy = _start(other_api, theirs)
    assert busy.status_code == 503
    assert busy.json() == {"code": "tailor_busy", "detail": BUSY_DETAIL}  # not `ai_busy`, a guest's own call
    assert _counts(other) == (0, 0)
    assert TailorRun.objects.count() == 1 and not BankEntry.objects.filter(user=other).exists()
    gate.set()
    assert _names([e for e in map(_parse, chunks) if e])[-1] == "questions"
    model.script += [_select(other), _gaps("terraform")]
    assert _names(_events(_start(other_api, theirs)))[-1] == "questions"  # the slot was freed


def test_a_disconnect_or_an_unread_body_frees_the_stream_slot(api, user, resume, model, settings):
    settings.TAILOR_STREAMS_PER_PROCESS = 1
    other, other_api, theirs = _second_user_client()
    gate = threading.Event()
    model.script += [_select(user), _gated(gate, _gaps("terraform"))]
    response = _start(api, resume)
    chunks = iter(response.streaming_content)
    assert _next_event(chunks)[0] == "run"
    assert _next_event(chunks)[0] == "step"  # select done; find_gaps is running
    response.close()  # the client went away; its graph thread finishes the step in progress on its own
    unread = _start(other_api, theirs)  # the slot is free at once
    assert unread.status_code == 200
    unread.close()  # never read: the slot frees again
    gate.set()
    _wait_for(_released(TailorRun.objects.get(user=user).pk))
    model.script += [_select(other), _gaps("terraform")]
    other_run = TailorRun.objects.get(user=other)
    assert _names(_events(_continue(other_api, other_run.pk)))[-1] == "questions"


def test_answers_with_no_free_slot_save_nothing(api, user, resume, model, settings):
    run_id, (question,) = _paused(api, user, resume, model)
    settings.TAILOR_STREAMS_PER_PROCESS = 1
    held = tailor_stream.acquire_slot()
    assert held is not None
    response = _answers(api, run_id, [{"question_id": question["id"], "has_experience": True, "text": "Yes."}])
    assert response.status_code == 503 and response.json()["code"] == "tailor_busy"
    assert response["Retry-After"] == "60"
    run = TailorRun.objects.get(pk=run_id)
    assert (run.answers, run.lease_token, run.status) == ({}, None, "paused")
    assert not BankEntry.objects.filter(kind="fact").exists()
    held.release()
    assert tailor_stream.acquire_slot() is not None


def test_a_finished_runs_checkpoints_are_deleted(api, user, resume, model):
    """Item 2: once the result is saved, the run's checkpoint rows go; GET and continue still return it."""
    run_id, (question,) = _paused(api, user, resume, model)
    assert _checkpoint_rows(run_id) > 0
    model.script += [_rewrite(user), FACT_OK, SCORE_OK]
    events = _events(_answers(api, run_id, [{"question_id": question["id"], "has_experience": False, "text": ""}]))
    result = events[-1][1]
    assert _checkpoint_rows(run_id) == 0
    body = api.get(f"{URL}/{run_id}").json()
    assert body["status"] == "done" and body["result_resume_id"] == result["result_resume_id"]
    again = _events(_continue(api, run_id))
    assert again == [("result", result)]


def test_the_storage_check_reads_column_sizes_not_whole_rows(guest):
    """Item 3: whole-row `pg_column_size(t.*)` detoasts every blob; the stored column sizes don't."""
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as queries:
        guest_storage_bytes(guest.pk)
    (sql,) = [q["sql"] for q in queries.captured_queries]
    assert ".*)" not in sql
    for column in ("checkpoint", "metadata", "blob", "task_path"):
        assert f"pg_column_size({column})" in sql or f".{column})" in sql, column


def test_a_done_run_whose_resume_was_deleted_is_not_run_again(api, user, resume, model):
    """Item 2 follow-on: with the checkpoints gone, a done run whose tailored résumé was deleted (the foreign key is
    SET_NULL) must still read as done, never as a run that never started (which would run every paid step again)."""
    run_id, (question,) = _paused(api, user, resume, model)
    model.script += [_rewrite(user), FACT_OK, SCORE_OK]
    events = _events(_answers(api, run_id, [{"question_id": question["id"], "has_experience": False, "text": ""}]))
    Resume.objects.filter(pk=events[-1][1]["result_resume_id"]).delete()
    again = _events(_continue(api, run_id))
    assert _names(again) == ["result"] and again[0][1]["result_resume_id"] is None
    assert len(model.calls) == 5
    assert TailorRun.objects.get(pk=run_id).status == "done"


def test_a_body_read_to_its_end_gives_its_slot_back(settings):
    """Item 1: the end of the body frees the slot even before the server closes the response."""
    settings.TAILOR_STREAMS_PER_PROCESS = 1
    slot = tailor_stream.acquire_slot()
    body = tailor_stream.StreamBody(iter(["x"]), heartbeats=False, slot=slot)
    assert tailor_stream.acquire_slot() is None
    assert list(body) == ["x"]
    assert tailor_stream.acquire_slot() is not None


def test_a_refusal_after_taking_a_slot_gives_it_back(api, user, resume, model, settings):
    """Item 1: a request that takes a slot and then answers without streaming (a 409, or a finished run's result,
    which holds the slot only while the view decides) frees it."""
    run_id, (question,) = _paused(api, user, resume, model)
    settings.TAILOR_STREAMS_PER_PROCESS = 1
    wrong = _answers(api, run_id, [{"question_id": "other", "has_experience": False, "text": ""}])
    assert wrong.status_code == 409 and wrong.json()["code"] == "questions_changed"
    questions_only = _continue(api, run_id)
    assert _names(_events(questions_only)) == ["questions"]
    held = tailor_stream.acquire_slot()
    assert held is not None
    held.release()


def test_a_leaked_slot_is_reclaimed_after_the_longest_stretch(settings, monkeypatch):
    """Re-review P1: a response lost before it was read or closed never gives its slot back. Each slot records when
    it was taken, and taking a slot reclaims any held longer than the longest stretch can run; a late release of a
    reclaimed slot frees nothing that belongs to someone else."""
    settings.TAILOR_STREAMS_PER_PROCESS = 1
    clock = {"now": 1000.0}
    monkeypatch.setattr(tailor_stream, "_now", lambda: clock["now"])
    bound = tailor_stream.slot_max_seconds()
    assert bound >= runs.LEASE_SECONDS
    leaked = tailor_stream.acquire_slot()
    assert leaked is not None
    clock["now"] += bound - 1
    assert tailor_stream.acquire_slot() is None  # a long stretch may still be streaming
    clock["now"] += 2
    current = tailor_stream.acquire_slot()
    assert current is not None  # the leaked slot was reclaimed
    leaked.release()  # late: a no-op
    assert tailor_stream.acquire_slot() is None  # `current` still holds the only slot
    current.release()
    assert tailor_stream.acquire_slot() is not None


# --- delete a run (R36) and the run detail's extra fields (R37) ---------------------------------------------

def test_the_run_detail_has_the_posting_the_title_the_time_and_the_source_resume(api, user, resume, model):
    run_id, _ = _paused(api, user, resume, model)
    body = api.get(f"{URL}/{run_id}").json()
    run = TailorRun.objects.get(pk=run_id)
    assert body["job_title"] == "Platform Engineer at Zephyrcorp." and body["job_description"] == POSTING
    assert body["source_resume_id"] == str(resume.id)
    assert datetime.fromisoformat(body["created_at"].replace("Z", "+00:00")) == run.created_at
    resume.delete()  # the FK is SET_NULL: the run outlives its source résumé
    assert api.get(f"{URL}/{run_id}").json()["source_resume_id"] is None


def test_the_owner_deletes_a_paused_run_and_its_checkpoints(api, user, resume, model):
    run_id, _ = _paused(api, user, resume, model)
    assert _checkpoint_rows(run_id) > 0
    response = api.delete(f"{URL}/{run_id}")
    assert response.status_code == 204 and not response.content
    assert not TailorRun.objects.filter(pk=run_id).exists()
    assert _checkpoint_rows(run_id) == 0
    assert api.get(f"{URL}/{run_id}").status_code == 404


def test_deleting_a_done_run_keeps_the_tailored_resume(api, user, resume, model):
    run_id, (question,) = _paused(api, user, resume, model)
    model.script += [_rewrite(user), FACT_OK, SCORE_OK]
    result = _events(_answers(api, run_id, [{"question_id": question["id"], "has_experience": False,
                                             "text": ""}]))[-1][1]
    assert api.delete(f"{URL}/{run_id}").status_code == 204
    assert not TailorRun.objects.filter(pk=run_id).exists()
    assert Resume.objects.filter(pk=result["result_resume_id"], user=user).exists()


def test_another_users_run_and_a_missing_run_cannot_be_deleted(api, user, resume, model):
    run_id, _ = _paused(api, user, resume, model)
    other = get_user_model().objects.create_user(email="o2@example.com", name="Other", password="sup3rSecret!")
    other_api = APIClient()
    other_api.force_authenticate(user=other)
    assert other_api.delete(f"{URL}/{run_id}").status_code == 404
    assert api.delete(f"{URL}/{uuid.uuid4()}").status_code == 404
    assert APIClient().delete(f"{URL}/{run_id}").status_code == 401
    assert TailorRun.objects.filter(pk=run_id).exists() and _checkpoint_rows(run_id) > 0


@pytest.mark.parametrize("demo_mode", [False, True])
def test_a_signed_out_detail_read_is_401(settings, demo_mode):
    # deploy/smoke.sh relies on this answer to prove the tailoring routes are mounted (an unknown /api/ai/ path is 404).
    settings.DEMO_MODE = demo_mode
    assert APIClient().get(f"{URL}/{uuid.UUID(int=0)}").status_code == 401


def test_a_run_with_a_live_lease_is_not_deleted(api, user, resume, model):
    run_id, _ = _paused(api, user, resume, model)
    TailorRun.objects.filter(pk=run_id).update(lease_until=timezone.now() + timedelta(seconds=60),
                                                    lease_token=uuid.uuid4())
    response = api.delete(f"{URL}/{run_id}")
    assert response.status_code == 409
    assert response.json() == {"code": "run_busy", "detail": SAME_RUN_BUSY}
    assert TailorRun.objects.filter(pk=run_id).exists() and _checkpoint_rows(run_id) > 0
    # An expired lease is a dead worker's: the run can go.
    TailorRun.objects.filter(pk=run_id).update(lease_until=timezone.now() - timedelta(seconds=1))
    assert api.delete(f"{URL}/{run_id}").status_code == 204


def test_deleting_a_run_frees_a_guests_storage(guest, guest_setup, model):
    client, resume = guest_setup
    model.script += [_select(guest), _gaps("terraform")]
    BankEntry.objects.bulk_create(entries_from_resume(resume))
    before = guest_storage_bytes(guest.pk)
    run_id = _events(_start(client, resume))[0][1]["run_id"]
    assert guest_storage_bytes(guest.pk) > before + len(POSTING)
    assert client.delete(f"{URL}/{run_id}").status_code == 204
    assert guest_storage_bytes(guest.pk) == before


def test_deleting_a_run_has_the_writes_throttle_and_reading_one_has_none(api, user, resume, model, monkeypatch):
    """R50: a delete is a write (the per-user `writes` scope bank and resume CRUD use), not an AI request: its own
    copy when throttled, and `tailor-continue` doesn't count it."""
    cache.clear()
    monkeypatch.setattr(SimpleRateThrottle, "THROTTLE_RATES",
                        {"ai-burst": "10/hour", "tailor-continue": "1/hour", "writes": "2/hour"})
    run_id, _ = _paused(api, user, resume, model)
    for _ in range(5):
        assert api.get(f"{URL}/{run_id}").status_code == 200  # GET is never throttled
    for _ in range(2):  # past tailor-continue's 1/hour: that scope doesn't apply
        assert api.delete(f"{URL}/{uuid.uuid4()}").status_code == 404
    refused = api.delete(f"{URL}/{run_id}")
    assert refused.status_code == 429
    assert refused.json() == {"code": "rate_limited", "detail": "Too many changes in a short time. Try again in a minute."}
    assert int(refused["Retry-After"]) > 0
    assert TailorRun.objects.filter(pk=run_id).exists()
    cache.clear()


def test_the_run_detail_says_whether_a_stream_still_holds_the_run(api, user, resume, model):
    """R48: `live` is true only while a lease is held and unexpired (a worker is still running a step)."""
    run_id, _ = _paused(api, user, resume, model)
    assert api.get(f"{URL}/{run_id}").json()["live"] is False  # released: no lease
    TailorRun.objects.filter(pk=run_id).update(status="running", lease_token=uuid.uuid4(),
                                                    lease_until=timezone.now() + timedelta(seconds=60))
    body = api.get(f"{URL}/{run_id}").json()
    assert (body["status"], body["live"]) == ("running", True)
    TailorRun.objects.filter(pk=run_id).update(lease_until=timezone.now() - timedelta(seconds=1))
    assert api.get(f"{URL}/{run_id}").json()["live"] is False  # a dead worker's lease: continue can take it


# --- PR #82 review: the conflicts an answer fixed reach the result ------------------------------------------

def _conflict_pause(client, owner, resume, model):
    """A run whose first fact-check flags its one bullet as a conflict and asks about it: paused on that question."""
    conflict = _sonnet({"findings": [{"ref": "", "claim": "Built billing APIs in Python.", "problem": "conflict",
                                      "entry_id": "", "question": "Which language were the billing APIs in?"}]})
    model.script += [_select(owner), _gaps(), _rewrite(owner), conflict]
    events = _events(_start(client, resume))
    assert _names(events)[-1] == "questions"
    (question,) = events[-1][1]["questions"]
    assert question["kind"] == "conflict"
    return events[0][1]["run_id"], question


def test_an_answered_conflict_question_is_listed_as_fixed_in_the_result(api, user, resume, model):
    run_id, question = _conflict_pause(api, user, resume, model)
    model.script += [_rewrite(user), FACT_OK, SCORE_OK]
    events = _events(_answers(api, run_id, [{"question_id": question["id"], "has_experience": True,
                                             "text": "They were in Python and some Go."}]))
    assert _names(events)[-1] == "result"
    result = events[-1][1]["result"]
    assert result["findings"] == []  # the final fact-check found nothing
    assert result["fixed"] == [{"claim": "Built billing APIs in Python.",
                                "question": "Which language were the billing APIs in?",
                                "question_id": question["id"], "topic": question["topic"]}]
    assert api.get(f"{URL}/{run_id}").json()["result"]["fixed"] == result["fixed"]


def test_a_declined_conflict_question_is_not_listed_as_fixed(api, user, resume, model):
    run_id, question = _conflict_pause(api, user, resume, model)
    model.script += [_rewrite(user), FACT_OK, SCORE_OK]
    events = _events(_answers(api, run_id, [{"question_id": question["id"], "has_experience": False, "text": ""}]))
    assert _names(events)[-1] == "result"
    assert events[-1][1]["result"]["fixed"] == []


def test_a_result_saved_before_fixed_existed_reads_with_none(api, user, resume, model):
    model.script += [_select(user), _gaps(), _rewrite(user), FACT_OK, SCORE_OK]
    run_id = _events(_start(api, resume))[0][1]["run_id"]
    run = TailorRun.objects.get(pk=run_id)
    run.result.pop("fixed")
    run.save(update_fields=["result"])
    assert api.get(f"{URL}/{run_id}").json()["result"]["fixed"] == []


def test_answers_already_saved_are_a_field_error_and_continue_resumes_with_them(guest, guest_setup, model, settings):
    """PR #82 review: answers saved by a request that was then refused are kept. Sending different ones is a field
    error under `answers` (no `detail`); continue resumes the run with the saved answers."""
    client, resume = guest_setup
    run_id, (question,) = _paused(client, guest, resume, model)
    _spend(guest, _cap() - stretch.smallest_micros(_graph_state(run_id)))
    saved = [{"question_id": question["id"], "has_experience": True, "text": "Two years of Terraform."}]
    assert _answers(client, run_id, saved).status_code == 429
    settings.AI_VISITOR_BUDGET_USD = Decimal("100")  # room again

    response = _answers(client, run_id, [{**saved[0], "text": "Three years of Terraform."}])
    assert response.status_code == 400
    body = response.json()
    assert "detail" not in body
    # A plain string here (raised outside the serializer); the serializer's own errors come as lists.
    assert body["answers"] == runs.ANSWERS_SAVED and question["id"] not in body["answers"]

    model.script += [_rewrite(guest), FACT_OK, SCORE_OK]
    events = _events(_continue(client, run_id))
    assert _steps(events) == ["ask", "rewrite", "fact_check", "score", "finish"] and _names(events)[-1] == "result"
    assert BankEntry.objects.get(user=guest, kind="fact", source="answer").detail == "Two years of Terraform."
