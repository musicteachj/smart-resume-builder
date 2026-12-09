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
    assert len(r.json()[0]["title"]) == 120


def test_patch_self_parent_is_refused(auth_client, user, make_entry):
    role = make_entry(user)
    fact = make_entry(user, kind="fact", title="f", parent=role)
    r = auth_client.patch(f"{ENTRIES}/{fact.id}", {"parent": str(fact.id)}, format="json")
    assert r.status_code == 400


def test_patch_cannot_create_a_cycle(auth_client, user, make_entry):
    a = make_entry(user, title="a")
    b = make_entry(user, kind="fact", title="b", parent=a)
    # a becomes a fact under its own child b: a parent must never be a fact.
    r = auth_client.patch(f"{ENTRIES}/{a.id}", {"kind": "fact", "parent": str(b.id)}, format="json")
    assert r.status_code == 400
    # a cannot become a fact while b is attached to it.
    assert auth_client.patch(f"{ENTRIES}/{a.id}", {"kind": "fact"}, format="json").status_code == 400
    # b cannot be made a parent while it is a fact.
    c = make_entry(user, kind="fact", title="c")
    assert auth_client.patch(f"{ENTRIES}/{c.id}", {"parent": str(b.id)}, format="json").status_code == 400
    a.refresh_from_db()
    assert a.kind == "role" and a.parent_id is None


def test_patch_locks_the_user_row(auth_client, user, make_entry):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    e = make_entry(user)
    with CaptureQueriesContext(connection) as ctx:
        assert auth_client.patch(f"{ENTRIES}/{e.id}", {"title": "y"}, format="json").status_code == 200
    assert any("FOR UPDATE" in q["sql"] for q in ctx.captured_queries)


def test_guest_delete_is_never_blocked_by_the_cap(guest, guest_client, make_entry, monkeypatch):
    e = make_entry(guest)

    def refuse(*a, **k):
        raise AssertionError("delete must not call check_guest_write")

    monkeypatch.setattr("apps.bank.views.check_guest_write", refuse)
    assert guest_client.delete(f"{ENTRIES}/{e.id}").status_code == 204


def test_title_and_organization_match_resume_limits(auth_client):
    ok = {"kind": "role", "title": "t" * 120, "organization": "o" * 120}
    assert auth_client.post(ENTRIES, ok, format="json").status_code == 201
    for field in ("title", "organization"):
        body = {"kind": "role", "title": "x", field: "z" * 121}
        assert auth_client.post(ENTRIES, body, format="json").status_code == 400, field


def test_patch_role_into_fact_under_itself_is_refused(auth_client, user, make_entry):
    role = make_entry(user)
    r = auth_client.patch(f"{ENTRIES}/{role.id}", {"kind": "fact", "parent": str(role.id)}, format="json")
    assert r.status_code == 400
    role.refresh_from_db()
    assert role.kind == "role" and role.parent_id is None


def test_patch_role_with_fact_child_into_fact_is_refused(auth_client, user, make_entry):
    role = make_entry(user)
    make_entry(user, kind="fact", title="f", parent=role)
    r = auth_client.patch(f"{ENTRIES}/{role.id}", {"kind": "fact"}, format="json")
    assert r.status_code == 400
    role.refresh_from_db()
    assert role.kind == "role"


def test_create_validates_the_parent_after_locking_the_user_row(auth_client, user, make_entry):
    """Fix E3: the parent is looked up (and its rules checked) only once the user row is locked, as in `update`, so a
    concurrent edit can't turn the parent into a fact between the check and the save."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    role = make_entry(user)
    with CaptureQueriesContext(connection) as ctx:
        r = auth_client.post(ENTRIES, {"kind": "fact", "title": "f", "parent": str(role.id)}, format="json")
    assert r.status_code == 201
    sqls = [q["sql"] for q in ctx.captured_queries]
    lock = next(i for i, sql in enumerate(sqls) if "FOR UPDATE" in sql and "accounts_user" in sql)
    lookups = [i for i, sql in enumerate(sqls)
               if 'FROM "bank_bankentry"' in sql and role.id.hex in sql.replace("-", "")]
    assert lookups and lock < min(lookups), sqls


def test_delete_takes_the_user_row_lock_and_works_over_the_storage_cap(guest, guest_client, make_entry, settings):
    """Round 2, M4: a delete takes the same user-row lock as create and update (so a parent can't vanish between a
    create's check and its save), and a guest over the storage cap can still delete."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    e = make_entry(guest, detail="d" * 900)
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = 1
    with CaptureQueriesContext(connection) as ctx:
        assert guest_client.delete(f"{ENTRIES}/{e.id}").status_code == 204
    sqls = [q["sql"] for q in ctx.captured_queries]
    lock = next(i for i, sql in enumerate(sqls) if "FOR UPDATE" in sql and "accounts_user" in sql)
    delete = next(i for i, sql in enumerate(sqls) if sql.startswith('DELETE FROM "bank_bankentry"'))
    assert lock < delete
    assert not BankEntry.objects.filter(pk=e.pk).exists()
