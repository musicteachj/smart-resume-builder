"""The tailoring graph (in-memory checkpointer, the five calls monkeypatched): routing, pauses, the rewrite loop,
claim removal, step summaries, and the per-stretch cost table. No model is called and no database is touched."""

import uuid

import pytest
from django.conf import settings
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, PregelTask, StateSnapshot

from apps.ai import pricing, prompts, service
from apps.ai.tailor import calls, graph, runs, stretch

ROLE = "11111111-1111-4111-8111-111111111111"
OLD_ROLE = "22222222-2222-4222-8222-222222222222"
PROJECT = "33333333-3333-4333-8333-333333333333"
SKILL = "44444444-4444-4444-8444-444444444444"
FACT = "55555555-5555-4555-8555-555555555555"
OTHER_FACT = "66666666-6666-4666-8666-666666666666"
NEW = "77777777-7777-4777-8777-777777777777"

POSTING = "Platform Engineer at Zephyrcorp. Must have Terraform and Python."
VISITOR = 42


def _entry(id, kind, title, **kw):
    return {
        "id": id, "kind": kind, "title": title, "organization": kw.get("organization", ""),
        "location": kw.get("location", ""), "start_date": kw.get("start_date", ""),
        "end_date": kw.get("end_date", ""), "bullets": kw.get("bullets", []), "detail": kw.get("detail", ""),
        "tags": kw.get("tags", []), "parent_id": kw.get("parent_id"),
    }


def _bank():
    return [
        _entry(ROLE, "role", "Backend Engineer", organization="Northwind", start_date="2022-03",
               bullets=["Built billing APIs in Python.", "Cut deploy time."]),
        _entry(OLD_ROLE, "role", "Support Engineer", organization="Larkspur", start_date="2019-06",
               end_date="2022-02", bullets=["Answered tickets."]),
        _entry(PROJECT, "project", "Deploy bot", detail="A Slack bot that ran deploys."),
        _entry(SKILL, "skill", "Python"),
        _entry(FACT, "fact", "deploy time", detail="Deploys went from 40 to 12 minutes.", parent_id=ROLE),
        _entry(OTHER_FACT, "fact", "tickets", detail="About 30 tickets a day.", parent_id=OLD_ROLE),
    ]


def _bullet(text, *ids):
    return {"text": text, "entry_ids": list(ids) or [ROLE]}


def _draft(summary="Backend engineer who ships Python services.", bullets=None, skills=None):
    if bullets is None:
        bullets = ["Built billing APIs in Python.", "Cut deploy time from 40 to 12 minutes."]
    skills = ["Python"] if skills is None else skills
    return {
        "summary": summary,
        "roles": [{"entry_id": ROLE, "bullets": [_bullet(b) for b in bullets]}] if bullets else [],
        "skills": [_bullet(s, SKILL) for s in skills],
    }


def _question(topic="terraform", kind="gap", entry_id=None):
    return {"id": uuid.uuid4().hex[:12], "kind": kind, "topic": topic, "entry_id": entry_id,
            "text": f"Have you used {topic}?"}


def _finding(claim, problem="untraceable", entry_id=None, question=None):
    return {"claim": claim, "problem": problem, "entry_id": entry_id, "question": question}


class Calls:
    """Scripted stand-ins for the five calls. Each list is consumed one reply per call; the last reply repeats."""

    def __init__(self, monkeypatch, *, selected=(ROLE, SKILL), questions=(), drafts=None, findings=None,
                 scores=None):
        self.log = []
        self.selected = list(selected)
        self.questions = list(questions)
        self.drafts = list(drafts or [_draft()])
        self.findings = list(findings or [[]])
        self.scores = list(scores or [{"match_score": 80, "good_enough": True, "advice": []}])
        self.counts = {"rewrite": 0, "fact_check": 0, "score": 0}
        for name in ("select_entries", "find_gaps", "rewrite", "fact_check", "score"):
            monkeypatch.setattr(calls, name, getattr(self, name))

    def _next(self, step, replies):
        reply = replies[min(self.counts[step], len(replies) - 1)]
        self.counts[step] += 1
        return reply

    def names(self):
        return [name for name, _ in self.log]

    def seen(self, name, n=0):
        return [kw for step, kw in self.log if step == name][n]

    def select_entries(self, entries, posting, *, visitor_id):
        self.log.append(("select", {"entries": entries, "posting": posting, "visitor_id": visitor_id}))
        return {"entry_ids": self.selected}

    def find_gaps(self, entries, posting, *, visitor_id):
        self.log.append(("gaps", {"entries": entries, "posting": posting, "visitor_id": visitor_id}))
        return {"questions": [dict(q) for q in self.questions]}

    def rewrite(self, entries, posting, notes, *, visitor_id):
        self.log.append(("rewrite", {"entries": entries, "posting": posting, "notes": list(notes),
                                     "visitor_id": visitor_id}))
        return {"draft": self._next("rewrite", self.drafts)}

    def fact_check(self, entries, draft, *, visitor_id):
        self.log.append(("fact_check", {"entries": entries, "draft": draft, "visitor_id": visitor_id}))
        return {"findings": [dict(f) for f in self._next("fact_check", self.findings)]}

    def score(self, draft, posting, *, visitor_id, entries=None):
        self.log.append(("score", {"entries": entries, "draft": draft, "posting": posting,
                                   "visitor_id": visitor_id}))
        return dict(self._next("score", self.scores))


def _graph():
    return graph.build(InMemorySaver())


def _config():
    return {"configurable": {"thread_id": uuid.uuid4().hex}}


def _start(app, config, bank=None):
    return app.invoke(graph.initial_state(POSTING, bank or _bank(), visitor_id=VISITOR), config)


def _ids(entries):
    return {e["id"] for e in entries}


BAD = {"match_score": 40, "good_enough": False, "advice": ["Lead with the billing work."]}


# --- the brief's tests -------------------------------------------------------------------

def test_no_questions_runs_straight_through(monkeypatch):
    fake = Calls(monkeypatch)
    app, config = _graph(), _config()
    out = _start(app, config)
    assert "__interrupt__" not in out
    assert fake.names() == ["select", "gaps", "rewrite", "fact_check", "score"]
    assert out["draft"] == _draft()
    assert out["match_score"] == 80
    assert out["rewrites"] == 1
    assert out["removed"] == []
    assert app.get_state(config).next == ()


def test_gap_question_interrupts_then_resumes(monkeypatch):
    question = _question("terraform")
    fake = Calls(monkeypatch, questions=[question])
    app, config = _graph(), _config()
    out = _start(app, config)
    (pause,) = out["__interrupt__"]
    assert pause.value == {"questions": [question]}
    assert fake.names() == ["select", "gaps"]
    assert app.get_state(config).next == ("ask",)

    answered = _entry(NEW, "skill", "Terraform")
    out = app.invoke(Command(resume={"entries": _bank() + [answered], "declined_topics": [], "answer_ids": [NEW]}),
                     config)
    assert "__interrupt__" not in out
    assert fake.names() == ["select", "gaps", "rewrite", "fact_check", "score"]
    assert NEW in _ids(fake.seen("rewrite")["entries"])
    assert out["questions"] == []
    assert NEW in _ids(out["entries"])
    assert app.get_state(config).next == ()


def test_declined_topic_reaches_rewrite_notes(monkeypatch):
    fake = Calls(monkeypatch, questions=[_question("kubernetes")], scores=[BAD])
    app, config = _graph(), _config()
    _start(app, config)
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": ["kubernetes"]}), config)
    assert out["declined_topics"] == ["kubernetes"]
    for n in (0, 1):  # the first rewrite and the second
        notes = fake.seen("rewrite", n)["notes"]
        assert any("kubernetes" in line and "no experience" in line for line in notes), notes


def test_conflict_before_last_rewrite_asks(monkeypatch):
    claim = "Cut deploy time from 40 to 12 minutes."
    conflict = _finding(claim, "conflict", FACT, "Was it 12 minutes or 15?")
    fake = Calls(monkeypatch, findings=[[conflict], []])
    app, config = _graph(), _config()
    out = _start(app, config)
    (pause,) = out["__interrupt__"]
    (question,) = pause.value["questions"]
    assert question["kind"] == "conflict"
    assert question["entry_id"] == FACT
    assert question["text"] == "Was it 12 minutes or 15?"
    assert fake.names() == ["select", "gaps", "rewrite", "fact_check"]

    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": []}), config)
    assert fake.names() == ["select", "gaps", "rewrite", "fact_check", "rewrite", "fact_check", "score"]
    assert any(claim in line for line in fake.seen("rewrite", 1)["notes"])
    assert out["rewrites"] == 2
    assert out["removed"] == []


def test_conflict_after_second_rewrite_removes_claim(monkeypatch):
    claim = "Cut deploy time from 40 to 12 minutes."
    untraceable = _finding("Led a team of 9.")
    conflict = _finding(claim, "conflict", FACT, "Was it 12 minutes or 15?")
    fake = Calls(monkeypatch, findings=[[untraceable], [conflict]], scores=[BAD, BAD])
    app, config = _graph(), _config()
    out = _start(app, config)
    assert "__interrupt__" not in out  # a conflict after the last rewrite never pauses the run
    assert fake.names().count("rewrite") == 2
    assert fake.names() == ["select", "gaps", "rewrite", "fact_check", "score", "rewrite", "fact_check", "score"]
    assert out["removed"] == [claim]
    texts = [b["text"] for role in out["draft"]["roles"] for b in role["bullets"]]
    assert claim not in texts
    assert "Built billing APIs in Python." in texts
    assert out["questions"] == []


def test_never_more_than_two_rewrites(monkeypatch):
    conflict = _finding("Built billing APIs in Python.", "conflict", ROLE, "Which billing system?")
    fake = Calls(monkeypatch, questions=[_question()], findings=[[conflict]], scores=[BAD])
    app, config = _graph(), _config()
    out = _start(app, config)
    for _ in range(5):  # answer every pause; the loop must still end
        if "__interrupt__" not in out:
            break
        out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": []}), config)
    assert "__interrupt__" not in out
    assert fake.names().count("rewrite") == 2
    assert out["rewrites"] == 2
    assert app.get_state(config).next == ()


def _one(step, bound):
    model = settings.AI_MODEL_TAILOR if step in ("rewrite", "fact_check") else settings.AI_MODEL_SIMPLE
    return pricing.reservation_micros([pricing.Attempt(model, settings.TAILOR_MAX_TOKENS[step])], bound)


# Fix C1: a stretch runs pause to pause, and no pause is guaranteed, so it is priced to the end of the run.
FROM_START = ("select", "gaps", "rewrite", "fact_check", "score", "rewrite", "fact_check", "score")
AFTER_GAP_PAUSE = ("rewrite", "fact_check", "score", "rewrite", "fact_check", "score")
AFTER_CONFLICT_PAUSE = ("rewrite", "fact_check", "score")


def test_stretch_steps_run_to_the_end_of_the_run():
    assert stretch.steps("select", 0) == FROM_START
    assert stretch.steps("ask", 0) == AFTER_GAP_PAUSE  # resuming after a gap pause: `ask` runs next, then rewrite
    assert stretch.steps("ask", 1) == AFTER_CONFLICT_PAUSE  # after a conflict pause the last rewrite is left
    assert stretch.steps("rewrite", 0) == AFTER_GAP_PAUSE and stretch.steps("rewrite", 1) == AFTER_CONFLICT_PAUSE
    # The graph's own `next` tuple is accepted as it comes from `get_state()`.
    assert stretch.steps(("ask",), 1) == AFTER_CONFLICT_PAUSE
    assert stretch.steps(("__start__",), 0) == FROM_START
    # A run picked up mid-stretch (a dropped connection) is priced from the node that runs next.
    assert stretch.steps("find_gaps", 0) == FROM_START[1:]
    assert stretch.steps("fact_check", 1) == ("fact_check", "score", "rewrite", "fact_check", "score")
    assert stretch.steps("score", 1) == ("score", "rewrite", "fact_check", "score")
    assert stretch.steps("score", 2) == ("score",)
    assert stretch.steps("finish", 2) == () == stretch.steps((), 2)
    for bad in ("nope", ("ask", "rewrite")):
        with pytest.raises(ValueError):
            stretch.steps(bad, 0)


def test_stretch_cost_is_the_sum_of_single_attempt_reservations():
    bound = 9_000
    for node, rewrites, expected in (("select", 0, FROM_START), ("ask", 0, AFTER_GAP_PAUSE),
                                     ("ask", 1, AFTER_CONFLICT_PAUSE), (("ask",), 1, AFTER_CONFLICT_PAUSE)):
        assert stretch.cost_micros(node, rewrites, bound) == sum(_one(s, bound) for s in expected)
    assert stretch.cost_micros("finish", 2, bound) == 0
    assert stretch.STARTS == {"start": ("select", 0), "after_gaps": ("ask", 0), "after_conflict": ("ask", 1)}


def test_stretch_steps_match_the_real_graph_in_the_worst_case(monkeypatch):
    """Nothing asked, a fact-check that asks nothing, and a score never good enough: the longest run the graph can
    make without pausing makes exactly the calls `steps` prices, from the start and from each pause."""
    fake = Calls(monkeypatch, scores=[BAD])
    app, config = _graph(), _config()
    out = _start(app, config)
    assert "__interrupt__" not in out
    assert tuple(fake.names()) == stretch.steps("select", 0)

    # After a gap pause.
    fake = Calls(monkeypatch, questions=[_question()], scores=[BAD])
    app, config = _graph(), _config()
    _start(app, config)
    snap = app.get_state(config)
    assert snap.next == ("ask",)
    fake.log.clear()
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": [], "declined_ids": []}), config)
    assert "__interrupt__" not in out
    assert tuple(fake.names()) == stretch.steps(snap.next, snap.values.get("rewrites") or 0)

    # After a conflict pause.
    conflict = _finding("Led a team of 8.", "conflict", ROLE, "How many people did you lead?")
    fake = Calls(monkeypatch, findings=[[conflict], []], scores=[BAD])
    app, config = _graph(), _config()
    _start(app, config)
    snap = app.get_state(config)
    assert snap.next == ("ask",) and snap.values["rewrites"] == 1
    fake.log.clear()
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": [], "declined_ids": []}), config)
    assert "__interrupt__" not in out
    assert tuple(fake.names()) == stretch.steps(snap.next, snap.values["rewrites"])


# --- R2: conflict questions ------------------------------------------------------------------

def test_conflict_questions_shape_and_ids(monkeypatch):
    long_claim = "Cut Deploy Time From 40 To 12 Minutes Across Every Service We Ran."
    findings = [
        _finding(long_claim, "conflict", FACT, "Was it 12 minutes or 15?"),
        _finding("   ", "conflict", None, "Which title did you hold?"),
        _finding("Led a team of 9.", "untraceable"),  # no question: no pause for it
    ]
    gap = _question("terraform")
    Calls(monkeypatch, questions=[gap], findings=[findings, []])
    app, config = _graph(), _config()
    _start(app, config)
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": []}), config)
    questions = out["__interrupt__"][0].value["questions"]
    assert len(questions) == 2
    first, second = questions
    assert set(first) == {"id", "kind", "topic", "entry_id", "text"}
    assert first["kind"] == second["kind"] == "conflict"
    assert first["topic"] == first["topic"].lower() and 0 < len(first["topic"]) <= 40
    assert first["topic"].startswith("cut deploy time")
    assert first["entry_id"] == FACT
    assert second["topic"] == "conflict"
    assert second["entry_id"] is None
    ids = [q["id"] for q in questions] + [gap["id"]]
    assert len(set(ids)) == 3
    assert all(q["id"].startswith("c") for q in questions)


def test_conflict_questions_stay_within_the_question_cap(monkeypatch):
    findings = [_finding(f"Claim number {i}.", "conflict", ROLE, f"Question {i}?") for i in range(10)]
    Calls(monkeypatch, findings=[findings, []])
    app, config = _graph(), _config()
    out = _start(app, config)
    assert len(out["__interrupt__"][0].value["questions"]) == calls.MAX_QUESTIONS


# --- R4: what each call sees ------------------------------------------------------------------

def test_each_call_sees_the_right_entries(monkeypatch):
    fake = Calls(monkeypatch, selected=[ROLE, SKILL], questions=[_question()], scores=[BAD])
    app, config = _graph(), _config()
    _start(app, config)
    answered = _entry(NEW, "fact", "terraform", detail="Two years of Terraform.")
    app.invoke(Command(resume={"entries": _bank() + [answered], "declined_topics": [], "answer_ids": [NEW]}), config)

    everything = _ids(_bank())
    assert _ids(fake.seen("select")["entries"]) == everything
    assert _ids(fake.seen("gaps")["entries"]) == everything
    expected = {ROLE, SKILL, FACT, NEW}  # selected, plus a fact about a selected role, plus the new answer
    for n in (0, 1):
        # Rewrite, fact-check, and score see one bounded set, computed once per rewrite.
        assert _ids(fake.seen("rewrite", n)["entries"]) == expected
        assert fake.seen("fact_check", n)["entries"] == fake.seen("rewrite", n)["entries"]
        assert fake.seen("score", n)["entries"] == fake.seen("rewrite", n)["entries"]


def test_empty_selection_falls_back_to_the_whole_bank(monkeypatch):
    fake = Calls(monkeypatch, selected=[])
    _start(_graph(), _config())
    assert _ids(fake.seen("rewrite")["entries"]) == _ids(_bank())


def test_visitor_id_reaches_every_call(monkeypatch):
    fake = Calls(monkeypatch, scores=[BAD])
    _start(_graph(), _config())
    assert len(fake.log) == 8
    assert all(kw["visitor_id"] == VISITOR for _, kw in fake.log)
    assert all(kw.get("posting", POSTING) == POSTING for _, kw in fake.log)


# --- R9: rewrite notes ---------------------------------------------------------------------------

def test_rewrite_notes_combine_findings_declined_topics_and_advice(monkeypatch):
    claim = "Built billing APIs in Python."
    conflict = _finding(claim, "conflict", ROLE, "Which billing system?")
    untraceable = _finding("Led a team of 9.")
    fake = Calls(monkeypatch, questions=[_question("kubernetes")], findings=[[untraceable, conflict], []])
    app, config = _graph(), _config()
    _start(app, config)
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": ["kubernetes"]}), config)
    topic = out["__interrupt__"][0].value["questions"][0]["topic"]
    final = app.invoke(Command(resume={"entries": _bank(), "declined_topics": [topic]}), config)

    first, second = fake.seen("rewrite", 0)["notes"], fake.seen("rewrite", 1)["notes"]
    assert len(first) == 1 and "kubernetes" in first[0]
    joined = "\n".join(second)
    assert "Led a team of 9." in joined
    # The person declined the conflict question (an old-style payload names its topic): the bank stands, and the
    # claim is not treated as experience they lack.
    assert any(claim in line and "bank stands" in line for line in second)
    assert not any(claim in line and "no experience" in line for line in second)
    assert final["declined_topics"] == ["kubernetes"]
    assert any("kubernetes" in line and "no experience" in line for line in second)
    assert len(second) == 4  # two findings, one declined topic, one answer note


def test_rewrite_notes_carry_score_advice(monkeypatch):
    advice = {"match_score": 50, "good_enough": False,
              "advice": ["Lead with the billing work.", "Name Terraform where you used it."]}
    fake = Calls(monkeypatch, findings=[[_finding("Led a team of 9.")], []], scores=[advice])
    _start(_graph(), _config())
    notes = fake.seen("rewrite", 1)["notes"]
    assert any("Led a team of 9." in line for line in notes)
    assert any("Lead with the billing work." in line for line in notes)
    assert any("Name Terraform where you used it." in line for line in notes)
    assert fake.seen("rewrite", 0)["notes"] == []


def test_answered_conflict_note_says_the_bank_has_the_answer(monkeypatch):
    claim = "Built billing APIs in Python."
    fake = Calls(monkeypatch, findings=[[_finding(claim, "conflict", ROLE, "Which billing system?")], []])
    app, config = _graph(), _config()
    _start(app, config)
    app.invoke(Command(resume={"entries": _bank(), "declined_topics": []}), config)
    (line,) = fake.seen("rewrite", 1)["notes"]
    assert claim in line and "answered" in line


# --- R10: removal after the second rewrite ------------------------------------------------------------

def test_remove_claims_from_bullets_skills_and_summary():
    draft = {
        "summary": "Backend engineer with 9 years of Go. Ships Python services. Loves pager duty!",
        "roles": [
            {"entry_id": ROLE, "bullets": [_bullet("Built billing APIs in Python."), _bullet("Led a team of 9.")]},
            {"entry_id": OLD_ROLE, "bullets": [_bullet("Answered   tickets.", OLD_ROLE)]},
        ],
        "skills": [_bullet("Python", SKILL), _bullet("Kubernetes", SKILL)],
    }
    out, removed = graph.remove_claims(draft, [
        "Led a team of  9.", "Answered tickets.", "Kubernetes", "with 9 YEARS of go", "Led a team of 9.",
    ])
    assert removed == ["Led a team of  9.", "Answered tickets.", "Kubernetes", "with 9 YEARS of go"]
    assert [r["entry_id"] for r in out["roles"]] == [ROLE]  # the role left with no bullets is dropped
    assert [b["text"] for b in out["roles"][0]["bullets"]] == ["Built billing APIs in Python."]
    assert [s["text"] for s in out["skills"]] == ["Python"]
    assert out["summary"] == "Ships Python services. Loves pager duty!"
    assert draft["roles"][0]["bullets"][1]["text"] == "Led a team of 9."  # the input is not changed


def test_remove_claim_found_nowhere_drops_the_summary():
    out, removed = graph.remove_claims(_draft(), ["Won a Turing Award."])
    assert out["summary"] == ""
    assert removed == ["Won a Turing Award."]
    assert out["roles"] == _draft()["roles"]


def test_second_rewrite_removes_every_flagged_claim(monkeypatch):
    findings = [
        _finding("Cut deploy time from 40 to 12 minutes."),
        _finding("Python", "conflict", SKILL, "Which version?"),
        _finding("ships Python services"),
    ]
    Calls(monkeypatch, findings=[[], findings], scores=[BAD, BAD])
    out = _start(_graph(), _config())
    assert out["removed"] == ["Cut deploy time from 40 to 12 minutes.", "Python", "ships Python services"]
    assert out["draft"]["skills"] == []
    assert [b["text"] for b in out["draft"]["roles"][0]["bullets"]] == ["Built billing APIs in Python."]
    assert out["draft"]["summary"] == ""  # its only sentence held the claim


def test_good_enough_first_draft_still_drops_flagged_claims(monkeypatch):
    fake = Calls(monkeypatch, findings=[[_finding("Led a team of 9.")]],
                 drafts=[_draft(bullets=["Built billing APIs in Python.", "Led a team of 9."])])
    out = _start(_graph(), _config())
    assert fake.names().count("rewrite") == 1
    assert out["removed"] == ["Led a team of 9."]
    assert [b["text"] for b in out["draft"]["roles"][0]["bullets"]] == ["Built billing APIs in Python."]


# --- step summaries ---------------------------------------------------------------------------------------

def test_every_node_reports_a_step_summary(monkeypatch):
    claim = "Cut deploy time from 40 to 12 minutes."
    Calls(monkeypatch, questions=[_question("zephyrcorp tooling")],
          findings=[[_finding(claim, "conflict", FACT, "Was it 12 minutes or 15?")], []])
    app, config = _graph(), _config()
    updates = list(app.stream(graph.initial_state(POSTING, _bank(), visitor_id=VISITOR), config,
                              stream_mode="updates"))
    for _ in range(2):
        updates += list(app.stream(Command(resume={"entries": _bank(), "declined_topics": []}), config,
                                   stream_mode="updates"))
    steps = []
    for update in updates:
        for node, values in update.items():
            if node == "__interrupt__":
                continue
            step = values["last_step"]
            assert step["step"] == node
            assert step["summary"] and "\n" not in step["summary"]
            for visitor_text in ("Zephyrcorp", "zephyrcorp", "Terraform", "12 minutes", "billing"):
                assert visitor_text not in step["summary"]
            steps.append(node)
    assert steps == ["select", "find_gaps", "ask", "rewrite", "fact_check", "ask", "rewrite", "fact_check", "score",
                     "finish"]
    assert app.get_state(config).values["last_step"]["summary"]


def test_select_summary_counts_entries(monkeypatch):
    Calls(monkeypatch, selected=[ROLE, SKILL])
    out = _start(_graph(), _config())
    assert out["selected_ids"] == [ROLE, SKILL]
    assert out["initial_ids"] == [e["id"] for e in _bank()]
    app, config = _graph(), _config()
    first = next(iter(app.stream(graph.initial_state(POSTING, _bank(), visitor_id=VISITOR), config,
                                 stream_mode="updates")))
    assert first["select"]["last_step"] == {"step": "select", "summary": "Picked 2 of 6 entries"}


@pytest.mark.parametrize("kinds, summary", [
    ([], "No gaps found"),
    (["gap"], "1 gap"),
    (["gap", "gap"], "2 gaps"),
    (["number"], "1 missing number"),
    (["number", "gap"], "1 gap, 1 missing number"),
    (["number", "number", "gap", "gap", "gap"], "3 gaps, 2 missing numbers"),
    (["conflict", "number", "gap"], "1 gap, 1 missing number, 1 conflict"),
    (["conflict", "conflict"], "2 conflicts"),
])
def test_find_gaps_summary_is_worded_by_question_kind(kinds, summary):
    questions = [{"id": f"q{i}", "kind": k} for i, k in enumerate(kinds)]
    assert graph._questions_summary(questions) == summary


@pytest.mark.parametrize("questions, summary", [
    ([], "No gaps found"),
    ([{**_question("terraform")}], "1 gap"),
])
def test_find_gaps_step_carries_the_kind_summary(monkeypatch, questions, summary):
    Calls(monkeypatch, questions=questions)
    app, config = _graph(), _config()
    steps = {}
    for chunk in app.stream(graph.initial_state(POSTING, _bank(), visitor_id=VISITOR), config, stream_mode="updates"):
        steps.update({k: v["last_step"] for k, v in chunk.items() if isinstance(v, dict) and "last_step" in v})
    assert steps["find_gaps"] == {"step": "find_gaps", "summary": summary}


# --- the stretch input bound -----------------------------------------------------------------------------------

def test_input_bound_covers_the_bank_the_draft_room_and_the_posting():
    bank = _bank()
    bound = stretch.input_bound(bank, POSTING)
    block = calls.bank_block(bank)
    floor = len(block.encode()) + stretch._NOTES_ALLOWANCE + len(POSTING.encode()) + pricing.INPUT_OVERHEAD_TOKENS
    assert bound > floor
    assert stretch.input_bound(bank, POSTING * 50) > bound
    # A bigger bank grows the bound by at least what was added. Under the default cap (12000 characters) the bank
    # block never passes the notes allowance, so the draft room stays the notes allowance.
    assert settings.TAILOR_BANK_MAX_CHARS < stretch._NOTES_ALLOWANCE
    bigger = bank + [_entry(NEW, "project", "Another", detail="x" * 9_000)]
    big_block = calls.bank_block(bigger)
    assert NEW in big_block
    assert stretch.input_bound(bigger, POSTING) > len(big_block.encode()) + stretch._NOTES_ALLOWANCE
    assert stretch.input_bound(bigger, POSTING) > bound + 9_000
    # The bank term is capped at what a call can send, TAILOR_BANK_MAX_CHARS characters (Fix E round 2: whatever the
    # select step chose, so an entry that doesn't fit in bank order still counts up to the cap). Past it, more bank
    # adds almost nothing.
    huge = bigger + [_entry(uuid.uuid4().hex, "project", "Huge", detail="y" * 50_000)]
    ceiling = stretch.bank_ceiling(huge)
    assert settings.TAILOR_BANK_MAX_CHARS <= ceiling < settings.TAILOR_BANK_MAX_CHARS + 500  # a few JSON escapes
    assert stretch.input_bound(huge, POSTING) == (stretch.input_bound(bigger, POSTING)
                                                  + ceiling - stretch.bank_ceiling(bigger))
    huger = huge + [_entry(uuid.uuid4().hex, "project", "Huger", detail="w" * 50_000)]
    # Another 50,000 characters add only a few bytes (more of the cap's characters are now two-byte JSON escapes).
    assert 0 <= stretch.input_bound(huger, POSTING) - stretch.input_bound(huge, POSTING) < 50


# --- the production checkpointer ---------------------------------------------------------------------------------

@pytest.mark.django_db(transaction=True)
def test_pause_and_resume_through_the_postgres_saver(monkeypatch):
    """A pause and its resume in two separate saver connections, as two requests would make them."""
    from apps.ai.tailor import checkpoints

    question = _question("terraform")
    fake = Calls(monkeypatch, questions=[question])
    config = _config()
    with checkpoints.open_saver() as saver:
        out = _start(graph.build(saver), config)
    assert out["__interrupt__"][0].value == {"questions": [question]}
    with checkpoints.open_saver() as saver:
        app = graph.build(saver)
        assert app.get_state(config).next == ("ask",)
        out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": ["terraform"]}), config)
    assert fake.names() == ["select", "gaps", "rewrite", "fact_check", "score"]
    assert out["declined_topics"] == ["terraform"]
    assert out["draft"] == _draft()
    checkpoints.delete_thread(config["configurable"]["thread_id"])


# --- Fix B1: removal finds the right line ---------------------------------------------------------------------

def test_remove_claims_paraphrased_bullet_removes_that_bullet_not_the_summary():
    draft = _draft(bullets=["Built billing APIs in Python.", "Ran Kubernetes clusters for 40 services."])
    out, removed = graph.remove_claims(draft, ["Ran Kubernetes clusters"])
    assert [b["text"] for b in out["roles"][0]["bullets"]] == ["Built billing APIs in Python."]
    assert out["summary"] == draft["summary"]
    assert removed == ["Ran Kubernetes clusters"]


def test_remove_claims_paraphrase_of_a_summary_sentence_removes_that_sentence():
    draft = _draft(summary="Backend engineer who ships Python services. Ran Kubernetes for a global team.")
    out, _ = graph.remove_claims(draft, ["Managed Kubernetes for a global platform team"])
    assert out["summary"] == "Backend engineer who ships Python services."
    assert [b["text"] for b in out["roles"][0]["bullets"]] == ["Built billing APIs in Python.",
                                                              "Cut deploy time from 40 to 12 minutes."]


def test_an_eleventh_finding_after_the_last_rewrite_is_still_removed(monkeypatch):
    bullets = [f"Shipped feature number {i} to production." for i in range(12)]
    findings = [_finding(text) for text in bullets[:11]]
    Calls(monkeypatch, drafts=[_draft(bullets=bullets)], findings=[[], findings], scores=[BAD, BAD])
    out = _start(_graph(), _config())
    assert [b["text"] for b in out["draft"]["roles"][0]["bullets"]] == [bullets[11]]
    assert len(out["removed"]) == 11


def test_rewrite_notes_list_at_most_ten_findings(monkeypatch):
    findings = [_finding(f"Claim number {i}.") for i in range(15)]
    fake = Calls(monkeypatch, findings=[findings, []], scores=[BAD])
    _start(_graph(), _config())
    notes = fake.seen("rewrite", 1)["notes"]
    assert sum(1 for line in notes if line.startswith("Fact-check:")) == calls.MAX_FINDINGS


# --- Fix B3: what a declined answer means ---------------------------------------------------------------------

def test_declined_number_question_keeps_the_claim_without_a_figure(monkeypatch):
    question = _question("search speed", kind="number", entry_id=ROLE)
    fake = Calls(monkeypatch, questions=[question])
    app, config = _graph(), _config()
    _start(app, config)
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": [], "declined_ids": [question["id"]]}),
                     config)
    assert out["declined_topics"] == []
    notes = fake.seen("rewrite")["notes"]
    assert not any("no experience" in line for line in notes)
    (line,) = notes
    assert '"search speed" under "Backend Engineer"' in line
    assert "Do not add a new figure" in line and "keep every figure the bank already states" in line
    assert "qualitative" not in line  # "keep it qualitative" stripped a role's existing figures (live eval, Stage 3)
    assert out["answer_notes"] == [line]


def test_declined_number_question_without_a_topic_names_the_entry(monkeypatch):
    question = _question("", kind="number", entry_id=ROLE)
    fake = Calls(monkeypatch, questions=[question])
    app, config = _graph(), _config()
    _start(app, config)
    app.invoke(Command(resume={"entries": _bank(), "declined_topics": [], "declined_ids": [question["id"]]}), config)
    (line,) = fake.seen("rewrite")["notes"]
    assert line.startswith('The person has no figure for "Backend Engineer".')
    assert "keep every figure the bank already states" in line


def test_rewrite_prompt_keeps_stated_figures_when_a_figure_is_declined():
    assert "keep every figure the bank already states" in prompts.TAILOR_REWRITE
    assert "keep the entry's claim without a number" not in prompts.TAILOR_REWRITE


def test_declined_conflict_question_means_the_bank_stands(monkeypatch):
    claim = "Led a team of 8 engineers to rebuild the billing platform."
    fake = Calls(monkeypatch, findings=[[_finding(claim, "conflict", ROLE, "How many people did you lead?")], []])
    app, config = _graph(), _config()
    out = _start(app, config)
    (question,) = out["__interrupt__"][0].value["questions"]
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": [], "declined_ids": [question["id"]]}),
                     config)
    assert out["declined_topics"] == []
    notes = fake.seen("rewrite", 1)["notes"]
    assert not any("no experience" in line for line in notes)
    assert any(claim in line and "bank stands" in line for line in notes), notes
    assert not any("answered" in line for line in notes)


def test_declined_gap_question_by_id_is_a_declined_topic(monkeypatch):
    question = _question("kubernetes")
    fake = Calls(monkeypatch, questions=[question])
    app, config = _graph(), _config()
    _start(app, config)
    updates = list(app.stream(Command(resume={"entries": _bank(), "declined_ids": [question["id"]]}), config,
                              stream_mode="updates"))
    assert app.get_state(config).values["declined_topics"] == ["kubernetes"]
    assert any("kubernetes" in line and "no experience" in line for line in fake.seen("rewrite")["notes"])
    assert updates[0]["ask"]["last_step"]["summary"] == "Got answers to 0 of 1 question"


# --- Fix B5: one bounded set per rewrite ------------------------------------------------------------------------

def _big_bank():
    return [_entry(f"00000000-0000-4000-8000-{i:012d}", "role", f"Role {i}", organization="Org",
                   bullets=[f"Did thing {i}-{b} " + "x" * 120 for b in range(3)]) for i in range(300)]


def test_rewrite_fact_check_and_score_see_one_bounded_set_with_the_answers(monkeypatch):
    assert settings.TAILOR_BANK_MAX_CHARS == 12000  # the default, which 300 roles pass
    bank = _big_bank()
    question = _question("speed", kind="number", entry_id=bank[-1]["id"])
    fake = Calls(monkeypatch, selected=[], questions=[question], scores=[BAD])
    app, config = _graph(), _config()
    _start(app, config, bank)
    answer = _entry(NEW, "fact", "Figure for Role 299", detail="40% faster.", parent_id=bank[-1]["id"])
    app.invoke(Command(resume={"entries": bank + [answer], "declined_topics": [], "answer_ids": [NEW]}), config)
    for n in (0, 1):
        seen = [e["id"] for e in fake.seen("rewrite", n)["entries"]]
        assert seen == [e["id"] for e in fake.seen("fact_check", n)["entries"]]
        assert seen == [e["id"] for e in fake.seen("score", n)["entries"]]
        assert NEW in seen and bank[-1]["id"] in seen  # the answer, and its parent with it
        assert len(seen) < 301
        assert len(calls.bank_block(fake.seen("rewrite", n)["entries"])) <= settings.TAILOR_BANK_MAX_CHARS


# --- Fix E1: the bank cap holds after a pause -------------------------------------------------------------------

TERRAFORM_ANSWER = "Two years of Terraform for three AWS accounts."


def _grown_bank():
    """The bank after a pause in which it grew far past TAILOR_BANK_MAX_CHARS by other means (a refill from a résumé,
    hand edits), plus the one fact the person's answer saved (parentless, so it sorts last)."""
    grown = [_entry(f"00000000-0000-4000-9000-{i:012d}", "project", f"Side project {i}", detail="z" * 900)
             for i in range(40)]
    answer = _entry(NEW, "fact", "Terraform", detail=TERRAFORM_ANSWER)
    return _bank() + grown + [answer]


def _reserving_ask(monkeypatch, replies):
    """Replace only `calls._ask`, so every request is built as in production, and price each one as `service._call`
    reserves it (one attempt at the step's model with its full reply cap). Returns the log: (step, content, micros)."""
    sent = []

    def ask(step, *, sonnet, system, schema, content, visitor_id):
        output_config = {"effort": settings.TAILOR_EFFORT[step], **service._json_format(schema)}
        bound = pricing.input_token_bound(system=system, messages=[{"role": "user", "content": content}],
                                          output_config=output_config)
        sent.append((step, content, _one(step, bound)))
        return replies[step]

    monkeypatch.setattr(calls, "_ask", ask)
    return sent


def _answered(questions):
    """The run layer's resume payload for these questions, the first answered (it saved NEW), the rest declined."""
    first, *rest = questions
    recorded = {first["id"]: runs.answer_record(first, True, TERRAFORM_ANSWER, NEW)}
    recorded |= {q["id"]: runs.answer_record(q, False, "", None) for q in rest}
    return recorded, runs.payload_from(questions, recorded, _grown_bank())


@pytest.mark.parametrize("selected", [(), (ROLE, SKILL)])
def test_entries_added_during_a_pause_are_bounded_and_only_the_answer_is_kept(monkeypatch, selected):
    assert settings.TAILOR_BANK_MAX_CHARS == 12000
    question = _question("terraform")
    fake = Calls(monkeypatch, selected=selected, questions=[question], scores=[BAD])
    app, config = _graph(), _config()
    _start(app, config)
    _, payload = _answered([question])
    assert payload["answer_ids"] == [NEW]
    assert len(calls._render(payload["entries"])) > 3 * settings.TAILOR_BANK_MAX_CHARS
    app.invoke(Command(resume=payload), config)
    for n in (0, 1):
        for step in ("rewrite", "fact_check", "score"):
            seen = fake.seen(step, n)["entries"]
            assert len(calls._render(seen)) <= settings.TAILOR_BANK_MAX_CHARS, (step, n)
            assert NEW in _ids(seen), (step, n)


def test_the_price_after_a_pause_covers_what_the_calls_send(monkeypatch):
    """The real five calls (only `calls._ask` is replaced, so every request is built as in production), each priced as
    `service._call` reserves it: the bank they send stays within the cap and holds the answer, and the stretch price
    from the paused snapshot is at least the sum of what the calls reserve."""
    replies = {
        "select": {"entry_ids": []},
        "gaps": {"questions": [{"kind": "gap", "topic": "terraform", "entry_id": None,
                                "text": "The posting asks for Terraform. Have you used it?"}]},
        "rewrite": {"summary": "Backend engineer who ships Python services.",
                    "roles": [{"entry_id": ROLE, "bullets": [{"text": "Built billing APIs in Python.",
                                                              "entry_ids": [ROLE]}]}],
                    "skills": [{"text": "Terraform", "entry_ids": [NEW]}]},
        "fact_check": {"findings": []},
        "score": BAD,
    }
    sent = _reserving_ask(monkeypatch, replies)
    app, config = _graph(), _config()
    out = _start(app, config)
    questions = out["__interrupt__"][0].value["questions"]
    snap = app.get_state(config)
    recorded, payload = _answered(questions)
    price = stretch.cost_of(stretch.stretch_from(snap), stretch.input_bound(
        _grown_bank(), POSTING, answer_ids=runs.answer_entry_ids(recorded)))
    sent.clear()
    app.invoke(Command(resume=payload), config)
    assert tuple(step for step, _, _ in sent) == AFTER_GAP_PAUSE
    for step, content, _ in sent:
        bank = content[0]["text"]
        assert len(bank) <= settings.TAILOR_BANK_MAX_CHARS, step
        assert f"[entry:{NEW}]" in bank and TERRAFORM_ANSWER in bank, step
    assert price >= sum(cost for _, _, cost in sent)


def test_a_checkpoint_from_before_answer_ids_bounds_every_new_entry():
    """An old checkpoint has no `answer_ids`: nothing is kept past the cap, so it fails toward the cap."""
    bank = _grown_bank()
    legacy = {"entries": bank, "initial_ids": [e["id"] for e in _bank()], "selected_ids": [ROLE, SKILL],
              "shown_ids": []}
    assert graph._answer_ids(legacy) == []
    assert len(calls._render(graph._cycle_entries(legacy))) <= settings.TAILOR_BANK_MAX_CHARS
    # Answer ids no longer in the bank (the person deleted the fact) are not kept either.
    assert graph._answer_ids({**legacy, "answer_ids": [NEW, "gone"]}) == [NEW]


def test_answer_ids_add_up_over_pauses(monkeypatch):
    claim = "Cut deploy time from 40 to 12 minutes."
    Calls(monkeypatch, questions=[_question("terraform")],
          findings=[[_finding(claim, "conflict", FACT, "Was it 12 minutes or 15?")], []])
    app, config = _graph(), _config()
    _start(app, config)
    first = _entry(NEW, "fact", "Terraform", detail=TERRAFORM_ANSWER)
    app.invoke(Command(resume={"entries": _bank() + [first], "answer_ids": [NEW]}), config)
    second = _entry(OTHER_FACT + "0", "fact", "Correction", detail="It was 15.", parent_id=ROLE)
    app.invoke(Command(resume={"entries": _bank() + [first, second], "answer_ids": [second["id"]]}), config)
    assert app.get_state(config).values["answer_ids"] == [NEW, second["id"]]


def test_a_new_fact_reaches_the_rewrite_with_its_parent(monkeypatch):
    question = _question("tickets", kind="number", entry_id=OLD_ROLE)
    fake = Calls(monkeypatch, selected=[ROLE, SKILL], questions=[question])
    app, config = _graph(), _config()
    _start(app, config)
    answer = _entry(NEW, "fact", "Figure for Support Engineer", detail="30 a day.", parent_id=OLD_ROLE)
    app.invoke(Command(resume={"entries": _bank() + [answer], "declined_topics": [], "answer_ids": [NEW]}), config)
    assert {NEW, OLD_ROLE} <= _ids(fake.seen("rewrite")["entries"])


# --- Fix B round 2 ----------------------------------------------------------------------------------------------

def test_declined_ids_decide_alone_when_present(monkeypatch):
    gap, number = _question("search"), _question("search", kind="number", entry_id=ROLE)
    fake = Calls(monkeypatch, questions=[gap, number])
    app, config = _graph(), _config()
    _start(app, config)
    # The gap is declined; the number question (same topic) was answered.
    app.invoke(Command(resume={"entries": _bank(), "declined_topics": ["search"], "declined_ids": [gap["id"]]}),
               config)
    state = app.get_state(config).values
    assert state["declined_topics"] == ["search"]
    assert state["answer_notes"] == []  # no "no figure" note for the answered number question
    assert not any("figure" in line for line in fake.seen("rewrite")["notes"])


# --- Fix C5: why the input bound holds -------------------------------------------------------------------------

def test_the_draft_room_is_bytes_against_a_reply_capped_in_tokens():
    """A small bank can write a draft bigger than its own bank block, so the room for the draft isn't sized from the
    draft. It holds because it is counted in bytes (one token is at least one byte) and is never less than the notes
    allowance, which is several times the most tokens a rewrite can reply with."""
    assert stretch._NOTES_ALLOWANCE >= 4 * settings.TAILOR_MAX_TOKENS["rewrite"]
    small = [_entry(ROLE, "role", "Backend Engineer", organization="Northwind")]
    block = len(calls.bank_block(small).encode())
    assert block < settings.TAILOR_MAX_TOKENS["rewrite"]  # the draft can outgrow this bank's block...
    # ...and the bound still has room for the notes allowance (in bytes) on top of the bank and the posting.
    assert stretch.input_bound(small, POSTING) > stretch._NOTES_ALLOWANCE + block + len(POSTING.encode())


# --- Fix E round 2, I1: the price doesn't depend on what the select step chose -------------------------------------

ROLE_A, ROLE_B, ROLE_C, ROLE_R, PROJECT_C = (f"{n * 8}-aaaa-4aaa-8aaa-aaaaaaaaaaaa" for n in "abcde")
WORDS = ["deploy", "déploiement"]  # ASCII, and two-byte characters: the cut is in characters, the price in bytes


def _words(n, word):
    return " ".join([word] * (n // (len(word) + 1) + 1))[:n]


def _big(id, kind, title, word, bullets, size, detail):
    return _entry(id, kind, title, organization="Northwind", bullets=[_words(size, word)] * bullets,
                  detail=_words(detail, word))


def _three_roles(word):
    """The reviewer's bank: roles of about 7,100, 5,000 and 6,700 characters. In bank order the first fills the cap
    alone; the second and third fit together, so a selection of those two sends far more than the first."""
    return [_big(ROLE_A, "role", "Role A", word, 12, 500, 1000), _big(ROLE_B, "role", "Role B", word, 9, 480, 600),
            _big(ROLE_C, "role", "Role C", word, 12, 480, 800)]


def _replies(word, *, gaps, roles, bullets, skills, summary, skill_entry):
    """The five calls' replies, with a draft near the room the price allows it (about 11,000 bytes in ASCII, under
    `_DRAFT_BYTES_PER_TOKEN` times the rewrite cap), ten findings, and three advice lines: the rewrite notes and
    the fact-check's draft both near their allowances."""
    texts = [f"{_words(470, word)} {i}." for i in range(bullets)]
    draft = {"summary": _words(summary, word) + ".",
             "roles": [{"entry_id": r, "bullets": [{"text": t, "entry_ids": [r]} for t in texts]} for r in roles],
             "skills": [{"text": f"{_words(54, word)} {i}", "entry_ids": [skill_entry]} for i in range(skills)]}
    return {
        "select": {"entry_ids": list(roles) + [skill_entry]},
        "gaps": {"questions": gaps},
        "rewrite": draft,
        "fact_check": {"findings": [{"claim": t, "ref": f"b{i + 1}", "problem": "untraceable", "entry_id": None,
                                     "question": ""} for i, t in enumerate(texts[:10])]},
        "score": {"match_score": 40, "good_enough": False, "advice": [_words(200, word)] * 3},
    }


def _assert_covered(bound, planned, sent):
    """Every call the stretch made reserved no more than its priced share, and the stretch no more than its price."""
    made = tuple(step for step, _, _ in sent)
    assert made == planned[len(planned) - len(made):]  # an injected select step makes no request
    for step, _, reserved in sent:
        assert stretch.call_micros(step, bound) >= reserved, step
    assert stretch.cost_of(planned, bound) >= sum(cost for _, _, cost in sent)


GAP = {"kind": "gap", "topic": "terraform", "entry_id": None, "text": "Have you used Terraform?"}


def _resume_with_the_answer(app, config, out, bank):
    """Answer the pause's one question (the answer is NEW), and return the price bound from the paused snapshot."""
    (question,) = out["__interrupt__"][0].value["questions"]
    snap = app.get_state(config)
    grown = bank + [_entry(NEW, "fact", "Terraform", detail=TERRAFORM_ANSWER)]
    recorded = {question["id"]: runs.answer_record(question, True, TERRAFORM_ANSWER, NEW)}
    bound = stretch.input_bound(grown, POSTING, answer_ids=runs.answer_entry_ids(recorded))
    return snap, bound, runs.payload_from([question], recorded, grown)


@pytest.mark.parametrize("word", WORDS)
def test_the_price_covers_every_call_whatever_the_select_step_chose(monkeypatch, word):
    """The reviewer's reproduction: the select step's choice is injected (the real step can only choose what it saw,
    see the next test for a way to get there), so the graph bounds roles B and C first."""
    bank = _three_roles(word)
    assert [e["id"] for e in calls._bounded(bank)] == [ROLE_A]
    assert [e["id"] for e in calls._bounded(bank, selected_ids=[ROLE_B, ROLE_C])] == [ROLE_B, ROLE_C]
    replies = _replies(word, gaps=[], roles=(ROLE_B, ROLE_C), bullets=9, skills=10, summary=300, skill_entry=ROLE_B)
    monkeypatch.setattr(calls, "select_entries",
                        lambda entries, posting, *, visitor_id: {"entry_ids": [ROLE_B, ROLE_C]})

    sent = _reserving_ask(monkeypatch, replies)  # from the start, straight through
    app, config = _graph(), _config()
    snap = app.get_state(config)
    bound = stretch.input_bound(bank, POSTING)
    assert "__interrupt__" not in _start(app, config, bank)
    _assert_covered(bound, stretch.stretch_from(snap), sent)

    sent = _reserving_ask(monkeypatch, {**replies, "gaps": {"questions": [GAP]}})  # after a gap pause
    app, config = _graph(), _config()
    snap, bound, payload = _resume_with_the_answer(app, config, _start(app, config, bank), bank)
    sent.clear()
    app.invoke(Command(resume=payload), config)
    _assert_covered(bound, stretch.stretch_from(snap), sent)


@pytest.mark.parametrize("word", WORDS)
def test_the_price_covers_every_call_when_a_large_role_arrives_during_a_pause(monkeypatch, word):
    """Reachable with the real select step: it picks a small role and two projects (the whole bank fits). During the
    pause the person adds a large role, which sorts ahead of the projects, so the bank cut in bank order is that role,
    while the graph still bounds the selected entries first."""
    small = _big(ROLE_R, "role", "Role R", word, 1, 200, 0)
    bank = [small, _big(PROJECT, "project", "Project B", word, 9, 480, 600),
            _big(PROJECT_C, "project", "Project C", word, 11, 480, 700)]
    assert calls._bounded(bank) == bank  # the select step sees, and may choose, all three
    replies = _replies(word, gaps=[], roles=(ROLE_R,), bullets=12, skills=30, summary=900, skill_entry=PROJECT)
    replies["select"] = {"entry_ids": [ROLE_R, PROJECT, PROJECT_C]}

    sent = _reserving_ask(monkeypatch, replies)  # from the start, straight through
    app, config = _graph(), _config()
    snap = app.get_state(config)
    bound = stretch.input_bound(bank, POSTING)
    assert "__interrupt__" not in _start(app, config, bank)
    _assert_covered(bound, stretch.stretch_from(snap), sent)

    sent = _reserving_ask(monkeypatch, {**replies, "gaps": {"questions": [GAP]}})  # after a gap pause
    app, config = _graph(), _config()
    out = _start(app, config, bank)
    grown = [small, _big(ROLE_A, "role", "Role A", word, 12, 500, 1000)] + bank[1:]  # added by hand while paused
    snap, bound, payload = _resume_with_the_answer(app, config, out, grown)
    assert ROLE_A in _ids(calls._bounded(payload["entries"], keep_ids=[NEW]))  # in bank order, A crowds them out
    assert PROJECT not in _ids(calls._bounded(payload["entries"], keep_ids=[NEW]))
    sent.clear()
    app.invoke(Command(resume=payload), config)
    assert all(PROJECT in content[0]["text"] for step, content, _ in sent)  # but the calls send the projects
    _assert_covered(bound, stretch.stretch_from(snap), sent)


@pytest.mark.parametrize("word", WORDS)
def test_a_continue_after_the_bank_shrank_is_priced_on_the_checkpoints_bank(monkeypatch, word):
    """Round 3: the stream drops after the first rewrite of a resumed run, and the person then deletes most of the
    bank. The continue (no resume) runs on the bank saved in the checkpoint, so `preflight_micros` prices that, not
    the smaller current bank; a resume at `ask` is still priced on the current bank (its payload carries it)."""
    small = _big(ROLE_R, "role", "Role R", word, 1, 200, 0)
    bank = [small, _big(PROJECT, "project", "Project B", word, 9, 480, 600),
            _big(PROJECT_C, "project", "Project C", word, 11, 480, 700)]
    replies = _replies(word, gaps=[GAP], roles=(ROLE_R,), bullets=12, skills=30, summary=900, skill_entry=PROJECT)
    replies["select"] = {"entry_ids": [ROLE_R, PROJECT, PROJECT_C]}
    sent = _reserving_ask(monkeypatch, replies)
    app, config = _graph(), _config()
    snap, _, payload = _resume_with_the_answer(app, config, _start(app, config, bank), bank)
    answer_ids = payload["answer_ids"]
    shrunk = [small]  # what is left of the bank once the person deleted the projects (and their answer)
    # At the pause the payload brings the current bank, so the current bank is what is priced.
    assert stretch.preflight_micros(snap, shrunk, POSTING, answer_ids=answer_ids) == stretch.cost_of(
        stretch.stretch_from(snap), stretch.input_bound(shrunk, POSTING, answer_ids=answer_ids))

    for update in app.stream(Command(resume=payload), config, stream_mode="updates"):
        if "rewrite" in update:
            break  # the connection drops after the first rewrite
    dropped = app.get_state(config)
    assert dropped.next == ("fact_check",)
    price = stretch.preflight_micros(dropped, shrunk, POSTING, answer_ids=answer_ids)
    sent.clear()
    for _ in app.stream(None, config, stream_mode="updates"):
        pass
    planned = stretch.stretch_from(dropped)
    assert tuple(step for step, _, _ in sent) == planned
    assert all(PROJECT in content[0]["text"] for _, content, _ in sent)  # the calls still send the old bank
    assert price >= sum(cost for _, _, cost in sent)
    bound = max(stretch.input_bound(shrunk, POSTING, answer_ids=answer_ids),
                stretch.input_bound(bank, POSTING, answer_ids=answer_ids))
    _assert_covered(bound, planned, sent)
    assert price > stretch.cost_of(planned, stretch.input_bound(shrunk, POSTING, answer_ids=answer_ids))


def test_preflight_micros_of_a_finished_or_new_run():
    assert stretch.preflight_micros(_snapshot((), done=("finish",), rewrites=2), _bank(), POSTING) == 0
    new = StateSnapshot(values={}, next=(), config={"configurable": {"thread_id": "t"}}, metadata=None,
                        created_at=None, parent_config=None, tasks=(), interrupts=())
    assert stretch.preflight_micros(new, _bank(), POSTING) == stretch.cost_of(
        FROM_START, stretch.input_bound(_bank(), POSTING))


def test_bank_ceiling_is_the_most_a_call_can_send(settings):
    for word in ("deploy", "déploiement", "配置"):
        bank = _three_roles(word)
        ceiling = stretch.bank_ceiling(bank)
        for subset in (bank[:1], bank[1:], [bank[0], bank[2]], bank):
            block = calls._render(calls._bounded(subset))
            assert stretch._json_size(block) <= ceiling, (word, len(subset))
    small = _bank()  # a bank under the cap: the whole bank, no more (each "<" priced as the three-byte "‹")
    block = calls.bank_block(small)
    assert stretch.bank_ceiling(small) == stretch._json_size(block) + 2 * block.count("<")


# --- Fix E7: the draft room follows the rewrite cap -------------------------------------------------------------

def test_the_draft_room_grows_with_a_rewrite_cap_past_the_notes_allowance(monkeypatch, settings):
    """`TAILOR_MAX_TOKENS_REWRITE` has no upper limit, so the draft room is sized from it (four bytes per token), not
    only from the notes allowance: with a cap far past the allowance, the price grows, and a fact-check carrying a
    draft that long (at three bytes per token, rendered with labels and citations) is still covered."""
    small = [_entry(ROLE, "role", "Backend Engineer", organization="Northwind")]
    base = stretch.input_bound(small, POSTING)
    base_price = stretch.cost_micros("ask", 0, base)
    cap = 4 * stretch._NOTES_ALLOWANCE  # 50,000 tokens
    settings.TAILOR_MAX_TOKENS = {**settings.TAILOR_MAX_TOKENS, "rewrite": cap}
    bound = stretch.input_bound(small, POSTING)
    assert bound - base >= stretch._DRAFT_BYTES_PER_TOKEN * cap - stretch._NOTES_ALLOWANCE
    assert stretch.cost_micros("ask", 0, bound) > base_price

    text = ("Shipped a billing service " * 20)[:480]
    draft = {"summary": "", "skills": [],
             "roles": [{"entry_id": ROLE, "bullets": [{"text": text, "entry_ids": [ROLE]}] * (3 * cap // 480)}]}
    sent = _reserving_ask(monkeypatch, {"fact_check": {"findings": []}})
    calls.fact_check(small, draft, visitor_id=None)
    ((_, content, reserved),) = sent
    assert len(content[1]["text"].encode()) >= 3 * cap  # the draft as sent: at least three bytes per token
    assert stretch.call_micros("fact_check", bound) >= reserved


# --- Fix C round 4: what runs next, from a snapshot ------------------------------------------------------------

class _Killed(BaseException):
    """A hard kill (SIGKILL, OOM) while LangGraph saves a checkpoint."""


class _KillingSaver(InMemorySaver):
    """Dies while saving the checkpoint after the first rewrite: that rewrite's writes are saved, its checkpoint not."""

    armed = True

    def put(self, config, checkpoint, metadata, new_versions):
        if self.armed and checkpoint["channel_values"].get("rewrites") == 1:
            raise _Killed()
        return super().put(config, checkpoint, metadata, new_versions)


def test_stretch_from_a_thread_killed_after_its_first_rewrite(monkeypatch):
    fake = Calls(monkeypatch, scores=[BAD])
    saver = _KillingSaver()
    app, config = graph.build(saver), _config()
    with pytest.raises(_Killed):
        app.invoke(graph.initial_state(POSTING, _bank(), visitor_id=VISITOR), config, durability="sync")
    snap = app.get_state(config)
    # `next` leaves out a task whose writes were saved: the rewrite already ran, and the values hold its writes.
    assert snap.next == () and [t.name for t in snap.tasks] == ["rewrite"] and snap.values["rewrites"] == 1
    expected = ("fact_check", "score", "rewrite", "fact_check", "score")
    assert stretch.stretch_from(snap) == expected
    assert stretch.cost_of(stretch.stretch_from(snap), 9_000) == sum(_one(s, 9_000) for s in expected)
    saver.armed = False
    fake.log.clear()
    app.invoke(None, config)
    assert tuple(fake.names()) == expected  # what really ran after the restart


def test_stretch_from_a_thread_that_never_started_prices_the_whole_run(monkeypatch):
    fake = Calls(monkeypatch, scores=[BAD])
    app, config = _graph(), _config()
    snap = app.get_state(config)
    assert snap.created_at is None and snap.next == ()  # no checkpoint at all: a new run
    assert stretch.stretch_from(snap) == FROM_START
    _start(app, config)
    assert tuple(fake.names()) == FROM_START


def test_stretch_from_a_paused_and_a_finished_graph(monkeypatch):
    Calls(monkeypatch, questions=[_question()], scores=[BAD])
    app, config = _graph(), _config()
    _start(app, config)
    assert stretch.stretch_from(app.get_state(config)) == AFTER_GAP_PAUSE
    app.invoke(Command(resume={"entries": _bank(), "declined_topics": [], "declined_ids": []}), config)
    done = app.get_state(config)
    assert done.next == () and done.created_at is not None
    assert stretch.stretch_from(done) == ()


def _snapshot(next_nodes, done=(), rewrites=0):
    """A snapshot with a saved checkpoint, `next_nodes` to run, and `done` tasks whose writes were saved."""
    config = {"configurable": {"thread_id": "t", "checkpoint_ns": "", "checkpoint_id": "c-1"}}
    tasks = tuple(PregelTask(f"t-{n}", n, (), result={}) for n in done)
    return StateSnapshot(values={"rewrites": rewrites}, next=next_nodes, config=config, metadata=None,
                         created_at="2026-12-07T00:00:00+00:00", parent_config=None, tasks=tasks, interrupts=())


def test_stretch_from_each_finished_node():
    at_check = _snapshot(("fact_check",), rewrites=1)
    assert stretch.stretch_from(at_check) == ("fact_check", "score") + AFTER_CONFLICT_PAUSE
    assert stretch.stretch_from(_snapshot((), done=("__start__",))) == FROM_START
    assert stretch.stretch_from(_snapshot((), done=("select",))) == FROM_START[1:]
    assert stretch.stretch_from(_snapshot((), done=("find_gaps",))) == AFTER_GAP_PAUSE
    assert stretch.stretch_from(_snapshot((), done=("ask",), rewrites=1)) == AFTER_CONFLICT_PAUSE
    assert stretch.stretch_from(_snapshot((), done=("rewrite",), rewrites=2)) == ("fact_check", "score")
    assert stretch.stretch_from(_snapshot((), done=("fact_check",), rewrites=1)) == ("score",) + AFTER_CONFLICT_PAUSE
    assert stretch.stretch_from(_snapshot((), done=("score",), rewrites=1)) == AFTER_CONFLICT_PAUSE
    assert stretch.stretch_from(_snapshot((), done=("score",), rewrites=2)) == ()
    assert stretch.stretch_from(_snapshot((), done=("finish",), rewrites=2)) == ()
    with pytest.raises(ValueError):
        stretch.stretch_from(_snapshot((), done=("rewrite", "score")))


# --- PR #82 review: when the claims were removed, and the conflicts an answer fixed ------------------------------

def test_finish_records_a_removal_after_the_score(monkeypatch):
    """The score saw the claims only when `finish` removed them (a good-enough first draft)."""
    Calls(monkeypatch, findings=[[_finding("Led a team of 9.")]],
          drafts=[_draft(bullets=["Built billing APIs in Python.", "Led a team of 9."])])
    out = _start(_graph(), _config())
    assert out["removed"] == ["Led a team of 9."] and out["removed_after_score"] is True


def test_a_removal_after_the_last_rewrite_comes_before_the_score(monkeypatch):
    """After the last rewrite, `fact_check` removes the claims and `score` grades the draft without them."""
    fake = Calls(monkeypatch, findings=[[], [_finding("Cut deploy time from 40 to 12 minutes.")]], scores=[BAD, BAD])
    out = _start(_graph(), _config())
    assert out["removed"] == ["Cut deploy time from 40 to 12 minutes."] and out["removed_after_score"] is False
    scored = [b["text"] for r in fake.seen("score", 1)["draft"]["roles"] for b in r["bullets"]]
    assert "Cut deploy time from 40 to 12 minutes." not in scored


def test_nothing_removed_records_no_removal_after_the_score(monkeypatch):
    Calls(monkeypatch)
    out = _start(_graph(), _config())
    assert out["removed"] == [] and out["removed_after_score"] is False


def test_an_answered_conflict_question_is_kept_as_fixed(monkeypatch):
    """The last fact-check replaces `findings`, so the conflicts an answer settled are kept apart, in `fixed`."""
    claim = "Cut deploy time from 40 to 12 minutes."
    Calls(monkeypatch, findings=[[_finding(claim, "conflict", FACT, "Was it 12 minutes or 15?")], []])
    app, config = _graph(), _config()
    out = _start(app, config)
    (question,) = out["__interrupt__"][0].value["questions"]
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": [], "declined_ids": []}), config)
    assert out["findings"] == []  # the last fact-check found nothing: the question_id is gone from here
    assert out["fixed"] == [{"claim": claim, "question": "Was it 12 minutes or 15?", "question_id": question["id"],
                             "topic": question["topic"]}]


def test_a_declined_conflict_question_is_not_fixed(monkeypatch):
    claim = "Cut deploy time from 40 to 12 minutes."
    Calls(monkeypatch, findings=[[_finding(claim, "conflict", FACT, "Was it 12 minutes or 15?")], []])
    app, config = _graph(), _config()
    out = _start(app, config)
    (question,) = out["__interrupt__"][0].value["questions"]
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": [], "declined_ids": [question["id"]]}),
                     config)
    assert out["fixed"] == []


def test_an_answered_gap_question_is_not_a_fixed_claim(monkeypatch):
    Calls(monkeypatch, questions=[_question("terraform")])
    app, config = _graph(), _config()
    _start(app, config)
    out = app.invoke(Command(resume={"entries": _bank(), "declined_topics": [], "declined_ids": []}), config)
    assert out["fixed"] == []


def test_fixed_from_an_old_checkpoint_starts_empty_and_adds_up(monkeypatch):
    """A run checkpointed before `fixed` existed has no such key: `ask` starts from none and adds the new ones."""
    claim = "Built billing APIs in Python."
    finding = {**_finding(claim, "conflict", ROLE, "Which billing system?"), "question_id": "c1-1",
               "topic": "built billing apis in python."}
    question = {"id": "c1-1", "kind": "conflict", "topic": finding["topic"], "entry_id": ROLE,
                "text": "Which billing system?"}
    earlier = {"claim": "Python", "question": "Which version?", "question_id": "c0-1", "topic": "python"}

    def ask_with(state):
        monkeypatch.setattr(graph, "interrupt", lambda value: {"entries": _bank(), "declined_ids": []})
        return graph.ask(state)

    old = {"entries": _bank(), "questions": [question], "findings": [finding]}  # no "fixed" key
    assert ask_with(old)["fixed"] == [{"claim": claim, "question": "Which billing system?", "question_id": "c1-1",
                                       "topic": finding["topic"]}]
    again = ask_with({**old, "fixed": [earlier]})["fixed"]
    assert [f["question_id"] for f in again] == ["c0-1", "c1-1"]
    assert [f["question_id"] for f in ask_with({**old, "fixed": again})["fixed"]] == ["c0-1", "c1-1"]  # once each
