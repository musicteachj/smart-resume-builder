from apps.bank.models import BankEntry
from apps.demo.sample import SAMPLE_CONTENT
from apps.demo.sample_tailoring import (
    SAMPLE_ANSWERS,
    SAMPLE_BANK_EXTRA,
    SAMPLE_JOB_POSTING,
    TOPIC_ALIASES,
    seed_bank,
    suggested_answer,
)
from apps.resumes.models import Resume


def _seeded(guest):
    resume = Resume.objects.create(user=guest, title="s", content=SAMPLE_CONTENT)
    return seed_bank(guest, resume)


def test_suggested_answer_matches_by_key_only(guest, user):
    entries = _seeded(guest)
    speedup = next(e for e in entries if e.seed_key == "proj-pipeline-speedup")
    skill = next(e for e in entries if e.kind == "skill")
    q = {"id": "q", "kind": "gap", "topic": "Terraform", "entry_id": None, "text": "?"}
    assert suggested_answer(q, guest) == SAMPLE_ANSWERS["topic:terraform"]
    assert suggested_answer({**q, "topic": "kubernetes"}, guest) is None
    number = {"id": "n", "kind": "number", "topic": "latency", "entry_id": str(speedup.id), "text": "?"}
    assert suggested_answer(number, guest) == SAMPLE_ANSWERS["number:proj-pipeline-speedup"]
    assert suggested_answer({**number, "entry_id": str(skill.id)}, guest) is None
    assert suggested_answer({**number, "entry_id": "not-a-uuid"}, guest) is None
    assert suggested_answer(q, user) is None
    assert suggested_answer(number, user) is None


def test_gap_topics_match_whole_normalized_aliases_only(guest):
    q = {"id": "q", "kind": "gap", "entry_id": None, "text": "?"}
    answer = SAMPLE_ANSWERS["topic:terraform"]
    for topic in ["Terraform", "terraform experience.", "Infrastructure-as-Code", "IaC", "  Terraform   IaC "]:
        assert suggested_answer({**q, "topic": topic}, guest) == answer, topic
    for topic in ["terraform cloud migration", "iac tooling at scale", "", "kubernetes"]:
        assert suggested_answer({**q, "topic": topic}, guest) is None, topic


def test_conflict_questions_on_the_plausible_cited_entries_get_answers(guest):
    entries = {e.seed_key: e for e in _seeded(guest)}
    for key in ["role-brightwell", "fact-oncall", "proj-release-radar"]:
        q = {"id": "c", "kind": "conflict", "topic": "x", "entry_id": str(entries[key].id), "text": "?"}
        assert suggested_answer(q, guest) == SAMPLE_ANSWERS[f"conflict:{key}"]


def test_the_number_target_has_no_figure_in_the_bank(guest):
    entries = {e.seed_key: e for e in _seeded(guest)}
    vague = entries["proj-pipeline-speedup"]
    assert not any(c.isdigit() for c in " ".join([vague.title, vague.detail, *vague.bullets]))
    assert "deploy" in SAMPLE_JOB_POSTING.lower() and "numbers" in SAMPLE_JOB_POSTING
    for key, e in entries.items():
        if key != vague.seed_key:
            text = " ".join([e.detail, *e.bullets]).lower()
            assert "deploy time" not in text and "minutes to" not in text.replace("45 to 20 minutes", "")


def test_sample_posting_mentions_a_gap_absent_from_bank(guest):
    assert "terraform" in SAMPLE_JOB_POSTING.lower()
    _seeded(guest)
    for e in BankEntry.objects.filter(user=guest):
        text = " ".join([e.title, e.organization, e.detail, *e.bullets, *e.tags]).lower()
        assert "terraform" not in text
    assert "terraform" in SAMPLE_ANSWERS["topic:terraform"].lower()
    assert len(SAMPLE_JOB_POSTING) < 8_000


def test_every_answer_key_points_at_a_seed_entry(guest):
    keys = {e.seed_key for e in _seeded(guest)}
    for key in SAMPLE_ANSWERS:
        kind, _, rest = key.partition(":")
        assert kind in ("topic", "number", "conflict"), key
        if kind == "topic":
            assert key in TOPIC_ALIASES, key
        else:
            assert rest in keys, key


def test_an_answer_is_only_suggested_for_its_own_kind_of_question(guest):
    """Stage fix item 6: the figure for the speedup answers a number question, never a conflict question about the
    same entry; a correction answers a conflict question, never a number question."""
    entries = {e.seed_key: e for e in _seeded(guest)}
    speedup, brightwell = str(entries["proj-pipeline-speedup"].id), str(entries["role-brightwell"].id)
    conflict = {"id": "c", "kind": "conflict", "topic": "x", "entry_id": speedup, "text": "?"}
    assert suggested_answer(conflict, guest) is None
    number = {"id": "n", "kind": "number", "topic": "team size", "entry_id": brightwell, "text": "?"}
    assert suggested_answer(number, guest) is None
    assert suggested_answer({**number, "kind": "conflict"}, guest) == SAMPLE_ANSWERS["conflict:role-brightwell"]


def test_extra_has_two_projects_and_two_facts():
    kinds = [x["kind"] for x in SAMPLE_BANK_EXTRA]
    assert kinds.count("project") >= 2 and kinds.count("fact") >= 2


def test_sample_posting_is_unwrapped():
    """Each paragraph and list item is one line, so pasting it into the box doesn't carry hard wraps."""
    lines = [line for line in SAMPLE_JOB_POSTING.split("\n") if line]
    assert not any(line.startswith(" ") for line in lines)
    # A line that doesn't end a sentence is a heading, the title block, or a list item, never a wrapped fragment.
    for line in lines:
        assert line.startswith("- ") or len(line) < 70 or line[-1] in ".:", line
    assert "- Own the deployment pipeline" in SAMPLE_JOB_POSTING
