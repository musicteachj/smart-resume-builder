"""The run layer: lease, answers into the bank, the saved result, and checkpoint cleanup. No model is called."""

import threading
import uuid
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.utils import timezone
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Interrupt, PregelTask, StateSnapshot
from rest_framework.exceptions import ValidationError
from typing_extensions import TypedDict

from apps.ai.models import TailorRun
from apps.ai.tailor import calls, checkpoints, graph, runs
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


def _snap(run, *, questions=None, at=("ask",), thread_id=None):
    """A graph snapshot for `run`'s thread, paused at `ask` with these questions in its interrupt (by default the ones
    the run was created with), shaped as `app.get_state(config)` returns it."""
    questions = list(run.pending_questions if questions is None else questions)
    interrupt = Interrupt(value={"questions": questions}, id="i-1")
    tasks = (PregelTask("t-1", "ask", ("__pregel_pull", "ask"), interrupts=(interrupt,)),) if at == ("ask",) else ()
    thread_id = str(run.id) if thread_id is None else thread_id
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": "", "checkpoint_id": "c-1"}}
    return StateSnapshot(values={}, next=at, config=config, metadata=None, created_at=None, parent_config=None,
                         tasks=tasks, interrupts=tuple(i for t in tasks for i in t.interrupts))


# --- answers --------------------------------------------------------------------------------------------

def test_declined_answer_saves_no_claim(user):
    run = _run(user, questions=[_q()])
    payload = runs.apply_answers(run, _snap(run), [_ans(yes=False, text="ignored")])
    assert payload == {"entries": [], "declined_topics": ["Terraform"], "declined_ids": [QID], "answer_ids": []}
    assert not BankEntry.objects.filter(user=user).exists()
    run.refresh_from_db()
    assert run.pending_questions == [_q()]  # cleared by `mark_resumed`, once the graph has passed `ask`
    assert run.answers == {QID: {"kind": "gap", "topic": "Terraform", "has_experience": False, "text": "",
                                 "entry_id_saved": None}}


def test_answer_saves_entry_with_provenance(user, role):
    run = _run(user, questions=[_q()])
    payload = runs.apply_answers(run, _snap(run), [_ans(text="  Used it daily.  ")])
    entry = BankEntry.objects.get(user=user, kind="fact")
    assert (entry.title, entry.detail, entry.parent_id, entry.source) == ("Terraform", "Used it daily.", None, "answer")
    assert entry.source_note == f'Answered {timezone.localdate().isoformat()} for "Platform Engineer": Do you have it?'
    assert entry.position == 1
    assert payload["declined_topics"] == []
    assert [e["id"] for e in payload["entries"]] == [str(role.id), str(entry.id)]
    assert payload["answer_ids"] == [str(entry.id)]  # the only entry the graph keeps past the bank cap


def test_number_question_attaches_to_existing_entry_only(user, role):
    questions = [_q("a", "number", "Team size", str(role.id)), _q("b", "conflict", "Gone", str(uuid.uuid4())),
                 _q("c", "gap", "Kafka", str(role.id))]
    run = _run(user, questions=questions)
    runs.apply_answers(run, _snap(run), [_ans("a", text="8"), _ans("b", text="x"), _ans("c", text="y")])
    parents = {e.title: e.parent_id for e in BankEntry.objects.filter(kind="fact")}
    assert parents == {"Figure for Backend Engineer": role.id, "Correction": None, "Kafka": None}


def test_unknown_question_id_is_400(user):
    run = _run(user, questions=[_q()])
    with pytest.raises(ValidationError) as refused:
        runs.apply_answers(run, _snap(run), [_ans("nope")])
    assert refused.value.detail == {"answers": runs.ANSWERS_UNKNOWN}
    assert not BankEntry.objects.exists()


def test_answer_errors_are_visitor_copy_without_question_ids(user):
    """PR #82 review M3: the page shows these as they are, so they never name an internal question id."""
    run = _run(user, questions=[_q("c1-2", kind="conflict")])
    with pytest.raises(ValidationError) as too_long:
        runs.apply_answers(run, _snap(run), [_ans("c1-2", text="x" * 501)])
    assert too_long.value.detail == {"answers": runs.ANSWER_LENGTH}
    runs.apply_answers(run, _snap(run), [_ans("c1-2", text="It was 5.")])
    with pytest.raises(ValidationError) as again:
        runs.apply_answers(run, _snap(run), [_ans("c1-2", text="It was 6.")])
    assert again.value.detail == {"answers": runs.ANSWERS_SAVED}
    assert runs.ANSWERS_SAVED == ("You already answered these questions, and those answers are in your experience "
                                  "bank. Continue picks up with them.")
    for copy in (runs.ANSWERS_UNKNOWN, runs.ANSWER_LENGTH, runs.ANSWERS_SAVED):
        assert "c1-2" not in copy and "question " not in copy.lower().replace("questions", "")


def test_unanswered_question_is_declined_and_empty_text_is_400(user):
    run = _run(user, questions=[_q("a", topic="A"), _q("b", topic="B")])
    with pytest.raises(ValidationError):
        runs.apply_answers(run, _snap(run), [_ans("a", text="ok"), _ans("b", text="   ")])
    assert not BankEntry.objects.exists()  # validated before saving anything
    with pytest.raises(ValidationError):
        runs.apply_answers(run, _snap(run), [_ans("a", text="x" * 501)])
    payload = runs.apply_answers(run, _snap(run), [_ans("a", text="ok")])
    assert payload["declined_topics"] == ["B"]
    assert BankEntry.objects.filter(kind="fact").count() == 1


def test_answers_may_pass_the_bank_cap(user, settings):
    settings.BANK_MAX_ENTRIES = 0
    run = _run(user, questions=[_q()])
    runs.apply_answers(run, _snap(run), [_ans()])
    assert BankEntry.objects.filter(user=user).count() == 1


# --- lease ----------------------------------------------------------------------------------------------

def _expire(run):
    TailorRun.objects.filter(pk=run.pk).update(lease_until=timezone.now() - timedelta(seconds=1))


def test_claim_is_exclusive_until_lease_expires(user):
    run = _run(user)
    other = TailorRun.objects.get(pk=run.pk)
    token = runs.claim(run)
    assert isinstance(token, str) and uuid.UUID(token)
    assert run.lease_until > timezone.now() + timedelta(seconds=runs.LEASE_SECONDS - 5)
    assert str(TailorRun.objects.get(pk=run.pk).lease_token) == token
    assert runs.claim(other) is None
    _expire(run)
    second = runs.claim(other)
    assert second and second != token
    assert runs.release(other, second, "paused") is True
    run.refresh_from_db()
    assert (run.lease_until, run.lease_token, run.status) == (None, None, "paused")
    assert runs.claim(run)


def test_lease_outlasts_the_longest_single_step(settings):
    # One step is one model call: at most AI_TIMEOUT_SECONDS with no retries. The lease must outlast it with margin,
    # since the streaming layer renews only between steps.
    assert runs.LEASE_SECONDS == 240
    assert runs.LEASE_SECONDS >= 2 * settings.AI_TIMEOUT_SECONDS


def test_renew_extends_only_the_holders_lease(user):
    run = _run(user)
    token = runs.claim(run)
    TailorRun.objects.filter(pk=run.pk).update(lease_until=timezone.now() + timedelta(seconds=10))
    assert runs.renew(run, str(uuid.uuid4())) is False
    assert TailorRun.objects.get(pk=run.pk).lease_until < timezone.now() + timedelta(seconds=11)
    assert runs.renew(run, token) is True
    held = TailorRun.objects.get(pk=run.pk).lease_until
    assert held > timezone.now() + timedelta(seconds=runs.LEASE_SECONDS - 5)
    assert run.lease_until == held


def test_release_with_a_stale_token_does_nothing(user):
    run = _run(user)
    token = runs.claim(run)
    assert runs.release(run, str(uuid.uuid4()), "failed") is False
    assert runs.release(run, None, "failed") is False
    fresh = TailorRun.objects.get(pk=run.pk)
    assert (str(fresh.lease_token), fresh.status) == (token, "running") and fresh.lease_until is not None


def test_an_expired_lease_nobody_reclaimed_is_still_the_holders(user):
    run = _run(user)
    token = runs.claim(run)
    _expire(run)
    assert runs.renew(run, token) is True
    _expire(run)
    assert runs.release(run, token, "paused") is True
    assert TailorRun.objects.get(pk=run.pk).status == "paused"


def test_claim_reloads_a_stale_run(user, source, role):
    """Fix E6: a copy read before another holder finished the run shows the row's status and result after a claim."""
    run = _run(user, source)
    stale = TailorRun.objects.get(pk=run.pk)
    token = runs.claim(run)
    resume = runs.save_result(run, _state(role))
    assert runs.release(run, token, TailorRun.Status.DONE)
    assert stale.status != TailorRun.Status.DONE and stale.result_resume_id is None
    again = runs.claim(stale)
    assert again is not None
    assert stale.status == TailorRun.Status.DONE and stale.result_resume_id == resume.id
    assert str(stale.lease_token) == again and stale.lease_until is not None
    assert runs.release(stale, again, TailorRun.Status.DONE)


def test_an_expired_lease_can_be_reclaimed_and_the_old_token_is_dead(user):
    run = _run(user)
    first = runs.claim(run)
    _expire(run)
    other = TailorRun.objects.get(pk=run.pk)
    second = runs.claim(other)
    assert second and second != first
    # The first worker wakes up late: it can neither renew nor release the new holder's lease.
    assert runs.renew(run, first) is False
    assert runs.release(run, first, "failed") is False
    fresh = TailorRun.objects.get(pk=run.pk)
    assert (str(fresh.lease_token), fresh.status) == (second, "running")
    assert fresh.lease_until > timezone.now()
    assert runs.release(other, second, "done") is True
    assert TailorRun.objects.get(pk=run.pk).status == "done"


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
    """Only a removal in `finish` (after the score) is flagged."""
    run = _run(user, source)
    runs.save_result(run, _state(role, removed=["Led 50 people"], removed_after_score=True, rewrites=1))
    assert run.result["removed"] == ["Led 50 people"] and run.result["score_before_removal"] is True


def test_save_result_does_not_flag_a_removal_before_the_score(user, source, role):
    """After the last rewrite `fact_check` removes the claims and `score` grades the draft without them."""
    run = _run(user, source)
    runs.save_result(run, _state(role, removed=["Led 50 people"], removed_after_score=False, rewrites=2))
    assert run.result["removed"] == ["Led 50 people"] and "score_before_removal" not in run.result


@pytest.mark.parametrize("rewrites, flagged", [(1, True), (2, False)])
def test_save_result_from_a_checkpoint_without_removed_after_score(user, source, role, rewrites, flagged):
    """A run that finished before the graph recorded `removed_after_score` (saved later by continue): only `finish`
    removes claims with fewer than MAX_REWRITES rewrites, so that says when they went."""
    run = _run(user, source)
    runs.save_result(run, _state(role, removed=["Led 50 people"], rewrites=rewrites))
    assert run.result.get("score_before_removal", False) is flagged


def test_save_result_lists_the_conflicts_an_answer_fixed(user, source, role):
    fixed = [{"claim": "Led 8 people.", "question": "How many people?", "question_id": "c1-1", "topic": "led 8"}]
    run = _run(user, source)
    runs.save_result(run, _state(role, fixed=fixed))
    assert run.result["fixed"] == fixed
    other = _run(user, source)
    runs.save_result(other, _state(role))  # a checkpoint from before `fixed`: none
    assert other.result["fixed"] == []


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
    run.delete()  # autocommit: the deletion commits at once, and so does the deferred thread delete
    assert _thread_state(builder, config) == {}


@pytest.mark.django_db(transaction=True)
def test_a_deletion_that_rolls_back_keeps_the_checkpoint_thread(user):
    """Fix E2: the saver has its own autocommit connection, so the thread is deleted only once the deletion commits."""
    from django.db import transaction

    run = _run(user)
    builder, config = _seed_thread(str(run.id))

    class _Rollback(Exception):
        pass

    with pytest.raises(_Rollback), transaction.atomic():
        TailorRun.objects.get(pk=run.pk).delete()
        assert _thread_state(builder, config) == {"value": 2}  # nothing yet, inside the transaction
        raise _Rollback
    assert TailorRun.objects.filter(pk=run.pk).exists()
    assert _thread_state(builder, config) == {"value": 2}
    with transaction.atomic():
        TailorRun.objects.get(pk=run.pk).delete()
        assert _thread_state(builder, config) == {"value": 2}
    assert _thread_state(builder, config) == {}


def test_the_thread_delete_waits_for_the_commit_and_binds_the_run_id(user, monkeypatch,
                                                                      django_capture_on_commit_callbacks):
    deleted = []
    monkeypatch.setattr(checkpoints, "delete_thread", deleted.append)
    run = _run(user)
    run_id = str(run.id)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        run.delete()
    assert deleted == [] and len(callbacks) == 1  # deferred, not run inside the test's transaction
    callbacks[0]()
    assert deleted == [run_id]  # the id was bound when the run was deleted (the instance's pk is None by now)
    assert run.pk is None


@pytest.mark.django_db(transaction=True)
def test_deleting_user_cascades_to_checkpoint_thread():
    owner = get_user_model().objects.create_user(email="gone@example.com", name="Gone", password="sup3rSecret!")
    run = _run(owner)
    builder, config = _seed_thread(str(run.id))
    owner.delete()
    assert _thread_state(builder, config) == {}


def test_preflight_micros_prices_the_current_bank_with_the_runs_answers(user, role):
    """Round 3: the run layer's one pricing call takes the bank the request read, the posting, and the answer ids."""
    from apps.ai.tailor import stretch

    run = _run(user, questions=[_q()])
    runs.apply_answers(run, _snap(run), [_ans(text="Used it daily.")])
    run.refresh_from_db()
    snap = _snap(run)
    bank = runs.bank_entries(user)
    assert len(bank) == 2 and runs.answer_entry_ids(run.answers)
    assert runs.preflight_micros(run, snap, bank) == stretch.preflight_micros(
        snap, bank, run.job_description, answer_ids=runs.answer_entry_ids(run.answers)) > 0


def test_the_thread_delete_is_tied_to_the_deleting_connection(user, monkeypatch):
    """Round 2, M6: the callback is registered on the database the signal names."""
    registered = []
    monkeypatch.setattr(runs.transaction, "on_commit", lambda func, using=None, **kw: registered.append(using))
    _run(user).delete()
    assert registered == ["default"]


def test_checkpoint_failure_is_logged_not_raised(user, monkeypatch, caplog, django_capture_on_commit_callbacks):
    def boom(thread_id):
        raise RuntimeError("down")

    monkeypatch.setattr(checkpoints, "delete_thread", boom)
    with django_capture_on_commit_callbacks(execute=True):
        _run(user).delete()
    assert "Could not delete the checkpoint thread" in caplog.text


# --- Fix B3: what a declined answer means --------------------------------------------------------------------

def test_only_a_declined_gap_question_becomes_a_declined_topic(user, role):
    questions = [_q("g", "gap", "kubernetes"), _q("n", "number", "search speed", str(role.id)),
                 _q("c", "conflict", "led a team of 8", str(role.id))]
    run = _run(user, questions=questions)
    payload = runs.apply_answers(run, _snap(run), [_ans("n", yes=False)])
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
    runs.apply_answers(run, _snap(run), [_ans("g", text="Two years, for AWS accounts."),
                                         _ans("n", text="From 2 s to 300 ms."), _ans("c", text="5, and I co-led.")])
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
    runs.apply_answers(run, _snap(run), [_ans("n", text="About 40%.")])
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


# --- Fix E4: a run can't get past the guest résumé cap -----------------------------------------------------------

def _fill_resumes(owner, settings, cap=2):
    settings.DEMO_GUEST_MAX_RESUMES = cap
    for i in range(cap):
        Resume.objects.create(user=owner, title=f"R{i}", content=_content())


def test_check_can_start_refuses_a_guest_at_the_resume_cap(guest, settings):
    from apps.demo.quotas import DemoLimitReached

    settings.DEMO_GUEST_MAX_RESUMES = 2
    Resume.objects.create(user=guest, title="R0", content=_content())
    runs.check_can_start(guest)  # one below the cap: allowed
    Resume.objects.create(user=guest, title="R1", content=_content())
    with pytest.raises(DemoLimitReached):
        runs.check_can_start(guest)


def test_check_can_start_refuses_a_guest_over_the_storage_cap(guest, settings):
    from apps.demo.quotas import DemoLimitReached

    settings.DEMO_GUEST_MAX_STORAGE_BYTES = 1
    Resume.objects.create(user=guest, title="R0", content=_content())
    with pytest.raises(DemoLimitReached):
        runs.check_can_start(guest)


def test_an_account_is_never_refused_a_run(user, source, role, settings):
    _fill_resumes(user, settings)
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = 1
    runs.check_can_start(user)
    assert runs.save_result(_run(user, source), _state(role)).title.startswith("Tailored")


def test_save_result_refuses_a_guest_at_the_resume_cap(guest, settings):
    from apps.demo.quotas import DemoLimitReached

    role = BankEntry.objects.create(user=guest, kind="role", title="Backend Engineer", organization="Northwind",
                                    start_date="2022-03", position=0)
    _fill_resumes(guest, settings)
    run = _run(guest)
    with pytest.raises(DemoLimitReached):
        runs.save_result(run, _state(role))
    run.refresh_from_db()
    assert run.result_resume_id is None and run.result == {}
    assert Resume.objects.filter(user=guest).count() == 2


def test_a_saved_result_is_returned_without_checking_the_caps_again(guest, settings):
    role = BankEntry.objects.create(user=guest, kind="role", title="Backend Engineer", organization="Northwind",
                                    start_date="2022-03", position=0)
    settings.DEMO_GUEST_MAX_RESUMES = 2
    run = _run(guest)
    stale = TailorRun.objects.get(pk=run.pk)
    first = runs.save_result(run, _state(role))  # the guest's first résumé: allowed
    Resume.objects.create(user=guest, title="Another", content=_content())  # now at the cap
    assert runs.save_result(run, _state(role)) == first
    assert runs.save_result(stale, _state(role)) == first  # a copy read before the save: found under the lock
    assert Resume.objects.filter(user=guest).count() == 2


# --- Fix B round 2: an answer about a fact attaches to that fact's parent ---------------------------------------

def test_answer_about_a_fact_attaches_to_the_facts_parent(user, role):
    fact = BankEntry.objects.create(user=user, kind="fact", title="Team size", detail="Team of 8.", parent=role)
    loose = BankEntry.objects.create(user=user, kind="fact", title="Loose", detail="No parent.")
    questions = [_q("c", "conflict", "team of 8", str(fact.id)), _q("n", "number", "speed", str(loose.id))]
    run = _run(user, questions=questions)
    runs.apply_answers(run, _snap(run), [_ans("c", text="It was 5."), _ans("n", text="2x faster.")])
    correction = BankEntry.objects.get(detail="It was 5.")
    assert (correction.parent_id, correction.title) == (role.id, "Correction for Backend Engineer")
    figure = BankEntry.objects.get(detail="2x faster.")
    assert figure.parent_id is None


# --- Fix C4: answers are idempotent and never strand a run -------------------------------------------------------

def test_the_same_answers_twice_save_one_set_and_return_the_same_payload(user, role):
    questions = [_q("g", "gap", "Terraform"), _q("n", "number", "search speed", str(role.id)), _q("k", "gap", "Kafka")]
    run = _run(user, questions=questions)
    answers = [_ans("g", text="Two years."), _ans("n", text="From 2 s to 300 ms."), _ans("k", yes=False)]
    first = runs.apply_answers(run, _snap(run), answers)
    again = runs.apply_answers(TailorRun.objects.get(pk=run.pk), _snap(run), answers)
    assert again == first
    assert first["declined_topics"] == ["Kafka"] and first["declined_ids"] == ["k"]
    facts = BankEntry.objects.filter(user=user, kind="fact")
    assert facts.count() == 2
    run.refresh_from_db()
    saved = {e.detail: str(e.id) for e in facts}
    assert run.answers == {
        "g": {"kind": "gap", "topic": "Terraform", "has_experience": True, "text": "Two years.",
              "entry_id_saved": saved["Two years."]},
        "n": {"kind": "number", "topic": "search speed", "has_experience": True, "text": "From 2 s to 300 ms.",
              "entry_id_saved": saved["From 2 s to 300 ms."]},
        "k": {"kind": "gap", "topic": "Kafka", "has_experience": False, "text": "", "entry_id_saved": None},
    }


def test_a_retry_after_a_failure_rebuilds_the_identical_payload(user, role):
    """The answers are saved, then the request fails before the graph resumes (a budget refusal, a lost lease, a dead
    process): the run is still paused with its questions, and a retry gets exactly the payload the first try built,
    whether it resends the answers or not."""
    questions = [_q("g", "gap", "Terraform"), _q("c", "conflict", "led a team of 8", str(role.id))]
    run = _run(user, questions=questions)
    payload = runs.apply_answers(run, _snap(run), [_ans("g", yes=False), _ans("c", text="It was 5.")])
    fresh = TailorRun.objects.get(pk=run.pk)
    assert fresh.pending_questions == questions
    assert runs.resume_payload(fresh, _snap(fresh), runs.bank_entries(user)) == payload
    assert runs.apply_answers(fresh, _snap(fresh), [_ans("g", yes=False), _ans("c", text="It was 5.")]) == payload
    assert payload["declined_topics"] == ["Terraform"] and payload["declined_ids"] == ["g"]
    assert BankEntry.objects.filter(user=user, kind="fact").count() == 1


def test_resume_payload_needs_the_answers_applied_first(user):
    run = _run(user, questions=[_q()])
    with pytest.raises(ValueError):
        runs.resume_payload(run, _snap(run), [])


def test_changed_answers_to_an_answered_pause_are_refused(user):
    run = _run(user, questions=[_q()])
    runs.apply_answers(run, _snap(run), [_ans(text="Used it daily.")])
    for changed in ([_ans(text="Used it weekly.")], [_ans(yes=False)], []):
        with pytest.raises(ValidationError):
            runs.apply_answers(TailorRun.objects.get(pk=run.pk), _snap(run), changed)
    assert list(BankEntry.objects.values_list("detail", flat=True)) == ["Used it daily."]


def test_mark_resumed_clears_the_questions_and_keeps_the_answers(user):
    run = _run(user, questions=[_q()])
    runs.apply_answers(run, _snap(run), [_ans()])
    runs.mark_resumed(run)
    assert run.pending_questions == []
    fresh = TailorRun.objects.get(pk=run.pk)
    assert fresh.pending_questions == [] and set(fresh.answers) == {QID}
    # The next pause's answers join the record.
    conflict = [_q("c1-1", "conflict", "led a team of 8")]
    TailorRun.objects.filter(pk=run.pk).update(pending_questions=conflict)
    runs.apply_answers(TailorRun.objects.get(pk=run.pk), _snap(run, questions=conflict), [_ans("c1-1", yes=False)])
    assert set(TailorRun.objects.get(pk=run.pk).answers) == {QID, "c1-1"}


@pytest.mark.django_db(transaction=True)
def test_concurrent_answers_on_two_connections_save_one_set(user, monkeypatch):
    """Two requests answer the same pause at once, each on its own connection. The first is held inside its
    transaction while the second runs: the row lock makes the second wait, then see the answers and save nothing."""
    run = _run(user, questions=[_q()])
    first_inside, second_done = threading.Event(), threading.Event()
    create = BankEntry.objects.create

    def held_create(**kwargs):
        if threading.current_thread().name == "first":
            first_inside.set()
            second_done.wait(timeout=1.5)  # long enough for an unlocked second request to finish first
        return create(**kwargs)

    monkeypatch.setattr(BankEntry.objects, "create", held_create)
    results, errors = {}, []

    def answer(name):
        try:
            results[name] = runs.apply_answers(TailorRun.objects.get(pk=run.pk), _snap(run), [_ans()])
        except Exception as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(exc)
        finally:
            if name == "second":
                second_done.set()
            connection.close()

    first = threading.Thread(target=answer, args=("first",), name="first")
    first.start()
    assert first_inside.wait(timeout=5)
    second = threading.Thread(target=answer, args=("second",), name="second")
    second.start()
    first.join(timeout=10)
    second.join(timeout=10)
    assert not errors
    assert BankEntry.objects.filter(user=user, kind="fact").count() == 1
    assert results["first"] == results["second"]


# --- Fix C round 2: the graph's interrupt is the record of what was asked --------------------------------------

def _paused_graph(monkeypatch, user, run, questions):
    """The real tailoring graph on `run`'s thread (an in-memory saver), run until find_gaps asks `questions`."""
    monkeypatch.setattr(calls, "select_entries", lambda entries, posting, *, visitor_id: {"entry_ids": []})
    monkeypatch.setattr(calls, "find_gaps", lambda entries, posting, *, visitor_id: {"questions": list(questions)})
    app, config = graph.build(InMemorySaver()), {"configurable": {"thread_id": str(run.id)}}
    app.invoke(graph.initial_state("Platform Engineer.", runs.bank_entries(user), visitor_id=None), config)
    return app, config


def test_paused_questions_come_from_the_real_graphs_interrupt(monkeypatch, user, role):
    questions = [_q("g", "gap", "terraform"), _q("n", "number", "search speed", str(role.id))]
    run = _run(user, questions=questions)
    app, config = _paused_graph(monkeypatch, user, run, questions)
    snapshot = app.get_state(config)
    assert snapshot.next == ("ask",)
    assert runs.paused_questions(run, snapshot) == questions


def test_a_retry_after_mark_resumed_still_carries_the_declined_data(monkeypatch, user, role):
    """mark_resumed ran, then the worker died before LangGraph saved the checkpoint past `ask`: the graph is still at
    `ask` and `pending_questions` is empty. The retry's payload comes from the graph's interrupt plus the recorded
    answers, so the declined gap topic and the declined number question are still in it."""
    questions = [_q("g", "gap", "terraform"), _q("n", "number", "search speed", str(role.id)),
                 _q("k", "gap", "kafka")]
    run = _run(user, questions=questions)
    app, config = _paused_graph(monkeypatch, user, run, questions)
    payload = runs.apply_answers(run, app.get_state(config), [_ans("g", yes=False), _ans("n", yes=False),
                                                              _ans("k", text="Two years of Kafka.")])
    assert payload["declined_topics"] == ["terraform"] and payload["declined_ids"] == ["g", "n"]
    runs.mark_resumed(run)
    fresh = TailorRun.objects.get(pk=run.pk)
    assert fresh.pending_questions == [] and app.get_state(config).next == ("ask",)
    assert runs.resume_payload(fresh, app.get_state(config), runs.bank_entries(user)) == payload
    # Re-sending the recorded answers is accepted too, and saves nothing new.
    again = runs.apply_answers(fresh, app.get_state(config), [_ans("g", yes=False), _ans("n", yes=False),
                                                               _ans("k", text="Two years of Kafka.")])
    assert again == payload and BankEntry.objects.filter(kind="fact").count() == 1
    # The payload resumes the real graph past `ask`, with the declines applied.
    monkeypatch.setattr(calls, "rewrite", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("stop here")))
    with pytest.raises(RuntimeError, match="stop here"):
        app.invoke(Command(resume=payload), config)
    values = app.get_state(config).values
    assert values["declined_topics"] == ["terraform"] and len(values["answer_notes"]) == 1


def test_answers_are_refused_unless_the_graph_is_paused_at_ask(monkeypatch, user, role):
    run = _run(user, questions=[_q()])
    for snapshot in (_snap(run, at=("rewrite",)), _snap(run, at=()), _snap(run, at=("score",))):
        with pytest.raises(runs.RunNotPaused):
            runs.apply_answers(run, snapshot, [_ans()])
        with pytest.raises(runs.RunNotPaused):
            runs.resume_payload(run, snapshot, [])
    assert not BankEntry.objects.filter(kind="fact").exists()
    # A real finished run is not paused either.
    monkeypatch.setattr(calls, "select_entries", lambda entries, posting, *, visitor_id: {"entry_ids": []})
    monkeypatch.setattr(calls, "find_gaps", lambda entries, posting, *, visitor_id: {"questions": []})
    monkeypatch.setattr(calls, "rewrite", lambda *a, **kw: {"draft": {"summary": "", "roles": [], "skills": []}})
    monkeypatch.setattr(calls, "fact_check", lambda *a, **kw: {"findings": []})
    monkeypatch.setattr(calls, "score", lambda *a, **kw: {"match_score": 90, "good_enough": True, "advice": []})
    app, config = graph.build(InMemorySaver()), {"configurable": {"thread_id": str(run.id)}}
    app.invoke(graph.initial_state("Platform Engineer.", [], visitor_id=None), config)
    with pytest.raises(runs.RunNotPaused):
        runs.apply_answers(run, app.get_state(config), [_ans()])


def test_a_snapshot_of_another_runs_thread_is_refused(monkeypatch, user, role):
    """Answers and resume payloads are checked against the run's own thread: a snapshot read from another run (a
    mixed-up config) is RunNotPaused, even when that thread waits at `ask` with the same question ids."""
    run = _run(user, questions=[_q()])
    other = _run(user, questions=[_q()])
    for snapshot in (_snap(run, thread_id=str(other.id)), _snap(run, thread_id="")):
        with pytest.raises(runs.RunNotPaused):
            runs.apply_answers(run, snapshot, [_ans()])
        with pytest.raises(runs.RunNotPaused):
            runs.resume_payload(run, snapshot, [])
    app, config = _paused_graph(monkeypatch, user, other, [_q()])
    with pytest.raises(runs.RunNotPaused):
        runs.apply_answers(run, app.get_state(config), [_ans()])
    assert not BankEntry.objects.filter(kind="fact").exists()
    assert runs.apply_answers(other, app.get_state(config), [_ans()])["declined_ids"] == []
