from apps.demo.quotas import STORAGE_COPY, guest_storage_bytes
from apps.demo.sample import SAMPLE_CONTENT
from apps.resumes.models import CoverLetter, Resume, ResumeVersion

RESUME_BODY = {"title": "one more", "template": "classic", "content": SAMPLE_CONTENT}


def test_a_guest_can_hold_twenty_resumes(guest_client, guest, settings):
    for i in range(20):
        Resume.objects.create(user=guest, title=f"r{i}", content=SAMPLE_CONTENT)
    res = guest_client.post("/api/resumes/", RESUME_BODY, format="json")
    assert (res.status_code, res.json()["code"]) == (400, "demo_limit")
    assert res.json() == {
        "detail": "This demo can hold up to 20 resumes. Delete one to make room.",
        "code": "demo_limit",
    }
    first = Resume.objects.filter(user=guest).first()
    assert guest_client.post(f"/api/resumes/{first.pk}/duplicate/").status_code == 400
    assert Resume.objects.filter(user=guest).count() == 20


def test_the_resume_count_message_follows_the_setting(guest_client, guest, settings):
    settings.DEMO_GUEST_MAX_RESUMES = 2
    for i in range(2):
        Resume.objects.create(user=guest, title=f"r{i}", content=SAMPLE_CONTENT)
    res = guest_client.post("/api/resumes/", RESUME_BODY, format="json")
    assert res.json()["detail"] == "This demo can hold up to 2 resumes. Delete one to make room."


def test_accounts_have_no_guest_caps(auth_client, user, settings):
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = 1
    settings.DEMO_GUEST_MAX_CONTENT_BYTES = 10
    for i in range(20):
        Resume.objects.create(user=user, title=f"r{i}", content=SAMPLE_CONTENT)
    res = auth_client.post("/api/resumes/", RESUME_BODY, format="json")
    assert res.status_code == 201


def test_oversized_content_is_refused_for_guests(guest_client, guest, settings):
    settings.DEMO_GUEST_MAX_CONTENT_BYTES = 1000
    # Valid per field, but together far past the 1000-byte cap.
    big = {**SAMPLE_CONTENT, "skills": [f"skill number {i}" for i in range(60)]}
    res = guest_client.post("/api/resumes/", {**RESUME_BODY, "content": big}, format="json")
    assert res.status_code == 400
    assert res.json() == {
        "content": ["This resume is larger than the demo allows. Remove some text to keep saving."]
    }
    assert not Resume.objects.filter(user=guest).exists()


def test_the_storage_budget_stops_updates_versions_and_letters(guest_client, guest, settings):
    resume = Resume.objects.create(user=guest, title="r", content=SAMPLE_CONTENT)
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = 1
    expected = {
        "detail": STORAGE_COPY,
        "code": "demo_limit",
    }

    res = guest_client.patch(f"/api/resumes/{resume.pk}/", {"title": "new"}, format="json")
    assert (res.status_code, res.json()) == (400, expected)

    res = guest_client.post(
        "/api/resume-versions/", {"resume": str(resume.pk), "kind": "manual", "label": "v"}, format="json"
    )
    assert (res.status_code, res.json()) == (400, expected)

    res = guest_client.post(
        "/api/cover-letters/", {"resume": str(resume.pk), "title": "Letter", "body": "Dear team"}, format="json"
    )
    assert (res.status_code, res.json()) == (400, expected)

    resume.refresh_from_db()
    assert resume.title == "r"
    assert not ResumeVersion.objects.filter(resume=resume).exists()
    assert not CoverLetter.objects.filter(resume=resume).exists()


def test_storage_counts_resumes_versions_and_letters(guest):
    assert guest_storage_bytes(guest.pk) == 0
    resume = Resume.objects.create(user=guest, title="r", content=SAMPLE_CONTENT)
    after_resume = guest_storage_bytes(guest.pk)
    assert after_resume > 0
    ResumeVersion.objects.create(resume=resume, user=guest, kind="manual", content=SAMPLE_CONTENT)
    after_version = guest_storage_bytes(guest.pk)
    assert after_version > after_resume
    CoverLetter.objects.create(resume=resume, user=guest, title="L", body="Dear team " * 50, job_description="jd")
    assert guest_storage_bytes(guest.pk) > after_version


def test_restore_is_refused_for_a_guest_at_the_cap_but_not_an_account(guest_client, guest, auth_client, user, settings):
    resume = Resume.objects.create(user=guest, title="r", content=SAMPLE_CONTENT)
    version = ResumeVersion.objects.create(resume=resume, user=guest, kind="manual", title="r", template="classic", content=SAMPLE_CONTENT)
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = 1
    res = guest_client.post(f"/api/resume-versions/{version.pk}/restore/")
    assert (res.status_code, res.json()["code"]) == (400, "demo_limit")
    assert ResumeVersion.objects.filter(resume=resume).count() == 1

    mine = Resume.objects.create(user=user, title="a", content=SAMPLE_CONTENT)
    saved = ResumeVersion.objects.create(resume=mine, user=user, kind="manual", title="a", template="classic", content=SAMPLE_CONTENT)
    assert auth_client.post(f"/api/resume-versions/{saved.pk}/restore/").status_code == 200


def test_cover_letter_edits_are_refused_at_the_storage_cap(guest_client, guest, settings):
    resume = Resume.objects.create(user=guest, title="r", content=SAMPLE_CONTENT)
    letter = CoverLetter.objects.create(resume=resume, user=guest, title="L", body="Dear team")
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = 1
    res = guest_client.patch(f"/api/cover-letters/{letter.pk}/", {"body": "Changed"}, format="json")
    assert (res.status_code, res.json()["code"]) == (400, "demo_limit")
    letter.refresh_from_db()
    assert letter.body == "Dear team"


# --- Fix E5: the experience bank counts toward a guest's storage ----------------------------------------------------

def _text(n):
    """`n` characters that don't compress well (TOAST would shrink a run of one letter)."""
    return " ".join(str(i) for i in range(n))[:n]


def test_storage_counts_bank_entries(guest):
    from apps.bank.models import BankEntry

    before = guest_storage_bytes(guest.pk)
    BankEntry.objects.create(user=guest, kind="role", title="Backend Engineer", organization="Northwind",
                             location="Remote", start_date="2022-03", bullets=[_text(200)] * 3, tags=["Python"],
                             detail=_text(500))
    after_role = guest_storage_bytes(guest.pk)
    assert after_role >= before + 500 + 3 * 200
    BankEntry.objects.create(user=guest, kind="fact", title="Terraform", detail=_text(300),
                             source_note=_text(150))
    assert guest_storage_bytes(guest.pk) >= after_role + 300 + 150


def test_a_bank_over_the_storage_cap_refuses_a_create_but_never_a_delete(guest_client, guest, settings):
    from apps.bank.models import BankEntry

    entry = BankEntry.objects.create(user=guest, kind="project", title="Side project", detail=_text(900))
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = 500  # the bank alone is past it: no résumé, version, or letter
    res = guest_client.post("/api/bank/entries", {"kind": "skill", "title": "Python"}, format="json")
    assert (res.status_code, res.json()) == (400, {"detail": STORAGE_COPY, "code": "demo_limit"})
    assert BankEntry.objects.filter(user=guest).count() == 1
    assert guest_client.delete(f"/api/bank/entries/{entry.id}").status_code == 204
    assert guest_client.post("/api/bank/entries", {"kind": "skill", "title": "Python"},
                             format="json").status_code == 201


def test_the_storage_message_names_the_bank():
    assert "experience bank entries" in STORAGE_COPY and chr(0x2014) not in STORAGE_COPY


def test_the_storage_message_says_tailoring_runs_count():
    assert "tailoring runs" in STORAGE_COPY


def test_a_guest_over_the_cap_because_of_the_bank_can_replace_it_with_a_smaller_one(guest_client, guest, settings):
    """Round 2, M5: replace checks storage after its delete, in the same transaction."""
    from apps.bank.models import BankEntry

    resume = Resume.objects.create(user=guest, title="r", content={"skills": ["Go"]})
    for i in range(3):
        BankEntry.objects.create(user=guest, kind="project", title=f"P{i}", detail=_text(900))
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = guest_storage_bytes(guest.pk) - 100  # over, because of the bank
    res = guest_client.post("/api/bank/replace-from-resume", {"resume_id": str(resume.pk)}, format="json")
    assert res.status_code == 201
    assert list(BankEntry.objects.filter(user=guest).values_list("title", flat=True)) == ["Go"]


def test_a_replace_still_over_the_cap_after_the_delete_keeps_the_bank(guest_client, guest, settings):
    from apps.bank.models import BankEntry

    resume = Resume.objects.create(user=guest, title="r", content=SAMPLE_CONTENT)
    BankEntry.objects.create(user=guest, kind="project", title="Kept", detail=_text(300))
    settings.DEMO_GUEST_MAX_STORAGE_BYTES = 1  # the résumé alone is over it
    res = guest_client.post("/api/bank/replace-from-resume", {"resume_id": str(resume.pk)}, format="json")
    assert (res.status_code, res.json()) == (400, {"detail": STORAGE_COPY, "code": "demo_limit"})
    assert list(BankEntry.objects.filter(user=guest).values_list("title", flat=True)) == ["Kept"]  # rolled back
