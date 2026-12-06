"""The run layer: lease, answers into the bank, the saved result, and checkpoint cleanup. No model is called."""

import uuid
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from langgraph.graph import END, START, StateGraph
from rest_framework.exceptions import ValidationError
from typing_extensions import TypedDict

from apps.ai.models import TailorRun
from apps.ai.tailor import checkpoints, runs
from apps.bank.models import BankEntry
from apps.resumes.models import Resume

QID = "q-1"


def _content():
    return {
        "personalInfo": {"name": "Maya Chen", "email": "maya@example.com"},
        "summary": "Old summary.",
        "workExperience": [],
        "education": [{"id": "e1", "school": "State U", "degree": "BS", "field": "CS", "graduationDate": "2018-05", "gpa": ""}],
        "skills": ["Old"],
        "projects": [{"id": "p1", "name": "Side", "description": "A thing.", "technologies": ["Go"], "url": ""}],
    }


@pytest.fixture
def source(user):
    return Resume.objects.create(user=user, title="Base", template="modern", document_font="arial",
                                 section_order=["skills", "summary"], content=_content())


@pytest.fixture
def role(user):
    return BankEntry.objects.create(user=user, kind="role", title="Backend Engineer", organization="Northwind",
                                    location="Remote", start_date="2022-03", end_date="", position=0)


def _run(user, source=None, questions=None, title="Platform Engineer"):
    return TailorRun.objects.create(user=user, source_resume=source, job_title=title, job_description="x",
                                    pending_questions=questions or [])


def _q(id=QID, kind="gap", topic="Terraform", entry_id=None):
    return {"id": id, "kind": kind, "topic": topic, "entry_id": entry_id, "text": "Do you have it?"}


def _ans(id=QID, yes=True, text="Used it daily."):
    return {"question_id": id, "has_experience": yes, "text": text}


# --- answers --------------------------------------------------------------------------------------------

def test_declined_answer_saves_no_claim(user):
    run = _run(user, questions=[_q()])
    payload = runs.apply_answers(run, [_ans(yes=False, text="ignored")])
    assert payload == {"entries": [], "declined_topics": ["Terraform"]}
    assert not BankEntry.objects.filter(user=user).exists()
    run.refresh_from_db()
    assert run.pending_questions == []


def test_answer_saves_entry_with_provenance(user, role):
    run = _run(user, questions=[_q()])
    payload = runs.apply_answers(run, [_ans(text="  Used it daily.  ")])
    entry = BankEntry.objects.get(user=user, kind="fact")
    assert (entry.title, entry.detail, entry.parent_id, entry.source) == ("Terraform", "Used it daily.", None, "answer")
    assert entry.source_note == f'Answered {timezone.localdate().isoformat()} for "Platform Engineer"'
    assert entry.position == 1
    assert payload["declined_topics"] == []
    assert [e["id"] for e in payload["entries"]] == [str(role.id), str(entry.id)]


def test_number_question_attaches_to_existing_entry_only(user, role):
    questions = [_q("a", "number", "Team size", str(role.id)), _q("b", "conflict", "Gone", str(uuid.uuid4())),
                 _q("c", "gap", "Kafka", str(role.id))]
    run = _run(user, questions=questions)
    runs.apply_answers(run, [_ans("a", text="8"), _ans("b", text="x"), _ans("c", text="y")])
    parents = {e.title: e.parent_id for e in BankEntry.objects.filter(kind="fact")}
    assert parents == {"Team size": role.id, "Gone": None, "Kafka": None}


def test_unknown_question_id_is_400(user):
    run = _run(user, questions=[_q()])
    with pytest.raises(ValidationError):
        runs.apply_answers(run, [_ans("nope")])
    assert not BankEntry.objects.exists()


def test_unanswered_question_is_declined_and_empty_text_is_400(user):
    run = _run(user, questions=[_q("a", topic="A"), _q("b", topic="B")])
    with pytest.raises(ValidationError):
        runs.apply_answers(run, [_ans("a", text="ok"), _ans("b", text="   ")])
    assert not BankEntry.objects.exists()  # validated before saving anything
    with pytest.raises(ValidationError):
        runs.apply_answers(run, [_ans("a", text="x" * 501)])
    payload = runs.apply_answers(run, [_ans("a", text="ok")])
    assert payload["declined_topics"] == ["B"]
    assert BankEntry.objects.filter(kind="fact").count() == 1


def test_answers_may_pass_the_bank_cap(user, settings):
    settings.BANK_MAX_ENTRIES = 0
    run = _run(user, questions=[_q()])
    runs.apply_answers(run, [_ans()])
    assert BankEntry.objects.filter(user=user).count() == 1


# --- lease ----------------------------------------------------------------------------------------------

def test_claim_is_exclusive_until_lease_expires(user):
    run = _run(user)
    other = TailorRun.objects.get(pk=run.pk)
    assert runs.claim(run) is True
    assert run.lease_until > timezone.now() + timedelta(seconds=runs.LEASE_SECONDS - 5)
    assert runs.claim(other) is False
    TailorRun.objects.filter(pk=run.pk).update(lease_until=timezone.now() - timedelta(seconds=1))
    assert runs.claim(other) is True
    runs.release(other, "paused")
    run.refresh_from_db()
    assert (run.lease_until, run.status) == (None, "paused")
    assert runs.claim(run) is True


# --- result ---------------------------------------------------------------------------------------------

def _state(role, **kw):
    return {
        "draft": {"summary": "New summary.", "roles": [{"entry_id": str(role.id), "bullets": [
            {"text": "Built APIs.", "entry_ids": [str(role.id)]}]}],
            "skills": [{"text": "Python", "entry_ids": []}, {"text": "python", "entry_ids": []},
                       {"text": "Terraform", "entry_ids": []}]},
        "removed": [], "match_score": 81, "findings": [], **kw,
    }


def test_save_result_validates_and_creates_resume(user, source, role):
    run = _run(user, source)
    resume = runs.save_result(run, _state(role))
    assert (resume.title, resume.template, resume.document_font, resume.section_order) == (
        "Tailored: Platform Engineer", "modern", "arial", ["skills", "summary"])
    c = resume.content
    assert c["summary"] == "New summary."
    assert c["skills"] == ["Python", "Terraform"]
    assert c["personalInfo"] == source.content["personalInfo"]
    assert c["education"] == source.content["education"] and c["projects"] == source.content["projects"]
    (job,) = c["workExperience"]
    assert (job["position"], job["company"], job["location"], job["startDate"], job["endDate"], job["bullets"]) == (
        "Backend Engineer", "Northwind", "Remote", "2022-03", None, ["Built APIs."])
    assert job["id"]
    run.refresh_from_db()
    assert run.result_resume_id == resume.id
    assert run.result["match_score"] == 81 and "score_before_removal" not in run.result


def test_save_result_flags_score_before_removal(user, source, role):
    run = _run(user, source)
    runs.save_result(run, _state(role, removed=["Led 50 people"]))
    assert run.result["removed"] == ["Led 50 people"] and run.result["score_before_removal"] is True


def test_save_result_without_source_uses_empty_sections_and_clamps_title(user, source, role):
    run = _run(user, source, title="T" * 150)
    source.delete()
    run.refresh_from_db()
    resume = runs.save_result(run, _state(role))
    assert resume.content["personalInfo"] == {} and resume.content["education"] == [] == resume.content["projects"]
    assert resume.template == Resume.DEFAULT_TEMPLATE
    assert len(resume.title) == 100


def test_save_result_raises_on_invalid_content(user, source, role):
    state = _state(role)
    state["draft"]["summary"] = "x" * 1001
    with pytest.raises(ValidationError):
        runs.save_result(_run(user, source), state)
    assert Resume.objects.filter(title__startswith="Tailored").count() == 0


def test_job_title_from():
    assert runs.job_title_from("\n  \n  Senior   Engineer \nmore") == "Senior Engineer"
    assert len(runs.job_title_from("y" * 400)) == 150
    assert runs.job_title_from("  \n ") == "Job posting"


# --- checkpoint cleanup ---------------------------------------------------------------------------------

class _S(TypedDict):
    value: int


def _seed_thread(thread_id):
    builder = StateGraph(_S)
    builder.add_node("n", lambda s: {"value": s["value"] + 1})
    builder.add_edge(START, "n")
    builder.add_edge("n", END)
    config = {"configurable": {"thread_id": thread_id}}
    with checkpoints.open_saver() as saver:
        builder.compile(checkpointer=saver).invoke({"value": 1}, config)
    return builder, config


def _thread_state(builder, config):
    with checkpoints.open_saver() as saver:
        return builder.compile(checkpointer=saver).get_state(config).values


@pytest.mark.django_db(transaction=True)
def test_deleting_run_deletes_checkpoint_thread(user):
    run = _run(user)
    builder, config = _seed_thread(str(run.id))
    assert _thread_state(builder, config) == {"value": 2}
    run.delete()
    assert _thread_state(builder, config) == {}


@pytest.mark.django_db(transaction=True)
def test_deleting_user_cascades_to_checkpoint_thread():
    owner = get_user_model().objects.create_user(email="gone@example.com", name="Gone", password="sup3rSecret!")
    run = _run(owner)
    builder, config = _seed_thread(str(run.id))
    owner.delete()
    assert _thread_state(builder, config) == {}


def test_checkpoint_failure_is_logged_not_raised(user, monkeypatch, caplog):
    def boom(thread_id):
        raise RuntimeError("down")

    monkeypatch.setattr(checkpoints, "delete_thread", boom)
    _run(user).delete()
    assert "Could not delete the checkpoint thread" in caplog.text
