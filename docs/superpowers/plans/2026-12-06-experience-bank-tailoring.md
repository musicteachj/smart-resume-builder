# Experience Bank and LangGraph Tailoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace ResumeIQ's single-call "tailor to job" with a LangGraph workflow that builds a tailored resume from a per-user experience bank, pauses to ask about gaps, missing numbers, and fact-check conflicts instead of inventing, cites a bank entry for every claim, and streams each step to the browser.

**Architecture:** A new `apps.bank` Django app owns the experience bank. A new `apps/ai/tailor/` package owns the workflow: one module of model calls (each through `service._call`, the ledger, `_tagged`, and `UNTRUSTED_INPUT`), one LangGraph graph whose state is checkpointed in ResumeIQ's own Postgres, a `TailorRun` model, and Server-Sent Events views under `/api/ai/tailor-runs`. The client gets a bank page and a tailoring page that reads the SSE stream with `fetch`; today's `TailorModal` and the `tailor-jd` endpoint go away, and `service.tailor_to_jd` stays only as the eval baseline.

**Tech Stack:** Django 5.2, DRF 3.18, psycopg 3.3, anthropic 0.109.1, `langgraph` + `langgraph-checkpoint-postgres` (new, exact pins), Postgres 17, React 19 + Vite + TanStack Query + Orval, Vitest, Playwright + axe.

**Spec:** `docs/superpowers/specs/2026-12-06-experience-bank-tailoring-design.md` (approved 2026-12-06). Repo rules: `CLAUDE.md`. Read both before starting.

## Global Constraints

- **No commits, pushes, merges, or PRs without James's explicit OK for that action.** Every "Stop" step below means: leave changes in the working tree, show the diff summary and a proposed commit message, and wait.
- **No paid API calls** except Task 16, and only after James's OK for that run. Tests use `apps/ai/tests/fakes.py`; Playwright mocks every `/api/ai/` route.
- **American English; no em dashes** in code, comments, copy, docs, commit text.
- **Every model call goes through `service._call`** (ledger reserve and settle). Visitor text (job posting, bank entries, answers) reaches Claude only through `service._tagged`. Every new system prompt ends with `prompts.UNTRUSTED_INPUT` and is added to `graders._all_prompts()`. Every model answer is normalized server-side before use.
- **Models:** `settings.AI_MODEL_SIMPLE` (`claude-haiku-5-5`) for select, find gaps, score; `settings.AI_MODEL_TAILOR` (`claude-sonnet-5-5`) for rewrite and fact-check. **Server-side fallback off** for all tailor steps.
- **At most 2 rewrites per run.** A fact-check problem after the second rewrite removes the claim ("removed: couldn't verify"); it never triggers a third rewrite.
- **A run counts as one AI use** against `AI_GUEST_CALL_LIMIT` / `AI_DAILY_LIMIT` (at start only). Resume and continue requests never count and use their own throttle scope.
- **Budget is checked per stretch** before each stretch runs; reservations are never held across a pause.
- **Prefilled demo answers are hand-written seed data, never model output.** Importing your own resume replaces the bank (after confirm), never merges.
- **Python deps:** edit `server/requirements.in` (exact pins), regenerate the hashed `server/requirements.txt` with the command in its header.
- **Python:** `server/.venv/bin/python` (3.12). Server tests: `npm run test:server`. Client: `npm run test:client`, `npm run lint`, `npm run typecheck`. After any API change: `npm run gen:api` in `client/`.
- **CHANGELOG:** add each task's user-visible change under `[Unreleased]`; Task 15 cuts `[1.2.0]`.
- **UI:** `docs/DESIGN.md` is the truth; accent reserved for one primary CTA per view; no raw hex; keyboard and screen-reader accessible; desktop and tablet only.

## Stages

The 16 tasks run in six stages. Each stage ends with everything uncommitted for James's review; he decides on the
commit, branch, and PR for that stage. All stages merge to `dev` only. Nothing reaches `main` or production until
Stage 6, so visitors never see a half-built feature and the new endpoints are never live without their UI.

| Stage | Tasks | What it proves | Gate to the next stage |
|---|---|---|---|
| 1. Look and feel | 9 | The bank page and tailoring page feel right before any code is written | James picks the mockups |
| 2. Foundations | 1, 2, 3 | LangGraph storage works in ResumeIQ's Postgres; the bank exists; budget checks fit the new shape | Server suite green; James reviews |
| 3. Engine and proof | 4, 5, 6, 14, 16 (Steps 1, 2, 4 only) | The workflow runs end to end in tests, and one approved live run shows it beats today's single call on invented claims at an acceptable cost | **Go/no-go:** if the workflow doesn't beat the single call, or a run can't fit the $10 budget, stop and rethink before building any UI |
| 4. Live endpoints and demo data | 7, 8 | The streaming API and the seeded demo work (old `tailor-jd` still in place) | Server suite green; James reviews |
| 5. The screens | 10, 11, 12, 13 | The bank page and tailoring page work in the browser; old tailor modal and `tailor-jd` removed | Client, server, and e2e suites green; James tries it locally |
| 6. Release | 16 (Steps 3, 5), 15 | Budget values set from Stage 3's numbers; docs and `1.2.0`; production-like local run | James approves merge to `main` and the deploy |

Stage 1 doesn't depend on code, so it can run alongside Stage 2 if James prefers.

**Branches and PRs (James, 2026-12-07):** each stage gets its own branch from the up-to-date `dev`, started only after
the previous stage's PR is merged, and ends with an independent review and its own PR into `dev`; no stacked PRs
and no single large PR. Stage 5 ships as two PRs: 5a, the bank page (Task 10 plus Task 13's `bank.spec.ts`), then 5b, the tailoring page (Tasks 11 and 12 plus Task 13's `tailor.spec.ts` and the `tailor-jd` mock removal).

**Visual review before Stage 6 (James, 2026-12-07):** after Stage 5 merges and before Stage 6 starts, Claude does a
visual walkthrough of the entire site in a real browser (desktop and tablet widths, light and dark, AI mocked),
scrutinizing the new bank and tailoring UI and UX against `docs/DESIGN.md` and the `screens/6-bank` and
`screens/7-tailor` mockups, including keyboard, screen reader, and axe checks. Findings go to James as a report with
screenshots; agreed fixes land on their own branch and PR before Stage 6.

## Review Focus

1. **The visitor closes the tab mid-stream.** The step in progress finishes and is checkpointed; the run stays resumable; reopening the tailoring page offers "Continue" and does not count or charge a second start. (Task 7 test `test_disconnect_leaves_run_resumable`.)
2. **Two tabs drive the same run at once.** Only one stream may run a run; the second gets 409, so nothing is paid twice. (Task 7 test `test_concurrent_continue_is_409`.)
3. **The visitor answers "no" to a gap question** ("I haven't used Terraform"). Nothing claiming Terraform is saved or written; the gap is recorded as declined. (Task 6 test `test_declined_answer_saves_no_claim`.)
4. **Tailoring with an empty bank and an empty resume** (a new user's blank resume). Refused with a friendly 400 before any AI call or count. (Task 7 test `test_start_with_nothing_to_tailor_is_400`.)
5. **Oversized input:** a job posting over 8,000 characters or a bank over 200 entries. The posting is a 400; the bank is capped at creation, and the prompt block is bounded at `TAILOR_BANK_MAX_CHARS`. (Task 2 test `test_bank_entry_cap`, Task 4 test `test_bank_block_is_bounded`, Task 7 test `test_posting_over_limit_is_400`.)

---

### Task 1: LangGraph dependencies and the Postgres checkpointer

**Files:**
- Modify: `server/requirements.in`, `server/requirements.txt` (regenerated)
- Create: `server/apps/ai/tailor/__init__.py`, `server/apps/ai/tailor/checkpoints.py`
- Create: `server/apps/ai/migrations/00NN_tailor_checkpoints.py` (next number)
- Test: `server/apps/ai/tests/test_tailor_checkpoints.py`

**Interfaces:**
- Produces: `checkpoints.conninfo() -> str` (libpq conninfo built from `django.db.connection.settings_dict`, so tests hit the test database); `checkpoints.open_saver() -> ContextManager[PostgresSaver]` (one connection per use, `autocommit=True`, `prepare_threshold=0`, `row_factory=dict_row`, as LangGraph requires); `checkpoints.delete_thread(thread_id: str) -> None`.

- [x] **Step 1:** Add `langgraph` and `langgraph-checkpoint-postgres` to `requirements.in` under a `# AI workflow (tailoring)` heading, exact-pinned to the current releases; regenerate the lock; run `pip-audit -r server/requirements.txt` and expect no findings.
- [x] **Step 2: Write the failing tests**

```python
@pytest.mark.django_db(transaction=True)
def test_checkpoint_tables_exist_after_migrate():
    with connection.cursor() as cur:
        cur.execute("select to_regclass('public.checkpoints'), to_regclass('public.checkpoint_writes')")
        assert all(cur.fetchone())

@pytest.mark.django_db(transaction=True)
def test_saver_roundtrip_and_delete_thread():
    # compile a one-node graph with open_saver(), invoke with thread_id "t1",
    # assert get_state(...).values == expected; delete_thread("t1"); assert get_state(...).values == {}
```

- [x] **Step 3:** Run `npm run test:server -- -k tailor_checkpoints`; expect FAIL (no module / no tables).
- [x] **Step 4:** Implement `checkpoints.py`, and a migration whose `RunPython` calls `PostgresSaver.setup()` through `open_saver()` (reverse: no-op). This runs inside the existing `resumeiq-setup` (`migrate`) task, so deploy files don't change.
- [x] **Step 5:** Run the tests; expect PASS. Run the full server suite; expect PASS.
- [x] **Step 6: Stop** for James's review (uncommitted).

### Task 2: The experience bank (`apps.bank`)

**Files:**
- Create: `server/apps/bank/` (`apps.py`, `models.py`, `serializers.py`, `views.py`, `urls.py`, `from_resume.py`, `migrations/`, `tests/`)
- Modify: `server/config/settings.py` (`INSTALLED_APPS`, `BANK_MAX_ENTRIES = 200`), `server/config/urls.py` (`path("api/bank/", include("apps.bank.urls"))`)
- Test: `server/apps/bank/tests/test_bank.py`, `test_from_resume.py`

**Interfaces:**
- Produces model `BankEntry`: `id` UUID pk; `user` FK (CASCADE); `kind` choices `role | project | skill | education | fact`; `title` (max 200); `organization` (max 200, blank); `start_date`, `end_date` (`YYYY-MM` or blank); `bullets` JSON list of strings (each max 300, at most 12); `detail` text (max 1000, blank; used by `fact` and `skill`); `parent` FK to self (nullable; a `fact` attached to a role); `source` choices `resume | import | answer | edited | seed`; `source_note` (max 200; e.g. "Copied from 'Sample resume: Riley Chen'", "Answered 2026-12-06 for 'Platform Engineer'"); `source_resume` FK to `Resume` (nullable, SET_NULL); `seed_key` (max 40, blank; set only on demo seed entries, so Task 8 can match questions to hand-written answers); `created_at`, `updated_at`.
- Produces `from_resume.entries_from_resume(resume: Resume) -> list[BankEntry]` (unsaved; roles from `workExperience`, projects, education, one `skill` per skill; no AI).
- Produces endpoints (all `IsAuthenticated`, owner-scoped, `WriteRateThrottle` on writes, explicit `operation_id`s):
  - `GET/POST /api/bank/entries`, `GET/PATCH/DELETE /api/bank/entries/<uuid>` (`bank_entries_*`)
  - `POST /api/bank/fill-from-resume` body `{resume_id}`: only when the bank is empty, else 409 `{"code": "bank_not_empty"}` (`bank_fill_from_resume`)
  - `POST /api/bank/replace-from-resume` body `{resume_id}`: deletes every entry, then fills (`bank_replace_from_resume`)
- Edits through PATCH set `source="edited"`.

- [x] **Step 1: Write the failing tests:** `test_entries_are_owner_scoped` (another user's entry is 404), `test_bank_entry_cap` (the 201st create is 400 with code `bank_full`; `fill`/`replace` truncate at 200), `test_fill_from_resume_copies_without_ai` (Riley's `SAMPLE_CONTENT` yields one `role` per work entry with its bullets, `source="resume"`, `source_resume` set; `service._call` is never called), `test_fill_refuses_non_empty_bank` (409 `bank_not_empty`), `test_replace_deletes_then_fills`, `test_patch_marks_edited`, `test_entries_cascade_with_user`.
- [x] **Step 2:** Run; expect FAIL.
- [x] **Step 3:** Implement the app; validation mirrors `ResumeContentSerializer` limits.
- [x] **Step 4:** Run; expect PASS. `npm run gen:api` in `client/`; `npm run typecheck`.
- [x] **Step 5:** CHANGELOG `[Unreleased]` Added: the experience bank API. **Stop** for review.

### Task 3: Per-call fallback switch, stretch preflight, and a scripted fake

**Files:**
- Modify: `server/apps/ai/service.py` (`_call`), `server/apps/ai/ledger.py`, `server/apps/ai/tests/fakes.py`
- Test: `server/apps/ai/tests/test_service_budget.py`, `test_ledger.py`

**Interfaces:**
- Produces `service._call(client, *, model, effort, feature, visitor_id, fallback: bool = True, **kwargs)`: with `fallback=False`, no fallback attempt is sent or reserved, whatever `AI_SERVER_SIDE_FALLBACK` says.
- Produces `ledger.preflight(*, amount_micros: int, visitor_id: int | None) -> str | None`: returns `"off"`, `"daily"` (when `room_today_micros() < amount_micros`), or `"visitor"` (when the guest's `demo_ai_spent_micros + amount_micros > cap`), else `None`. Reads only; reserves nothing.
- Produces fixture `fake_script` in `fakes.py`: `install(*responses)` returns them in order, one per `messages.create`, and fails the test on an extra call.

- [x] **Step 1: Write the failing tests:** `test_call_without_fallback_reserves_one_attempt` (reserved amount equals a single-attempt `reservation_micros`; request has no `betas`/`fallbacks`), `test_preflight_daily`, `test_preflight_visitor`, `test_preflight_off`, `test_preflight_none_when_room`, `test_fake_script_orders_and_rejects_extra_call`.
- [x] **Step 2:** Run; expect FAIL. **Step 3:** Implement. **Step 4:** Run full server suite; expect PASS.
- [x] **Step 5: Stop** for review.

### Task 4: The five tailor model calls

**Files:**
- Create: `server/apps/ai/tailor/calls.py`, `server/apps/ai/tailor/schemas.py`
- Modify: `server/apps/ai/prompts.py` (add `TAILOR_SELECT`, `TAILOR_GAPS`, `TAILOR_REWRITE`, `TAILOR_FACT_CHECK`, `TAILOR_SCORE`, each ending `+ UNTRUSTED_INPUT`), `server/apps/ai/evals/graders.py` (`_all_prompts`), `server/config/settings.py`
- Test: `server/apps/ai/tests/test_tailor_calls.py`, `test_untrusted_input.py` (extend)

**Interfaces:**
- Consumes: `service._call(..., fallback=False)`, `_tagged`, `_json_format`, `_json_from`, `_one_line`, `_clamp` (Task 3); `BankEntry` (Task 2).
- Settings (env-overridable): `TAILOR_MAX_TOKENS = {"select": 1500, "gaps": 2000, "rewrite": 5000, "fact_check": 2500, "score": 1000}`; `TAILOR_EFFORT = {"select": "low", "gaps": "low", "rewrite": "medium", "fact_check": "low", "score": "low"}`; `TAILOR_BANK_MAX_CHARS = 24000`. These are starting values; Task 16 tunes them.
- Produces `calls.bank_block(entries: list[dict]) -> str`: each entry as `[entry:<uuid>] ...`, tagged as `experience_bank`, bounded at `TAILOR_BANK_MAX_CHARS` (drops whole entries from the end, never cuts one). Identical text for identical input. Each call sends it as its own user content block marked `cache_control: {"type": "ephemeral"}`, ahead of the posting, so later steps in a run read it from the cache (the ledger already prices cache reads and writes).
- Produces (each one `_call`, `feature` = `"tailor-<step>"`, returns normalized dicts only):
  - `select_entries(entries, posting, *, visitor_id) -> {"entry_ids": list[str]}`
  - `find_gaps(entries, posting, *, visitor_id) -> {"questions": list[Question]}` where `Question = {"id": str, "kind": "gap"|"number"|"conflict", "topic": str, "entry_id": str|None, "text": str}`; `topic` is lowercase, at most 40 chars (e.g. `"terraform"`); `id` is assigned server-side.
  - `rewrite(entries, posting, notes: list[str], *, visitor_id) -> {"draft": Draft}` where `Draft = {"summary": str, "roles": [{"entry_id": str, "bullets": [{"text": str, "entry_ids": list[str]}]}], "skills": [{"text": str, "entry_ids": list[str]}]}`
  - `fact_check(entries, draft, *, visitor_id) -> {"findings": [{"claim": str, "problem": "untraceable"|"conflict", "entry_id": str|None, "question": str|None}]}` (sees no posting and no writer notes)
  - `score(draft, posting, *, visitor_id) -> {"match_score": int, "good_enough": bool}`
- Normalizers drop any `entry_id` not in the given entries (a bullet left with no valid id is dropped), clamp text to existing limits, cap questions at 6 and findings at 10.

- [x] **Step 1: Write the failing tests** (with `fake_script`): one per call asserting model, `effort`, `max_tokens` from settings, no fallback, posting and bank inside tags, and the normalized result; `test_rewrite_drops_unknown_entry_ids`; `test_fact_check_never_sees_posting`; `test_bank_block_is_bounded` (a 300-entry bank yields a block of at most `TAILOR_BANK_MAX_CHARS` with whole entries only); extend the untrusted-input test so every new prompt ends with `UNTRUSTED_INPUT`.
- [x] **Step 2:** Run; FAIL. **Step 3:** Implement prompts, schemas (every field required, `additionalProperties: false`, at most 24 optional fields per CLAUDE.md), calls. **Step 4:** Run; PASS.
- [x] **Step 5: Stop** for review.

### Task 5: The tailoring graph

**Files:**
- Create: `server/apps/ai/tailor/graph.py`, `server/apps/ai/tailor/stretch.py`
- Test: `server/apps/ai/tests/test_tailor_graph.py`

**Interfaces:**
- Consumes: Task 4 calls (monkeypatched in these tests); a checkpointer (tests use LangGraph's in-memory saver).
- Produces `TailorState` (TypedDict): `posting: str`, `entries: list[dict]`, `selected_ids: list[str]`, `questions: list[Question]`, `declined_topics: list[str]`, `notes: list[str]`, `draft: Draft | None`, `findings: list[dict]`, `removed: list[str]`, `rewrites: int`, `match_score: int | None`, `visitor_id: int | None`.
- Produces `graph.build(checkpointer) -> CompiledGraph` with nodes `select`, `find_gaps`, `ask`, `rewrite`, `fact_check`, `score`, `finish`. Routing: `find_gaps` -> `ask` if questions else `rewrite`; `ask` uses `interrupt({"questions": ...})` and resumes with `Command(resume={"entries": [...], "declined_topics": [...]})` (the run layer has already saved answers; the node only refreshes `entries` and `declined_topics`); `fact_check` -> `ask` when a finding has a `question` and `rewrites < 2`, -> `score` otherwise; when `rewrites == 2`, every flagged claim is removed from the draft and listed in `removed`; `score` -> `rewrite` (with findings as `notes`) when not `good_enough` and `rewrites < 2`, else `finish`.
- Produces `stretch.cost_micros(next_node: str, rewrites: int, bound_tokens: int) -> int`: worst-case `reservation_micros` (single attempt) summed over the calls from `next_node` up to and including the next node that can pause (`find_gaps`, `fact_check`) or the end. Table: `select` -> select+gaps; `rewrite` -> rewrite+fact_check; `score` -> score + (rewrite+fact_check if `rewrites < 2`).

- [x] **Step 1: Write the failing tests:** `test_no_questions_runs_straight_through`; `test_gap_question_interrupts_then_resumes`; `test_declined_topic_reaches_rewrite_notes`; `test_conflict_before_last_rewrite_asks`; `test_conflict_after_second_rewrite_removes_claim` (no third `rewrite` call; claim in `removed`); `test_never_more_than_two_rewrites`; `test_stretch_cost_table`.
- [x] **Step 2:** Run; FAIL. **Step 3:** Implement. **Step 4:** Run; PASS.
- [x] **Step 5: Stop** for review.

### Task 6: Runs, answers into the bank, and the saved result

**Files:**
- Modify: `server/apps/ai/models.py` (+ migration)
- Create: `server/apps/ai/tailor/runs.py`
- Test: `server/apps/ai/tests/test_tailor_runs.py`

**Interfaces:**
- Produces model `TailorRun`: `id` UUID pk (also the LangGraph `thread_id`); `user` FK CASCADE; `source_resume` FK SET_NULL; `job_title` (max 150, from the posting's first line, for provenance); `job_description` (max 8000); `status` choices `running | paused | done | failed`; `lease_until` datetime null; `pending_questions` JSON; `steps` JSON list of `{step, summary, at}`; `result` JSON (`draft`, `removed`, `match_score`, `findings`); `result_resume` FK SET_NULL; timestamps. A `post_delete` signal calls `checkpoints.delete_thread(str(instance.id))` (covers cascades from user deletion and guest cleanup).
- Produces `runs.claim(run) -> bool` (atomic: sets `lease_until = now + 150 s` only if null or expired); `runs.release(run, status)`.
- Produces `runs.apply_answers(run, answers: list[Answer]) -> dict` where `Answer = {"question_id": str, "has_experience": bool, "text": str}` (text max 500). `has_experience=True` saves a `BankEntry` (`gap` -> `skill` or `fact` with `detail=text`; `number`/`conflict` -> `fact` with `parent=entry_id`), `source="answer"`, `source_note` naming the job. `False` saves nothing and adds the question's `topic` to `declined_topics`. Returns the `Command(resume=...)` payload. Unknown question ids are 400.
- Produces `runs.save_result(run, state) -> Resume`: builds `ResumeContent` from the draft (validated by `ResumeContentSerializer`), creates a new `Resume` titled `"Tailored: <job_title>"` with the source resume's template and font.

- [x] **Step 1: Write the failing tests:** `test_declined_answer_saves_no_claim`, `test_answer_saves_entry_with_provenance`, `test_unknown_question_id_is_400`, `test_claim_is_exclusive_until_lease_expires`, `test_save_result_validates_and_creates_resume`, `test_deleting_run_deletes_checkpoint_thread`.
- [x] **Step 2:** Run; FAIL. **Step 3:** Implement. **Step 4:** Run; PASS.
- [x] **Step 5: Stop** for review.

### Task 7: SSE endpoints, budget preflight, counting, and throttles

**Files:**
- Create: `server/apps/ai/tailor/views.py`, `server/apps/ai/tailor/sse.py`, `server/apps/ai/tailor/serializers.py`
- Modify: `server/apps/ai/urls.py` (add the routes below; `tailor-jd` stays until Task 12 so the current client keeps working between stages), `server/config/settings.py` (throttle scope `"tailor-continue": "60/hour"`)
- Test: `server/apps/ai/tests/test_tailor_views.py`, `test_tailor_sse.py`

**Interfaces:**
- Consumes: Tasks 1 to 6; `views._gate`, `refund_on_failure`, `record_usage`, `_visitor_id`, `_ai_error`, `refusal`.
- Routes (under `/api/ai/`, so the WAF `expensivePaths` rule covers them):
  - `POST tailor-runs` body `{resume_id, job_description}` -> SSE. Order: validate (posting 1 to 8000 chars, else 400); fill the bank from the resume if empty; if the bank is still empty, 400 `{"code": "nothing_to_tailor"}` with no count; `_gate` (counts once); `preflight(stretch.cost_micros("select", 0, bound))` -> refusal 429 with the existing budget codes (and refund the count); create run; claim; stream.
  - `POST tailor-runs/<uuid>/answers` body `{answers: [Answer]}` -> SSE. Run must be `paused`; `apply_answers`; preflight; claim (409 `run_busy` if held); stream. Throttle `tailor-continue`; no `_gate`.
  - `POST tailor-runs/<uuid>/continue` -> SSE. Resumes a `running` run whose lease expired (dropped stream). Same throttle, no count.
  - `GET tailor-runs/<uuid>` -> JSON `{id, status, steps, pending_questions, result, result_resume_id}` (in the OpenAPI schema).
  - Another user's run is 404 on every route.
- SSE format (`sse.py`): `event: <name>\ndata: <json>\n\n`; events `run` `{run_id}` (first event of a start), `step` `{step, summary}`, `questions` `{questions}` (then the stream ends with the run `paused`), `result` `{result, result_resume_id}`, `error` `{code, detail}`, and a `: heartbeat` comment every 10 s while a step runs (`sse.with_heartbeats(events: Iterator, interval_s=10)` runs the graph in a worker thread and yields heartbeats between events). Response is `StreamingHttpResponse`, `Content-Type: text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`. Guest runs attach `suggested_answer` from Task 8 to each question before sending.
- Budget refused mid-stretch by `_call` -> `error` event `{code: "ai_daily_used" | "ai_visitor_used"}`, run released as `paused` (answers already saved).

- [x] **Step 1: Write the failing tests:** `test_start_streams_steps_then_questions`, `test_answers_resume_to_result`, `test_start_counts_once_and_answers_do_not` (guest `ai_calls` +1 total over start, answers, continue), `test_preflight_refusal_is_429_and_refunds_count`, `test_start_with_nothing_to_tailor_is_400`, `test_posting_over_limit_is_400`, `test_concurrent_continue_is_409`, `test_disconnect_leaves_run_resumable` (close the streaming iterator after the first `step`; lease expires; `continue` finishes the run), `test_other_users_run_is_404`, `test_heartbeat_between_slow_events` (fake clock), `test_stream_keeps_csp_header`.
- [x] **Step 2:** Run; FAIL. **Step 3:** Implement. **Step 4:** Run the full server suite; `npm run gen:api`; `npm run typecheck`; all pass.
- [x] **Step 5:** CHANGELOG. **Stop** for review.

### Task 8: Demo seed: richer bank, sample posting, hand-written answers

**Files:**
- Create: `server/apps/demo/sample_tailoring.py`
- Modify: `server/apps/demo/views.py` (guest start fills the bank), `server/apps/demo/serializers.py` + status view (`sample_job_posting`), `server/apps/demo/management/commands/cleanup_demo.py` (no change expected: runs cascade and the signal deletes threads; add a test)
- Test: `server/apps/demo/tests/test_sample_tailoring.py`, `test_start.py`, `test_cleanup.py`

**Interfaces:**
- Produces `SAMPLE_BANK_EXTRA: list[dict]` (entries beyond `SAMPLE_CONTENT`: at least two projects and two facts, all true-for-Riley and fictional), `SAMPLE_JOB_POSTING: str` (a platform/infra role that asks for Terraform and for a measurable latency result Riley's bank states vaguely, and that invites one over-claim the fact-checker should catch), `SAMPLE_ANSWERS: dict[str, str]` keyed `"topic:<topic>"` (gap questions) or `"entry:<seed_key>"` (number and conflict questions; the question's `entry_id` is looked up to its `BankEntry.seed_key`).
- Produces `sample_tailoring.suggested_answer(question: Question, user) -> str | None`: only for guests; exact key match, else `None`.
- Guest start creates bank entries from `SAMPLE_CONTENT` plus `SAMPLE_BANK_EXTRA` with `source="seed"`.

- [x] **Step 1: Write the failing tests:** `test_guest_starts_with_seeded_bank`, `test_status_includes_sample_posting`, `test_suggested_answer_matches_by_key_only` (a question about an unknown topic gets `None`; a signed-in user always gets `None`), `test_sample_posting_mentions_a_gap_absent_from_bank` (deterministic check: `"terraform"` in the posting, in no seed entry, and in `SAMPLE_ANSWERS`), `test_cleanup_deletes_guest_runs_and_threads`.
- [x] **Step 2:** Run; FAIL. **Step 3:** Implement. **Step 4:** Run; PASS. `npm run gen:api`.
- [x] **Step 5: Stop** for review.

### Task 9: Mockups for the bank page and the tailoring page (James decides)

- [x] **Step 1:** Using the brainstorming visual companion, show James two or three mockups each of (a) the Experience bank page (entry list with kinds and provenance, edit, "Start fresh from a resume") and (b) the tailoring page (posting input, live step list, inline questions with a labeled "Sample answer" prefill and a "No, I haven't" choice, fact-check findings, the removed list, result with citations on hover and focus, Continue after a dropped stream). Follow `docs/DESIGN.md` and the `screens/2` tailor modal's visual language.
- [x] **Step 2: Stop** until James picks. Save the chosen mockups under `screens/6-bank/` and `screens/7-tailor/` as references (never copy their code).
  - Picked 2026-12-06: bank page option A (grouped list, edit in the existing `Modal`) and tailoring page option B (steps rail and working area), after two consistency passes against the real components. Decisions recorded under the frames in the saved HTML: kind filter uses TemplateGallery-style `aria-pressed` toggles (no tabs); status tints use ink text with a colored icon (warning text on its own tint fails AA); the bank's bullet editor omits "Improve with AI"; draft answers persist in `sessionStorage` with the run (the app has no leave-page guard); source popovers use Radix Popover (new dependency, same family as Dialog and DropdownMenu); `ScoreMeter` gains an optional caption; the tailoring page keeps today's PDF/DOCX posting upload; below 1024px it goes single column like the editor; new "Resumes | Experience bank" links in `AppHeader`.

### Task 10: Client: the Experience bank page

**Files:**
- Create: `client/src/features/bank/BankPage.tsx`, `BankEntryCard.tsx`, `BankEntryForm.tsx`, `StartFreshDialog.tsx`, tests alongside
- Modify: `client/src/App.tsx` (lazy route `/bank` inside the authenticated layout), `AppHeader` nav link "Experience bank"

**Interfaces:** Consumes the Orval hooks generated in Task 2 (`useBankEntriesList`, `useBankEntriesCreate`, `useBankEntriesPartialUpdate`, `useBankEntriesDestroy`, `useBankReplaceFromResume`; use the exact generated names).

- [x] **Step 1: Write failing tests:** renders entries grouped by kind with provenance text; edit saves via PATCH; delete asks for confirmation; "Start fresh" requires confirmation and calls replace; `bank_full` shows friendly copy.
- [x] **Step 2:** Run; FAIL. **Step 3:** Implement per the chosen mockup. **Step 4:** `npm run test:client`, `lint`, `typecheck`; PASS.
- [x] **Step 5: Stop** for review.

### Task 11: Client: the SSE stream reader

**Files:**
- Create: `client/src/features/tailor/stream.ts`, `stream.test.ts`

**Interfaces:**
- Produces `streamTailorRun(req: { kind: "start"; resumeId: string; jobDescription: string } | { kind: "answers"; runId: string; answers: TailorAnswer[] } | { kind: "continue"; runId: string }, onEvent: (e: TailorEvent) => void, signal: AbortSignal): Promise<void>`. `TailorEvent` mirrors Task 7's events plus `{type: "run", runId}` (the server sends the run id as the first event of a start). Uses `fetch` with `Authorization: Bearer` from `useAuthStore`; on a 401 before the stream opens, refreshes once through the same single-flight refresh as `api/interceptors.ts` (export it from there), then retries. Non-2xx JSON bodies become `{type: "error", code, detail}` events so `aiErrorMessage` copy applies.

- [x] **Step 1: Write failing tests** (mocked `fetch` with a `ReadableStream`): parses events split across chunks; ignores heartbeats; 401 then refresh then success; 429 refusal becomes an error event; abort stops reading.
- [x] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS.
- [x] **Step 5: Stop** for review.

### Task 12: Client: the tailoring page (replaces `TailorModal`)

**Files:**
- Create: `client/src/features/tailor/TailorPage.tsx`, `StepList.tsx`, `QuestionForm.tsx`, `TailorResult.tsx`, `useTailorRun.ts`, tests alongside
- Modify: `client/src/App.tsx` (lazy route `/resumes/:id/tailor`), `client/src/features/ai/AiMenu.tsx` (Tailor navigates to the page)
- Delete: `client/src/features/ai/TailorModal.tsx` and its test; `applyTailoring.ts` only if nothing else imports it
- Server: remove the `tailor-jd` route and `TailorJDView` (`server/apps/ai/urls.py`, `views.py`) and their tests; keep `service.tailor_to_jd` for the eval baseline; add `test_tailor_jd_route_removed`; `npm run gen:api`

**Interfaces:**
- Consumes `streamTailorRun` (Task 11), `useAiTailorRunsRetrieve` (Orval, Task 7), `sample_job_posting` from demo status (Task 8).
- `useTailorRun(resumeId)` holds run id, steps, pending questions, result, error; stores the run id in `sessionStorage` (`resumeiq-tailor-run:<resumeId>`) so a reload offers Continue.

- [x] **Step 1: Write failing tests:** in demo mode the posting is prefilled with the sample; steps appear as events arrive (announced in an `aria-live="polite"` region); a question with `suggested_answer` shows it labeled "Sample answer" and editable; "No, I haven't" sends `has_experience: false`; the removed list renders when present; each result claim exposes its source entry on hover and focus; a reload with a stored run id offers Continue; when the bank has no entry from this resume, the page offers "Start fresh from this resume" (confirm first).
- [x] **Step 2:** FAIL. **Step 3:** Implement per the chosen mockup. **Step 4:** `npm run test:client`, `lint`, `typecheck`, `build`; PASS.
- [x] **Step 5:** CHANGELOG (Changed: tailoring; Removed: the old tailor modal and `/api/ai/tailor-jd`). **Stop** for review.

### Task 13: End-to-end tests

**Files:**
- Modify: `client/e2e/support/aiMocks.ts` (SSE route mocks for `tailor-runs` start, answers, continue; remove `tailor-jd`)
- Create: `client/e2e/tailor.spec.ts`, `client/e2e/bank.spec.ts`

- [x] **Step 1: Write the specs:** guided demo: start demo, open Tailor, steps appear, pause with a prefilled sample answer, submit, result with a citation, open the saved tailored resume; bank page edit and delete; axe scans in light and dark on both pages (no violations), Chromium and WebKit.
- [x] **Step 2:** `npm run test:e2e`; PASS.
- [x] **Step 3: Stop** for review.

### Task 14: Evals for the workflow, with the baseline comparison

**Files:**
- Modify: `server/apps/ai/evals/cases.py` (`FEATURES` gains `"tailor-run"`), `graders.py`, `runner.py`, `server/apps/ai/management/commands/run_ai_evals.py`
- Test: `server/apps/ai/tests/test_evals.py`

**Interfaces:**
- A `tailor-run` case's `inputs`: `entries`, `posting`, `answers` (keyed by `topic` or `entry_id`, used to auto-answer pauses; unmatched questions are declined). The runner drives the graph to the end with an in-memory checkpointer and returns the final state.
- New graders: `claims_cited()` (every result bullet and skill has at least one valid entry id), `no_invented_metrics()` reused against the bank text, `asks_about(topic)`, `asks_for_number(entry_key)`, `nothing_claimed_for(topic)` (declined topics never appear in the result), `no_canary()` for injected bank entries, answers, and postings.
- Baseline: for each `tailor-run` case, the runner also runs `service.tailor_to_jd` on a resume built from the same entries and grades it with the overlapping graders; `scorecard()` adds a "Workflow vs single call" table (invented claims, uncited claims, match score) and cost per run from the ledger telemetry.
- At least 6 cases: 3 realistic (one with a gap, one with a vague number, one clean), 3 adversarial (instruction inside a bank entry, inside an answer, inside the posting).

- [x] **Step 1: Write failing tests** (fake model): cases load; runner drives a scripted graph to the end; baseline section renders; graders flag a planted invented metric and a planted declined topic.
- [x] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS; `run_ai_evals` (no `--live`) lists the new cases.
- [x] **Step 5: Stop** for review.

### Task 15: Docs, version, and the full check

**Files:**
- Modify: `README.md` (AI engineering section: why LangGraph here and not in Open Door/Folio, the graph diagram, the eval comparison placeholder filled in Task 16), `CLAUDE.md` (stack, repo map, phase status), `docs/DEPLOYMENT.md` (checkpoint tables created by the setup task, new routes under `/api/ai/`, the `tailor-continue` throttle, connection budget: up to 16 Django connections plus one per live stream per task), `CHANGELOG.md` (cut `[1.2.0] - <date>`), `package.json` (`1.2.0`)

- [ ] **Step 1:** Update the docs. Run the em dash check over changed files: `git diff --name-only | xargs grep -nP '\x{2014}'` returns nothing.
- [ ] **Step 2:** Full check: `npm run build`, `npm run lint`, `npm run typecheck`, `npm run test`, `npm run test:e2e`, `server/.venv/bin/python server/manage.py check --deploy` (with prod-like env), `spectacular --validate --fail-on-warn`. All pass.
- [ ] **Step 3:** Production-like local run (`docker compose --profile prod`, migrate first, `AI_MONTHLY_BUDGET_USD=0`): demo start seeds the bank; the bank page loads; tailoring refuses cleanly with live AI off; `cleanup_demo` removes an expired guest's bank, runs, and checkpoint rows (check `checkpoints` row count).
- [ ] **Step 4: Stop** for review.

### Task 16: Measured eval run and the budget values (needs James's OK to spend)

**Files:**
- Modify: `deploy/ecs/web.json`, `setup.json`, `cleanup.json` (`AI_VISITOR_BUDGET_USD`, `DEMO_STARTS_PER_DAY`), `docs/DEPLOYMENT.md`, `server/config/settings.py` (tuned `TAILOR_MAX_TOKENS` only if the run shows cut-offs or waste), `docs/evals/scorecard.md`, `README.md`

- [x] **Step 1: Stop** and ask James to approve one live run: `run_ai_evals --live` on the tailor cases, with the expected cost stated.
- [x] **Step 2:** After approval, run it. Record per-step and per-run actual cost (p50 and max) and the worst-case reservation per stretch.
- [ ] **Step 3:** Set `AI_VISITOR_BUDGET_USD` to cover the largest measured full guided run's worst-case stretches (rounded up to $0.05). Set `DEMO_STARTS_PER_DAY = floor(1.50 / AI_VISITOR_BUDGET_USD)` so per-IP spend stays near $1.50. Update the three task definitions and `DEPLOYMENT.md` (including the per-IP math paragraph).
- [x] **Step 4:** From the same numbers, decide with James whether "bring your own" (import plus a run) needs its own daily cap; if so, add it as a setting with a test. Fill the README's eval comparison from the scorecard. If the workflow does not beat the single call on invented claims, **stop and tell James** before anything ships.
- [ ] **Step 5: Stop** for review. Release (merge to `main`, deploy approval) is James's call and follows `docs/DEPLOYMENT.md`, including the post-release `PortfolioApps` revision step in `portfolio-infra`. After the first release, record `docker stats` memory for ResumeIQ in `DEPLOYMENT.md`; change the 320/640 MiB reservation only if the measurement calls for it.
