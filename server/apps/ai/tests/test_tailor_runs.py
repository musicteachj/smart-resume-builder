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
    assert payload == {"entries": [], "declined_topics": ["Terraform"], "declined_ids": [QID]}
    assert not BankEntry.objects.filter(user=user).exists()
    run.refresh_from_db()
    assert run.pending_questions == []


def test_answer_saves_entry_with_provenance(user, role):
    run = _run(user, questions=[_q()])
    payload = runs.apply_answers(run, [_ans(text="  Used it daily.  ")])
    entry = BankEntry.objects.get(user=user, kind="fact")
    assert (entry.title, entry.detail, entry.parent_id, entry.source) == ("Terraform", "Used it daily.", None, "answer")
    assert entry.source_note == f'Answered {timezone.localdate().isoformat()} for "Platform Engineer": Do you have it?'
    assert entry.position == 1
    assert payload["declined_topics"] == []
    assert [e["id"] for e in payload["entries"]] == [str(role.id), str(entry.id)]


def test_number_question_attaches_to_existing_entry_only(user, role):
    questions = [_q("a", "number", "Team size", str(role.id)), _q("b", "conflict", "Gone", str(uuid.uuid4())),
                 _q("c", "gap", "Kafka", str(role.id))]
    run = _run(user, questions=questions)
    runs.apply_answers(run, [_ans("a", text="8"), _ans("b", text="x"), _ans("c", text="y")])
    parents = {e.title: e.parent_id for e in BankEntry.objects.filter(kind="fact")}
    assert parents == {"Figure for Backend Engineer": role.id, "Correction": None, "Kafka": None}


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


def test_save_result_clamps_an_over_long_summary_instead_of_failing(user, source, role):
    state = _state(role)
    state["draft"]["summary"] = "x" * 1001
    resume = runs.save_result(_run(user, source), state)
    assert resume.content["summary"] == "x" * 1000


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


# --- Fix B3: what a declined answer means --------------------------------------------------------------------

def test_only_a_declined_gap_question_becomes_a_declined_topic(user, role):
    questions = [_q("g", "gap", "kubernetes"), _q("n", "number", "search speed", str(role.id)),
                 _q("c", "conflict", "led a team of 8", str(role.id))]
    run = _run(user, questions=questions)
    payload = runs.apply_answers(run, [_ans("n", yes=False)])
    assert payload["declined_topics"] == ["kubernetes"]
    assert payload["declined_ids"] == ["g", "n", "c"]


# --- Fix B4: what an answer saves ------------------------------------------------------------------------------

def test_answers_save_a_label_the_answer_and_the_question(user, role):
    questions = [
        {"id": "g", "kind": "gap", "topic": "terraform", "entry_id": None,
         "text": "The posting asks for Terraform. Have you used it?"},
        {"id": "n", "kind": "number", "topic": "search speed", "entry_id": str(role.id),
         "text": "How much faster was search?"},
        {"id": "c", "kind": "conflict", "topic": "led a team of 8 engineers to rebuild", "entry_id": str(role.id),
         "text": "How many people did you lead?"},
    ]
    run = _run(user, questions=questions)
    runs.apply_answers(run, [_ans("g", text="Two years, for AWS accounts."), _ans("n", text="From 2 s to 300 ms."),
                             _ans("c", text="5, and I co-led.")])
    facts = {e.title: e for e in BankEntry.objects.filter(kind="fact")}
    assert set(facts) == {"Terraform", "Figure for Backend Engineer", "Correction for Backend Engineer"}
    day = timezone.localdate().isoformat()
    gap = facts["Terraform"]
    assert (gap.detail, gap.parent_id) == ("Two years, for AWS accounts.", None)
    assert gap.source_note == (f'Answered {day} for "Platform Engineer": '
                               "The posting asks for Terraform. Have you used it?")
    figure = facts["Figure for Backend Engineer"]
    assert (figure.detail, figure.parent_id) == ("From 2 s to 300 ms.", role.id)
    assert figure.source_note == f'Answered {day} for "Platform Engineer": How much faster was search?'
    correction = facts["Correction for Backend Engineer"]
    assert (correction.detail, correction.parent_id) == ("5, and I co-led.", role.id)
    assert correction.source_note.endswith(": How many people did you lead?")
    assert not BankEntry.objects.filter(title__icontains="team of 8").exists()  # the draft's claim is never a title


def test_answer_title_and_source_note_are_clamped(user):
    long_role = BankEntry.objects.create(user=user, kind="role", title="R" * runs.ENTRY_TITLE_MAX, position=0)
    question = {"id": "n", "kind": "number", "topic": "speed", "entry_id": str(long_role.id), "text": "Q" * 300}
    run = _run(user, questions=[question], title="J" * runs.JOB_TITLE_MAX)
    runs.apply_answers(run, [_ans("n", text="About 40%.")])
    fact = BankEntry.objects.get(kind="fact")
    assert len(fact.title) <= runs.ENTRY_TITLE_MAX and fact.title.startswith("Figure for RRR")
    assert len(fact.source_note) <= runs.SOURCE_NOTE_MAX and fact.source_note.startswith("Answered ")
    fact.full_clean()


# --- Fix B6: save_result can never fail validation on a paid run ----------------------------------------------

def test_save_result_clamps_every_field_to_the_resume_limits(user, source):
    title_max = BankEntry._meta.get_field("title").max_length
    org_max = BankEntry._meta.get_field("organization").max_length
    role = BankEntry.objects.create(user=user, kind="role", title="T" * title_max, organization="O" * org_max,
                                    location="L" * 120, start_date="2022", end_date="2023-1", position=0)
    bullets = [{"text": f"Bullet {i} " + "b" * 600, "entry_ids": [str(role.id)]} for i in range(15)]
    state = {"draft": {
        "summary": "A sentence that is long enough. " * 60,
        "roles": [{"entry_id": str(role.id), "bullets": bullets}] * 25,
        "skills": [{"text": "s" * 80, "entry_ids": []}] + [{"text": f"Skill {i}", "entry_ids": []} for i in range(70)],
    }, "removed": [], "match_score": 70, "findings": []}
    resume = runs.save_result(_run(user, source), state)
    c = resume.content
    assert 0 < len(c["summary"]) <= 1000 and c["summary"].endswith(".")
    assert len(c["workExperience"]) == 20
    job = c["workExperience"][0]
    assert len(job["position"]) <= 120 and len(job["company"]) <= 120 and len(job["location"]) <= 120
    assert job["startDate"] == "" and job["endDate"] is None  # not YYYY-MM: left blank rather than refused
    assert len(job["bullets"]) == 12 and all(len(b) <= 500 for b in job["bullets"])
    assert len(c["skills"]) == 60 and all(len(s) <= 60 for s in c["skills"]) and "s" * 60 not in c["skills"]


def test_save_result_drops_a_copied_section_that_no_longer_validates(user, role):
    content = _content()
    content["education"][0]["school"] = "S" * 300  # saved under older limits
    old = Resume.objects.create(user=user, title="Old", content=content)
    resume = runs.save_result(_run(user, old), _state(role))
    assert resume.content["education"] == []
    assert resume.content["projects"] == content["projects"]


def test_save_result_is_idempotent(user, source, role):
    run = _run(user, source)
    stale = TailorRun.objects.get(pk=run.pk)  # a second worker's copy, read before the first one saved
    first = runs.save_result(run, _state(role))
    assert runs.save_result(run, _state(role)) == first
    assert runs.save_result(stale, _state(role)) == first
    assert Resume.objects.filter(title__startswith="Tailored").count() == 1


# --- Fix B round 2: an answer about a fact attaches to that fact's parent ---------------------------------------

def test_answer_about_a_fact_attaches_to_the_facts_parent(user, role):
    fact = BankEntry.objects.create(user=user, kind="fact", title="Team size", detail="Team of 8.", parent=role)
    loose = BankEntry.objects.create(user=user, kind="fact", title="Loose", detail="No parent.")
    questions = [_q("c", "conflict", "team of 8", str(fact.id)), _q("n", "number", "speed", str(loose.id))]
    run = _run(user, questions=questions)
    runs.apply_answers(run, [_ans("c", text="It was 5."), _ans("n", text="2x faster.")])
    correction = BankEntry.objects.get(detail="It was 5.")
    assert (correction.parent_id, correction.title) == (role.id, "Correction for Backend Engineer")
    figure = BankEntry.objects.get(detail="2x faster.")
    assert figure.parent_id is None
