from unittest import mock

import pytest
from rest_framework.test import APIClient

from apps.bank.models import BankEntry
from apps.demo.sample import SAMPLE_CONTENT, SAMPLE_TITLE
from apps.resumes.models import Resume

ENTRIES = "/api/bank/entries"
FILL = "/api/bank/fill-from-resume"
REPLACE = "/api/bank/replace-from-resume"


@pytest.fixture
def sample_resume(user):
    return Resume.objects.create(user=user, title=SAMPLE_TITLE, content=SAMPLE_CONTENT)


def test_requires_auth(db):
    assert APIClient().get(ENTRIES).status_code == 401


def test_entries_are_owner_scoped(auth_client, other_user, make_entry):
    theirs = make_entry(other_user)
    assert auth_client.get(f"{ENTRIES}/{theirs.id}").status_code == 404
    assert auth_client.patch(f"{ENTRIES}/{theirs.id}", {"title": "x"}, format="json").status_code == 404
    assert auth_client.delete(f"{ENTRIES}/{theirs.id}").status_code == 404
    assert auth_client.get(ENTRIES).json() == []


def test_create_and_list_order(auth_client):
    for kind, title in [("skill", "Go"), ("role", "A"), ("fact", "F"), ("project", "P"), ("education", "E"), ("role", "B")]:
        assert auth_client.post(ENTRIES, {"kind": kind, "title": title}, format="json").status_code == 201
    rows = auth_client.get(ENTRIES).json()
    assert [r["title"] for r in rows] == ["A", "B", "P", "E", "Go", "F"]
    assert rows[0]["source"] == "edited"


def test_no_put(auth_client, user, make_entry):
    e = make_entry(user)
    assert auth_client.put(f"{ENTRIES}/{e.id}", {"kind": "role", "title": "x"}, format="json").status_code == 405


def test_validation_limits(auth_client):
    bad = [
        {"kind": "role", "title": "x", "bullets": ["a"] * 13},
        {"kind": "role", "title": "x", "bullets": ["a" * 501]},
        {"kind": "role", "title": "x", "start_date": "2020-13"},
        {"kind": "role", "title": "x", "tags": ["t"] * 21},
        {"kind": "role", "title": "x", "detail": "d" * 1001},
        {"kind": "nope", "title": "x"},
        {"kind": "role", "title": ""},
    ]
    for body in bad:
        assert auth_client.post(ENTRIES, body, format="json").status_code == 400, body
    ok = {"kind": "role", "title": "x", "bullets": ["a" * 500] * 12, "start_date": "2020-01"}
    assert auth_client.post(ENTRIES, ok, format="json").status_code == 201


def test_parent_rules(auth_client, user, other_user, make_entry):
    role = make_entry(user)
    fact = make_entry(user, kind="fact", title="f", parent=role)
    theirs = make_entry(other_user)
    ok = auth_client.post(ENTRIES, {"kind": "fact", "title": "f2", "parent": str(role.id)}, format="json")
    assert ok.status_code == 201 and ok.json()["parent"] == str(role.id)
    # Only facts have parents.
    r = auth_client.post(ENTRIES, {"kind": "role", "title": "r", "parent": str(role.id)}, format="json")
    assert r.status_code == 400 and "parent" in r.json()
    # Parent cannot be a fact or another user's entry.
    assert auth_client.post(ENTRIES, {"kind": "fact", "title": "f", "parent": str(fact.id)}, format="json").status_code == 400
    assert auth_client.post(ENTRIES, {"kind": "fact", "title": "f", "parent": str(theirs.id)}, format="json").status_code == 400
    # Changing a child's kind away from fact while it has a parent is refused.
    assert auth_client.patch(f"{ENTRIES}/{fact.id}", {"kind": "skill"}, format="json").status_code == 400


def test_deleting_parent_cascades_facts(auth_client, user, make_entry):
    role = make_entry(user)
    make_entry(user, kind="fact", title="f", parent=role)
    assert auth_client.delete(f"{ENTRIES}/{role.id}").status_code == 204
    assert BankEntry.objects.filter(user=user).count() == 0


def test_bank_entry_cap(auth_client, user, settings, make_entry):
    settings.BANK_MAX_ENTRIES = 3
    for i in range(3):
        make_entry(user, title=str(i))
    r = auth_client.post(ENTRIES, {"kind": "role", "title": "x"}, format="json")
    assert r.status_code == 400
    assert r.json()["code"] == "bank_full" and r.json()["detail"]


def test_fill_and_replace_truncate_at_cap(auth_client, user, settings, sample_resume, make_entry):
    settings.BANK_MAX_ENTRIES = 5
    r = auth_client.post(FILL, {"resume_id": str(sample_resume.id)}, format="json")
    assert r.status_code == 201 and len(r.json()) == 5
    r = auth_client.post(REPLACE, {"resume_id": str(sample_resume.id)}, format="json")
    assert r.status_code == 201 and len(r.json()) == 5
    assert BankEntry.objects.filter(user=user).count() == 5


def test_fill_from_resume_copies_without_ai(auth_client, user, sample_resume):
    with mock.patch("apps.ai.service._call") as call:
        r = auth_client.post(FILL, {"resume_id": str(sample_resume.id)}, format="json")
    call.assert_not_called()
    assert r.status_code == 201
    roles = [e for e in r.json() if e["kind"] == "role"]
    assert len(roles) == len(SAMPLE_CONTENT["workExperience"])
    assert roles[0]["bullets"] == SAMPLE_CONTENT["workExperience"][0]["bullets"]
    assert all(e["source"] == "resume" for e in r.json())
    assert BankEntry.objects.filter(user=user, source_resume=sample_resume).count() == len(r.json())
    listed = auth_client.get(ENTRIES).json()
    assert [e["id"] for e in listed] == [e["id"] for e in r.json()]


def test_fill_refuses_non_empty_bank(auth_client, user, sample_resume, make_entry):
    make_entry(user)
    r = auth_client.post(FILL, {"resume_id": str(sample_resume.id)}, format="json")
    assert r.status_code == 409 and r.json()["code"] == "bank_not_empty"
    assert BankEntry.objects.filter(user=user).count() == 1


def test_fill_other_users_resume_is_rejected(auth_client, other_user):
    theirs = Resume.objects.create(user=other_user, title="t", content=SAMPLE_CONTENT)
    assert auth_client.post(FILL, {"resume_id": str(theirs.id)}, format="json").status_code in (400, 404)
    assert auth_client.post(REPLACE, {"resume_id": str(theirs.id)}, format="json").status_code in (400, 404)


def test_replace_deletes_then_fills(auth_client, user, sample_resume, make_entry):
    old = make_entry(user, title="old")
    r = auth_client.post(REPLACE, {"resume_id": str(sample_resume.id)}, format="json")
    assert r.status_code == 201
    assert not BankEntry.objects.filter(pk=old.pk).exists()
    assert BankEntry.objects.filter(user=user).count() == len(r.json())


def test_patch_marks_edited(auth_client, user, sample_resume):
    r = auth_client.post(FILL, {"resume_id": str(sample_resume.id)}, format="json").json()
    p = auth_client.patch(f"{ENTRIES}/{r[0]['id']}", {"title": "New"}, format="json")
    assert p.status_code == 200
    assert p.json()["source"] == "edited" and p.json()["title"] == "New"
    assert p.json()["source_resume"] == str(sample_resume.id)


def test_entries_cascade_with_user(user, make_entry):
    make_entry(user)
    user.delete()
    assert BankEntry.objects.count() == 0


def test_deleting_resume_keeps_entries(auth_client, user, sample_resume):
    auth_client.post(FILL, {"resume_id": str(sample_resume.id)}, format="json")
    sample_resume.delete()
    assert BankEntry.objects.filter(user=user, source_resume=None).exists()


def test_guest_writes_are_guarded(guest, guest_client, monkeypatch):
    called = []
    monkeypatch.setattr("apps.bank.views.check_guest_write", lambda u, **k: called.append(u))
    guest_client.post(ENTRIES, {"kind": "role", "title": "x"}, format="json")
    assert called


def test_fill_clamps_long_education_title(auth_client, user):
    content = {"education": [{"school": "S" * 120, "degree": "D" * 120, "field": "F" * 120, "graduationDate": "2017-05"}]}
    resume = Resume.objects.create(user=user, title="T" * 100, content=content)
    r = auth_client.post(FILL, {"resume_id": str(resume.id)}, format="json")
    assert r.status_code == 201
    assert len(r.json()[0]["title"]) == 200
