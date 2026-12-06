from apps.bank.from_resume import entries_from_resume
from apps.demo.sample import SAMPLE_CONTENT, SAMPLE_TITLE
from apps.resumes.models import Resume


def test_sample_maps(user):
    resume = Resume.objects.create(user=user, title=SAMPLE_TITLE, content=SAMPLE_CONTENT)
    entries = entries_from_resume(resume)
    kinds = [e.kind for e in entries]
    assert kinds.count("role") == 3 and kinds.count("project") == 2
    assert kinds.count("education") == 1 and kinds.count("skill") == 10
    assert all(e.pk is not None for e in entries)  # uuid default, but unsaved
    assert all(e._state.adding for e in entries)
    work = SAMPLE_CONTENT["workExperience"][0]
    role = entries[0]
    assert (role.title, role.organization, role.location) == (work["position"], work["company"], work["location"])
    assert (role.start_date, role.end_date) == (work["startDate"], "")
    assert role.source == "resume" and role.source_resume == resume
    assert role.source_note == f'Copied from "{SAMPLE_TITLE}"'
    proj = next(e for e in entries if e.kind == "project")
    assert proj.tags == SAMPLE_CONTENT["projects"][0]["technologies"]


def test_education_title_and_gpa(user):
    content = {"education": [{"school": "CCA", "degree": "BFA", "field": "", "graduationDate": "2017-05", "gpa": "3.8"}]}
    e = entries_from_resume(Resume(user=user, title="R", content=content))[0]
    assert (e.title, e.organization, e.end_date, e.detail) == ("BFA", "CCA", "2017-05", "GPA 3.8")


def test_skips_empty_and_blank_bullets(user):
    content = {
        "workExperience": [
            {"position": "", "company": "", "bullets": ["x"]},
            {"position": "Dev", "company": "Co", "bullets": ["a", "  ", ""]},
        ],
        "skills": ["Go", ""],
        "projects": [{"name": ""}],
    }
    entries = entries_from_resume(Resume(user=user, title="T" * 100, content=content))
    assert [(e.kind, e.title) for e in entries] == [("role", "Dev"), ("skill", "Go")]
    assert entries[0].bullets == ["a"]
    assert len(entries[0].source_note) <= 200
