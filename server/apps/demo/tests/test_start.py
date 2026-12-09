import logging
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.demo.messages import START_REFUSALS
from apps.demo.sample import SAMPLE_CONTENT, SAMPLE_TITLE
from apps.demo.turnstile import Verdict
from apps.resumes.models import Resume

User = get_user_model()
START = "/api/demo/start"
BODY = {"turnstile_token": "t"}


@pytest.fixture(autouse=True)
def _demo_on(settings):
    settings.DEMO_MODE = True
    settings.TURNSTILE_SITE_KEY = "1x00000000000000000000AA"
    settings.TURNSTILE_SECRET_KEY = "1x0000000000000000000000000000000AA"


@pytest.fixture
def client():
    return APIClient()


def _verdict(monkeypatch, verdict):
    calls = []

    def fake(token, remote_ip):
        calls.append((token, remote_ip))
        return verdict

    monkeypatch.setattr("apps.demo.views.turnstile.verify", fake)
    return calls


def test_start_is_404_outside_demo_mode(client, settings, monkeypatch):
    settings.DEMO_MODE = False
    calls = _verdict(monkeypatch, Verdict.PASSED)
    assert client.post(START, BODY, format="json").status_code == 404
    assert calls == []
    assert not User.objects.filter(is_guest=True).exists()


def test_start_creates_a_guest_with_the_sample_resume(client, monkeypatch):
    calls = _verdict(monkeypatch, Verdict.PASSED)
    res = client.post(START, {"turnstile_token": "t"}, format="json")
    assert res.status_code == 201
    assert calls == [("t", "127.0.0.1")]
    guest = User.objects.get(pk=res.json()["user"]["id"])
    assert guest.is_guest and guest.email.endswith("@demo.invalid") and not guest.has_usable_password()
    assert res.json()["user"]["is_guest"] is True
    assert res.json()["access"]
    resume = Resume.objects.get(pk=res.json()["resume_id"], user=guest)
    assert (resume.title, resume.content) == (SAMPLE_TITLE, SAMPLE_CONTENT)
    assert resume.template == "classic"
    assert abs(int(res.cookies["refresh_token"]["max-age"]) - 86_400) <= 5
    exp = RefreshToken(res.cookies["refresh_token"].value)["exp"]
    assert exp <= guest.guest_expires_at.timestamp() + 1
    outstanding = OutstandingToken.objects.get(user=guest)
    assert outstanding.expires_at <= guest.guest_expires_at + timedelta(seconds=1)
    assert res.cookies["refresh_token"]["httponly"]


def test_start_gives_the_guest_the_configured_lifetime(client, settings, monkeypatch):
    settings.DEMO_GUEST_TTL_HOURS = 2
    _verdict(monkeypatch, Verdict.PASSED)
    res = client.post(START, BODY, format="json")
    guest = User.objects.get(pk=res.json()["user"]["id"])
    assert abs((guest.guest_expires_at - timezone.now()).total_seconds() - 7200) < 10
    assert abs(int(res.cookies["refresh_token"]["max-age"]) - 7200) <= 5


def test_the_access_token_works(client, monkeypatch):
    _verdict(monkeypatch, Verdict.PASSED)
    access = client.post(START, BODY, format="json").json()["access"]
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    me = client.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["is_guest"] is True


def test_start_logs_the_guest_id_but_never_the_ip_or_token(client, monkeypatch, caplog):
    _verdict(monkeypatch, Verdict.PASSED)
    with caplog.at_level(logging.INFO):
        res = client.post(START, {"turnstile_token": "secret-token-value"}, format="json")
    guest_id = res.json()["user"]["id"]
    assert str(guest_id) in caplog.text
    assert "secret-token-value" not in caplog.text
    assert "127.0.0.1" not in caplog.text


def test_start_rejects_a_missing_or_oversized_token(client, monkeypatch):
    calls = _verdict(monkeypatch, Verdict.PASSED)
    assert client.post(START, {}, format="json").status_code == 400
    assert client.post(START, {"turnstile_token": ""}, format="json").status_code == 400
    assert client.post(START, {"turnstile_token": "x" * 2049}, format="json").status_code == 400
    assert calls == []


def test_start_when_the_bot_check_fails(client, monkeypatch):
    _verdict(monkeypatch, Verdict.FAILED)
    res = client.post(START, BODY, format="json")
    assert res.status_code == 403
    assert res.json() == {"detail": START_REFUSALS["bot_check_failed"][1], "code": "bot_check_failed"}
    assert res.json()["detail"] == (
        "We couldn't confirm you're a person. Please try the check again."
    )
    assert not User.objects.filter(is_guest=True).exists()
    assert not Resume.objects.exists()
    assert "refresh_token" not in res.cookies


def test_start_when_the_bot_check_is_unavailable(client, monkeypatch):
    _verdict(monkeypatch, Verdict.UNAVAILABLE)
    res = client.post(START, BODY, format="json")
    assert res.status_code == 503
    assert res.json()["code"] == "bot_check_unavailable"
    assert res.json()["detail"] == (
        "The bot check isn't available right now, so new demos can't start. "
        "The screenshots on this page show what the app does."
    )
    assert not User.objects.filter(is_guest=True).exists()


def test_start_when_the_demo_is_full(client, settings, guest, monkeypatch):
    settings.DEMO_MAX_LIVE_GUESTS = 1
    calls = _verdict(monkeypatch, Verdict.PASSED)
    res = client.post(START, BODY, format="json")
    assert res.status_code == 503
    assert res.json()["code"] == "demo_full"
    assert res.json()["detail"] == (
        "The demo is full right now. The screenshots on this page show what the app does. "
        "Please check back later."
    )
    assert calls == []
    assert User.objects.filter(is_guest=True).count() == 1


def test_expired_guests_do_not_count_toward_the_cap(client, settings, make_guest, monkeypatch):
    settings.DEMO_MAX_LIVE_GUESTS = 1
    make_guest(expires=timezone.now() - timedelta(hours=1))
    _verdict(monkeypatch, Verdict.PASSED)
    assert client.post(START, BODY, format="json").status_code == 201


def test_start_is_limited_per_ip(client, monkeypatch):
    monkeypatch.setattr(
        SimpleRateThrottle,
        "THROTTLE_RATES",
        {"demo-start-hour": "2/hour", "demo-start-day": None},
    )
    cache.clear()
    _verdict(monkeypatch, Verdict.PASSED)
    assert client.post(START, BODY, format="json").status_code == 201
    assert client.post(START, BODY, format="json").status_code == 201
    res = client.post(START, BODY, format="json")
    assert res.status_code == 429
    assert res.json()["code"] == "demo_rate_limited"
    assert res.json()["detail"] == (
        "A lot of demos have started from your network recently. Please try again later. "
        "The screenshots on this page show what the app does."
    )
    assert int(res["Retry-After"]) > 0
    assert User.objects.filter(is_guest=True).count() == 2


def test_the_day_limit_applies_too_and_other_ips_are_separate(client, monkeypatch):
    monkeypatch.setattr(
        SimpleRateThrottle,
        "THROTTLE_RATES",
        {"demo-start-hour": None, "demo-start-day": "1/day"},
    )
    cache.clear()
    _verdict(monkeypatch, Verdict.PASSED)
    assert client.post(START, BODY, format="json").status_code == 201
    assert client.post(START, BODY, format="json").status_code == 429
    elsewhere = client.post(START, BODY, format="json", REMOTE_ADDR="203.0.113.9")
    assert elsewhere.status_code == 201


def _rates(monkeypatch, hour, day):
    monkeypatch.setattr(SimpleRateThrottle, "THROTTLE_RATES", {"demo-start-hour": hour, "demo-start-day": day})
    cache.clear()


def test_three_successful_starts_a_day_then_a_fourth_is_refused_before_the_bot_check(client, monkeypatch):
    _rates(monkeypatch, None, "3/day")
    calls = _verdict(monkeypatch, Verdict.PASSED)
    for _ in range(3):
        assert client.post(START, BODY, format="json").status_code == 201
    res = client.post(START, BODY, format="json")
    assert res.status_code == 429
    assert res.json() == {"detail": START_REFUSALS["demo_rate_limited"][1], "code": "demo_rate_limited"}
    assert int(res["Retry-After"]) > 0
    assert len(calls) == 3  # refused before Turnstile was asked
    assert User.objects.filter(is_guest=True).count() == 3


def test_refused_starts_do_not_use_a_daily_start(client, settings, monkeypatch):
    _rates(monkeypatch, None, "1/day")
    for verdict in (Verdict.FAILED, Verdict.UNAVAILABLE, Verdict.FAILED):
        _verdict(monkeypatch, verdict)
        assert client.post(START, BODY, format="json").status_code in (403, 503)
    assert client.post(START, {}, format="json").status_code == 400
    settings.DEMO_MAX_LIVE_GUESTS = 0
    assert client.post(START, BODY, format="json").json()["code"] == "demo_full"
    settings.DEMO_MAX_LIVE_GUESTS = 100
    _verdict(monkeypatch, Verdict.PASSED)
    assert client.post(START, BODY, format="json").status_code == 201  # the one start of the day is still there
    assert client.post(START, BODY, format="json").json()["code"] == "demo_rate_limited"


def test_the_hourly_limit_still_counts_every_attempt(client, monkeypatch):
    _rates(monkeypatch, "2/hour", "3/day")
    _verdict(monkeypatch, Verdict.FAILED)
    assert client.post(START, BODY, format="json").status_code == 403
    assert client.post(START, BODY, format="json").status_code == 403
    calls = _verdict(monkeypatch, Verdict.PASSED)
    res = client.post(START, BODY, format="json")
    assert (res.status_code, res.json()["code"]) == (429, "demo_rate_limited")
    assert calls == [] and not User.objects.filter(is_guest=True).exists()


def _day_history(remote_addr="127.0.0.1"):
    from rest_framework.request import Request
    from rest_framework.test import APIRequestFactory

    from apps.demo.throttles import DemoStartDayThrottle

    throttle = DemoStartDayThrottle()
    request = Request(APIRequestFactory().post(START, REMOTE_ADDR=remote_addr))
    return throttle, throttle.get_cache_key(request, None)


@pytest.mark.django_db(transaction=True)
def test_a_parallel_burst_at_two_starts_admits_exactly_one_more(monkeypatch):
    """Every request passes the pre-filter (2 < 3) and waits in a slow bot check together; the check under the lock in
    the guest's transaction lets exactly one of them through."""
    import threading
    import time

    from django.db import connection

    _rates(monkeypatch, None, "3/day")
    throttle, key = _day_history()
    earlier = throttle.timer() - 60
    cache.set(key, [earlier, earlier - 1], 86400)
    barrier = threading.Barrier(5)

    def slow_verify(token, remote_ip):
        barrier.wait(timeout=10)  # all five are past the pre-filter before any records
        time.sleep(0.2)
        return Verdict.PASSED

    monkeypatch.setattr("apps.demo.views.turnstile.verify", slow_verify)
    answers, errors = [], []

    def start():
        try:
            res = APIClient().post(START, BODY, format="json")
            answers.append((res.status_code, res.json()["code"] if res.status_code != 201 else None))
        except Exception as exc:  # surfaced below
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=start) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors == []
    assert sorted(answers, key=str) == sorted([(201, None)] + [(429, "demo_rate_limited")] * 4, key=str)
    assert User.objects.filter(is_guest=True).count() == 1
    assert len(cache.get(key)) == 3


@pytest.mark.django_db(transaction=True)
def test_a_start_recorded_as_its_history_row_expires_survives_a_concurrent_read(monkeypatch):
    """A pre-filter read that finds the network's history row expired deletes it by key. The claim writes a new row
    (delete, then set), so that delete, waiting on the old row, finds it gone at commit and leaves the record alone."""
    import threading
    import time
    from datetime import timedelta as delta

    from django.core.cache.backends import db as db_cache
    from django.db import connection, transaction
    from rest_framework.request import Request
    from rest_framework.test import APIRequestFactory

    from apps.demo.throttles import DemoStartDayThrottle

    _rates(monkeypatch, None, "3/day")
    throttle, key = _day_history()
    cache.set(key, [throttle.timer() - 60], 86400)
    real_now = db_cache.tz_now
    # The reading thread's clock is past the row's expiry; the claiming thread's is not.
    def shifted_now():
        return real_now() + (delta(days=2) if threading.current_thread().name == "reader" else delta())

    monkeypatch.setattr(db_cache, "tz_now", shifted_now)
    claimed, errors = threading.Event(), []

    def reader():
        try:
            assert claimed.wait(timeout=10)
            cache.get(key)  # sees the old row expired; its delete waits on the claim's transaction
        except Exception as exc:  # surfaced below
            errors.append(exc)
        finally:
            connection.close()

    reading = threading.Thread(target=reader, name="reader")
    reading.start()
    try:
        with transaction.atomic():
            request = Request(APIRequestFactory().post(START, REMOTE_ADDR="127.0.0.1"))
            assert DemoStartDayThrottle().claim(request) is None
            claimed.set()
            time.sleep(0.3)  # the reader is now blocked on the row this transaction deleted
    finally:
        reading.join(timeout=20)
    assert errors == []
    assert len(cache.get(key)) == 2  # the earlier start and this one


def test_a_failure_after_the_guest_is_created_records_no_start(client, monkeypatch):
    _rates(monkeypatch, None, "1/day")
    _verdict(monkeypatch, Verdict.PASSED)
    monkeypatch.setattr("apps.demo.views.issue_refresh", lambda guest: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        client.post(START, BODY, format="json")
    _throttle, key = _day_history()
    assert cache.get(key, []) == []
    assert not User.objects.filter(is_guest=True).exists()
    monkeypatch.undo()
    _rates(monkeypatch, None, "1/day")
    _verdict(monkeypatch, Verdict.PASSED)
    assert client.post(START, BODY, format="json").status_code == 201  # the day's one start was not used up


def test_a_start_refused_by_the_check_under_the_lock_creates_no_guest(client, monkeypatch):
    """Another start from the network completes while this one is in the bot check: the pre-filter passed, the
    re-check in the guest's transaction refuses, and nothing is created."""
    _rates(monkeypatch, None, "1/day")
    throttle, key = _day_history()

    def verify_while_another_start_lands(token, remote_ip):
        cache.set(key, [throttle.timer()], 86400)
        return Verdict.PASSED

    monkeypatch.setattr("apps.demo.views.turnstile.verify", verify_while_another_start_lands)
    res = client.post(START, BODY, format="json")
    assert res.status_code == 429
    assert res.json() == {"detail": START_REFUSALS["demo_rate_limited"][1], "code": "demo_rate_limited"}
    assert int(res["Retry-After"]) > 0
    assert not User.objects.filter(is_guest=True).exists() and not Resume.objects.exists()
    assert len(cache.get(key)) == 1


def test_throttle_rates_are_configured_from_settings(settings):
    from rest_framework.settings import api_settings

    rates = api_settings.DEFAULT_THROTTLE_RATES
    assert rates["demo-start-hour"] == f"{settings.DEMO_STARTS_PER_HOUR}/hour"
    assert rates["demo-start-day"] == f"{settings.DEMO_STARTS_PER_DAY}/day"


def test_a_stale_bearer_does_not_block_a_start(client, monkeypatch):
    _verdict(monkeypatch, Verdict.PASSED)
    client.credentials(HTTP_AUTHORIZATION="Bearer not-a-token")
    assert client.post(START, BODY, format="json").status_code == 201


def test_start_answers_503_not_500_when_the_reply_is_garbled(client, settings, monkeypatch):
    import http.client
    from unittest.mock import Mock

    settings.TURNSTILE_SECRET_KEY = "0x-real-secret"
    monkeypatch.setattr("urllib.request.urlopen", Mock(side_effect=http.client.IncompleteRead(b"")))
    res = client.post(START, BODY, format="json")
    assert (res.status_code, res.json()["code"]) == (503, "bot_check_unavailable")
    assert not User.objects.filter(is_guest=True).exists()


def test_start_answers_403_not_500_for_a_malformed_object(client, settings, monkeypatch):
    import io
    import json
    from unittest.mock import Mock

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    settings.TURNSTILE_SECRET_KEY = "0x-real-secret"
    settings.ALLOWED_HOSTS = ["testserver", "resumeiq.jameslittlefield.net"]
    body = json.dumps({"success": True, "hostname": ["x"], "error-codes": [["y"]]}).encode()
    monkeypatch.setattr("urllib.request.urlopen", Mock(return_value=Reply(body)))
    res = client.post(START, BODY, format="json")
    assert (res.status_code, res.json()["code"]) == (403, "bot_check_failed")
    assert not User.objects.filter(is_guest=True).exists()


def test_the_cookie_never_outlives_the_seven_day_refresh_token(client, settings, monkeypatch):
    settings.DEMO_GUEST_TTL_HOURS = 24 * 30
    _verdict(monkeypatch, Verdict.PASSED)
    res = client.post(START, BODY, format="json")
    assert int(res.cookies["refresh_token"]["max-age"]) == 7 * 24 * 3600
    exp = RefreshToken(res.cookies["refresh_token"].value)["exp"]
    assert exp - timezone.now().timestamp() <= 7 * 24 * 3600 + 5


def test_guest_starts_with_seeded_bank(client, monkeypatch):
    from apps.bank.models import BankEntry
    from apps.demo.sample_tailoring import SAMPLE_BANK_EXTRA

    _verdict(monkeypatch, Verdict.PASSED)
    guest = User.objects.get(pk=client.post(START, BODY, format="json").json()["user"]["id"])
    entries = list(BankEntry.objects.filter(user=guest))
    assert {e.source for e in entries} == {"seed"}
    kinds = [e.kind for e in entries]
    assert kinds.count("role") == 3 and kinds.count("education") == 1 and kinds.count("skill") == len(SAMPLE_CONTENT["skills"])
    assert kinds.count("project") == 2 + sum(1 for x in SAMPLE_BANK_EXTRA if x["kind"] == "project")
    assert kinds.count("fact") == sum(1 for x in SAMPLE_BANK_EXTRA if x["kind"] == "fact") >= 2
    keys = [e.seed_key for e in entries]
    assert all(keys) and len(set(keys)) == len(keys)
    oncall = next(e for e in entries if e.seed_key == "fact-oncall")
    assert oncall.parent.seed_key == "role-brightwell"
