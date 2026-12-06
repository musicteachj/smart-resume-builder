"""Every Claude call reserves its worst case in the ledger first and settles from real usage after."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import anthropic
import httpx
import pytest
from django.db import InterfaceError, OperationalError, connection

from apps.accounts.models import User
from apps.ai import ledger, service
from apps.ai.models import AIBudgetDay, AIReservation
from apps.ai.service import (
    AIBudgetRefusedError,
    AIProviderLimitError,
    AIRefusedError,
    AIServiceError,
    AIUnavailableError,
    ats_health_check as real_ats_health_check,
    tailor_to_jd as real_tailor_to_jd,
)

from .fakes import _response, _text

pytestmark = pytest.mark.django_db

REQ = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
ATS_JSON = '{"score": 70, "issues": [], "recommendations": []}'
CREDIT_MESSAGE = (
    "Your credit balance is too low to access the Anthropic API. "
    "Please go to Plans & Billing to upgrade or purchase credits."
)


def status_error(code, message="error", body=None):
    return anthropic.APIStatusError(
        message,
        response=httpx.Response(code, request=REQ),
        body=body or {"type": "error", "error": {"type": "x", "message": message}},
    )


def test_a_call_reserves_then_settles_from_usage(fake, content):
    fake(_response(_text(ATS_JSON)))
    real_ats_health_check(content)
    r = AIReservation.objects.get()
    assert (r.feature, r.settled_how, r.actual_micros) == ("ats-check", "usage", 21_000)
    assert r.amount_micros > 21_000


@pytest.mark.parametrize("stop_reason, error", [("refusal", AIRefusedError), ("max_tokens", AIServiceError)])
def test_billed_endings_are_settled_before_raising(fake, content, stop_reason, error):
    fake(_response(_text("partial"), stop_reason=stop_reason))
    with pytest.raises(error):
        real_ats_health_check(content)
    assert AIReservation.objects.get().settled_how == "usage"


def test_unreadable_json_is_still_charged(fake, content):
    fake(_response(_text("not json")))
    with pytest.raises(AIServiceError):
        real_ats_health_check(content)
    assert AIReservation.objects.get().actual_micros == 21_000


UNBILLED = [
    (status_error(401), AIUnavailableError),
    (status_error(403), AIUnavailableError),
    (status_error(402), AIProviderLimitError),
    (
        status_error(
            400,
            "You have reached your specified workspace API usage limits. "
            "You will regain access on 2026-12-01 at 00:00 UTC.",
        ),
        AIProviderLimitError,
    ),
    (
        status_error(
            400,
            "You have reached your specified organization API usage limits. "
            "You will regain access on 2026-12-01 at 00:00 UTC.",
        ),
        AIProviderLimitError,
    ),
    (status_error(400, CREDIT_MESSAGE), AIProviderLimitError),
    (
        status_error(
            429,
            "limit",
            {"type": "error", "error": {"type": "rate_limit_error", "message": "limit",
                                        "error_code": "enforced_spend_limit_reached"}},
        ),
        AIProviderLimitError,
    ),
    (status_error(429, "Number of requests has exceeded your rate limit"), AIUnavailableError),
    (status_error(529, "Overloaded"), AIUnavailableError),
]


@pytest.mark.parametrize("exc, error", UNBILLED)
def test_known_unbilled_failures_settle_to_zero(fake, content, exc, error):
    fake(exc)
    with pytest.raises(error) as raised:
        real_ats_health_check(content)
    assert raised.value.__cause__ is exc
    r = AIReservation.objects.get()
    assert (r.settled_how, r.actual_micros) == ("unbilled", 0)


KEPT = [
    anthropic.APITimeoutError(request=REQ),
    anthropic.APIConnectionError(request=REQ),
    status_error(500),
    status_error(400, "messages: field required"),
]


@pytest.mark.parametrize("exc", KEPT)
def test_unknown_outcomes_keep_the_full_reservation(fake, content, exc):
    fake(exc)
    with pytest.raises(AIUnavailableError):
        real_ats_health_check(content)
    r = AIReservation.objects.get()
    assert (r.settled_how, r.actual_micros) == ("kept", r.amount_micros)


def test_an_input_over_its_bound_is_logged(fake, content, caplog):
    huge = SimpleNamespace(input_tokens=10**9, output_tokens=0, cache_read_input_tokens=0,
                           cache_creation_input_tokens=0, iterations=None)
    fake(_response(_text(ATS_JSON), usage=huge))
    with caplog.at_level("WARNING", logger="apps.ai.service"):
        real_ats_health_check(content)
    assert "exceeded its bound" in caplog.text


def test_budget_refusal_messages_read_sensibly():
    assert str(AIBudgetRefusedError("off")) == "Live AI is off."
    assert "daily" not in str(AIBudgetRefusedError("daily")) and AIBudgetRefusedError("daily").scope == "daily"


def test_budget_refusal_sends_nothing(fake, content, settings):
    client = fake(_response(_text(ATS_JSON)))
    settings.AI_MONTHLY_BUDGET_USD = Decimal("0")
    with pytest.raises(AIBudgetRefusedError) as refused:
        real_ats_health_check(content)
    assert refused.value.scope == "off"
    assert client.messages.calls + client.beta.messages.calls == []


@pytest.mark.parametrize("error", [OperationalError, InterfaceError])  # InterfaceError: a closed connection
def test_ledger_outage_fails_closed(fake, content, monkeypatch, error):
    client = fake(_response(_text(ATS_JSON)))
    monkeypatch.setattr(ledger, "reserve", Mock(side_effect=error("down")))
    with pytest.raises(AIUnavailableError):
        real_ats_health_check(content)
    assert client.beta.messages.calls == []


@pytest.mark.parametrize("error", [OperationalError, InterfaceError])
def test_settle_failure_still_returns_the_answer(fake, content, monkeypatch, at, error):
    at(datetime(2026, 11, 1, 12, tzinfo=UTC))
    fake(_response(_text(ATS_JSON)))
    monkeypatch.setattr(service.ledger, "settle", Mock(side_effect=error("blip")))
    assert real_ats_health_check(content)["score"] == 70
    assert AIReservation.objects.get().settled_at is None
    monkeypatch.undo()
    at(datetime(2026, 11, 1, 12, 11, tzinfo=UTC))
    assert ledger.sweep_stale(older_than=timedelta(minutes=10)) == 1


def test_guest_deleted_during_the_call_still_settles(fake, content, guest):
    fake(_response(_text(ATS_JSON)), on_call=lambda _kw: User.objects.filter(pk=guest.pk).delete())
    real_ats_health_check(content, visitor_id=guest.pk)
    assert AIBudgetDay.objects.get().settled_micros == 21_000


@pytest.mark.django_db(transaction=True)
def test_no_transaction_is_open_during_the_model_call(fake, content):
    seen = []
    fake(_response(_text(ATS_JSON)), on_call=lambda _kw: seen.append(connection.in_atomic_block))
    real_ats_health_check(content)
    assert seen == [False]


def test_the_fallback_doubles_the_reservation_and_has_its_own_max_tokens(fake, content, settings):
    client = fake(_response(_text('{"match_score": 50, "missing_keywords": [], "suggestions": []}')))
    real_tailor_to_jd(content, "Python")
    call = client.beta.messages.calls[0]
    assert call["fallbacks"] == [{"model": "claude-sonnet-5", "max_tokens": 8000}]
    assert call["betas"] == ["server-side-fallback-2026-07-01"]
    with_fallback = AIReservation.objects.get().amount_micros
    settings.AI_SERVER_SIDE_FALLBACK = False
    real_tailor_to_jd(content, "Python")
    assert len(client.messages.calls) == 1 and "fallbacks" not in client.messages.calls[0]
    single = AIReservation.objects.exclude(amount_micros=with_fallback).get().amount_micros
    # reservation_micros rounds the sum up, so an odd byte count can differ by one.
    assert 2 * single - 1 <= with_fallback <= 2 * single


# --- telemetry ----------------------------------------------------------------
# Each settled reservation also records what the call used and how it ended, so cost, latency, and
# refusal rate can be read per feature without logging any prompt or résumé text.


def test_a_settled_call_records_tokens_latency_and_how_it_ended(fake, content):
    fake(_response(_text(ATS_JSON)))
    real_ats_health_check(content)
    r = AIReservation.objects.get()
    assert (r.input_tokens, r.output_tokens, r.stop_reason) == (3_000, 1_500, "end_turn")
    assert r.latency_ms is not None and r.latency_ms >= 0


def test_a_fallback_call_sums_tokens_across_attempts(fake, content):
    usage = SimpleNamespace(
        input_tokens=0, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0,
        iterations=[
            SimpleNamespace(model="claude-sonnet-5-5", input_tokens=1_000, output_tokens=10,
                            cache_read_input_tokens=0, cache_creation_input_tokens=0),
            SimpleNamespace(model="claude-sonnet-5", input_tokens=1_000, output_tokens=500,
                            cache_read_input_tokens=200, cache_creation_input_tokens=0),
        ],
    )
    fake(_response(_text(ATS_JSON), usage=usage))
    real_ats_health_check(content)
    r = AIReservation.objects.get()
    assert (r.input_tokens, r.output_tokens) == (2_200, 510)


def test_a_refusal_records_its_stop_reason(fake, content):
    fake(_response(stop_reason="refusal", category="cyber"))
    with pytest.raises(AIRefusedError):
        real_ats_health_check(content)
    assert AIReservation.objects.get().stop_reason == "refusal"


def test_a_failed_call_records_latency_but_no_tokens(fake, content):
    fake(status_error(529, "overloaded"))
    with pytest.raises(AIUnavailableError):
        real_ats_health_check(content)
    r = AIReservation.objects.get()
    assert (r.input_tokens, r.output_tokens, r.stop_reason) == (None, None, "")
    assert r.latency_ms is not None


def test_the_call_log_line_carries_the_telemetry(fake, content, caplog):
    fake(_response(_text(ATS_JSON)))
    with caplog.at_level("INFO", logger="apps.ai.service"):
        real_ats_health_check(content)
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("AI call:"))
    assert "input_tokens=3000 output_tokens=1500 stop=end_turn latency_ms=" in line


def test_a_long_stop_reason_is_stored_whole(fake, content):
    fake(_response(_text(ATS_JSON), stop_reason="model_context_window_exceeded"))
    real_ats_health_check(content)
    assert AIReservation.objects.get().stop_reason == "model_context_window_exceeded"


def test_call_without_fallback_reserves_one_attempt(fake, settings):
    settings.AI_SERVER_SIDE_FALLBACK = True  # the per-call flag wins over the setting
    assert service._FALLBACKS.get("claude-sonnet-5-5")
    client = fake(_response(_text("{}")))
    messages = [{"role": "user", "content": "hi"}]
    service._call(
        client, model="claude-sonnet-5-5", effort="low", feature="tailor-step", visitor_id=None,
        fallback=False, max_tokens=4000, messages=messages,
    )
    assert len(client.messages.calls) == 1 and not client.beta.messages.calls
    sent = client.messages.calls[0]
    assert "betas" not in sent and "fallbacks" not in sent
    bound = service.input_token_bound(system="", messages=messages, output_config=sent["output_config"])
    one_attempt = service.reservation_micros([service.Attempt("claude-sonnet-5-5", 4000)], bound)
    assert AIReservation.objects.get().amount_micros == one_attempt
