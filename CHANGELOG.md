# Changelog

All notable changes to ResumeIQ (formerly Smart Resume Builder) are documented here.

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); this project follows
[Semantic Versioning](https://semver.org/). Until the first production deploy, each completed
implementation phase (see `PLAN.md`) cuts a `0.x.0` version; `1.0.0` marks the first release to
`resumeiq.jameslittlefield.net`.

## [Unreleased]

## [1.2.0] - 2026-12-08

The experience bank and a tailoring workflow built on it. Your experience lives in one place (a bank of roles,
projects, skills, education, and facts, each saying where it came from), and tailoring a resume to a job posting is now
a LangGraph workflow that picks entries, asks about gaps and missing numbers, writes a draft where every claim cites
its bank source, fact-checks it, scores it, and saves a new resume. In the eval, it wrote 0 of 268 unsupported claims
against 33 of 84 for the old single call, at about $0.02 a run. It replaces the tailor modal, and the visual
walkthrough fixes that came with it make the interface say "resume" everywhere.

### Added

- The experience bank API (`apps.bank`): a per-user store of roles, projects, education, skills, and facts at
  `/api/bank/entries` (list, create, patch, delete; 200-entry cap), with `fill-from-resume` and `replace-from-resume`
  to copy a resume in without AI. Entries record where they came from, and facts attach to a parent entry.
  Bank entries count toward a demo guest's storage cap, and deleting one is never blocked by it.
- Demo guests now start with a seeded experience bank (their sample resume plus two more projects and two facts,
  marked as demo seed), and `/api/demo/status` returns a sample job posting. The posting asks for Terraform, which
  the bank lacks, and for a deploy speedup the bank states without a figure. `apps/demo/sample_tailoring.py` holds the
  hand-written answers that go with them.
- The tailoring engine (`apps/ai/tailor/`): a LangGraph workflow that selects bank entries, asks about gaps
  and missing figures, writes a draft where every bullet and skill cites its entry, fact-checks it, and scores it. A
  claim no entry supports is removed, never shipped. Runs pause for the person's answers in Postgres checkpoints.
  `stretch.py` prices each stretch (one pause to the next) at its worst case, so the budget can be checked before
  it starts.
- The tailoring API (`/api/ai/tailor-runs`): start a run from a resume and a job posting, answer its
  questions, or continue it, each streamed as Server-Sent Events (`run`, `step`, `questions`, `result`, `error`, and a
  heartbeat every 10 seconds), plus `GET /api/ai/tailor-runs/<id>` for its status. An empty bank is filled from the
  resume first. A run counts as one AI use when it starts; answering or continuing never counts again and has its own
  throttle (`tailor-continue`, 60 an hour). The budget for the next stretch is checked before anything runs, from the
  same bank the run is then sent. A dropped connection or a budget refusal mid-run leaves the run to continue later,
  without asking answered questions again. A demo guest's questions carry the demo's hand-written sample answer.
  One run per user streams at a time (another start, answer, or continue gets 409 `run_busy`), and a run that
  failed can be continued three times before it asks for a new run. A refused start leaves the bank as it was, and
  a demo guest's sample answer is offered only for the kind of question it was written for. Each server process
  streams at most `TAILOR_STREAMS_PER_PROCESS` runs at once (default 4), so `/health` always has a thread; past it
  a start, answer, or continue gets 503 `tailor_busy` ("Tailoring is busy right now. Try again in a minute.") with
  nothing counted or saved.
- The Experience bank page (`/bank`), with "Resumes" and "Experience bank" links in the app header. Entries are grouped
  by kind (roles, projects, skills, education, facts) with a kind filter, and each says where it came from (copied
  from a resume, your answer while tailoring for a job, the demo's sample, or added or edited by you). Facts sit
  inside the entry they're about. Add, edit, and delete entries in a dialog (no AI rewrite here: the bank holds your
  own words); deleting asks first, and closing with unsaved changes asks too. An empty bank offers to copy a resume
  in, and "Start fresh from a resume" replaces the whole bank after a confirmation that says what it deletes. A full
  bank and the demo's storage limit show the server's friendly message. Covered by `client/e2e/bank.spec.ts`
  (Chromium and WebKit, axe in light and dark) and the tablet pass.
- A demo guest's storage cap now counts tailoring runs and their saved workflow state, and the storage-limit message
  says so. A finished run's saved workflow state is deleted once its tailored resume is saved. `cleanup_demo` also deletes saved workflow state that no run owns (`checkpoint_threads_swept` in its
  summary line).
- A tailoring eval (`run_ai_evals --feature tailor-run`): 8 cases, 3 runs each, against the old single
  call. An independent LLM judge grades every claim against the bank that side had. Result: the workflow had 0 of
  268 claims unsupported, the single call 33 of 84 (`docs/evals/tailoring-scorecard.md`).
- Delete a tailoring run (`DELETE /api/ai/tailor-runs/<id>`): a run that is not running is removed with its saved
  workflow state, and the tailored resume it saved stays. A run that is streaming answers 409. Open to demo guests;
  deleting counts toward the per-user `writes` limit (a throttled delete answers 429 `rate_limited`).
  `GET /api/ai/tailor-runs/<id>` now also returns the job title, the posting, when the run started, its source
  resume, and `live` (true while a step is still running on the server).

### Changed

- "Tailor to job description" is now its own page (`/resumes/:id/tailor`), built from the experience bank. The
  editor's AI menu saves your edits, then opens it. A steps rail shows the run as it streams (pick experience, find
  gaps, your answers, write, fact-check, score), and each finished step is announced to screen readers. The run stops
  to ask about gaps, missing numbers, and claims that don't match the bank; a demo guest's questions come with an
  editable sample answer, and typed answers are kept for the browser session. The result is saved as a new resume
  ("Tailored: <job title>"), shown with its match score, what the fact-check fixed or removed, and a preview whose
  lines cite their bank entries (hover or focus a numbered marker to see the entry). A reload picks the run up again
  (waiting first if a step is still running on the server), a dropped connection offers Continue at no extra
  credit, and "Start over" deletes the run after a confirm. A demo
  guest starts from the sample posting, and a bank with nothing from this resume offers "Start fresh from this
  resume". Below 1024px the rail becomes a "Step N of 6" header with an "All steps" list.
- Production settings: the per-guest AI budget goes from $0.15 to $0.60 (`AI_VISITOR_BUDGET_USD`, also the new
  `settings.py` default) and demo starts per IP go from 10 to 3 a day (`DEMO_STARTS_PER_DAY`). A tailoring run is
  preflighted, not held: the guest's spend plus the next stretch's worst case must fit under the cap, and each step
  reserves only its own call. An English run fits for a fresh guest at any bank size; one with a non-Latin bank or
  posting (priced by UTF-8 bytes, two to four times as much) may not. The $0.60 is real spend, so two guests from
  one network can use up a day's paced allowance; Turnstile, the start limit, and the monthly budget bound it, and a
  per-IP dollar cap stays open (`docs/DEPLOYMENT.md`).
- The daily demo start limit counts successful starts only: a failed bot check, a full demo, or a bad request no
  longer uses one of a network's 3 starts a day, and a network at the limit is still refused before the bot check.
  The hourly limit (5) still counts every attempt. The binding check runs again under a per-network lock inside the
  transaction that creates the guest and records the start there, so concurrent starts cannot pass the limit and a
  start that fails after creating the guest is not counted.
- A tailoring run refused on the guest's allowance while a smaller run would still fit now answers 429
  `ai_run_too_large` ("This run is larger than what's left of your demo's live AI allowance. A shorter job posting or
  a smaller experience bank may fit.") at the start, the answers, and a continue. "You've used this demo's live AI
  allowance" (`ai_visitor_used`) now means even a run with an empty bank and posting would not fit. A run that would
  fit once the guest's own AI call still in flight settles answers `ai_busy` instead. The tailoring page treats
  `ai_run_too_large` like `ai_visitor_used`: no Continue, and "Back to the editor" as the main action.
- `deploy/smoke.sh` has a fifth check: an unauthenticated `GET /api/ai/tailor-runs/<zero uuid>` answers 401.
- New dependencies: `langgraph` and `langgraph-checkpoint-postgres`. The setup task's migrate creates the checkpoint
  tables.
- **Deploy order:** run the `PortfolioApps` deploy in portfolio-infra right after this release's deploy; until then the
  hourly cleanup still runs 1.1.0 code, which fails on guests that own bank or run rows (`docs/DEPLOYMENT.md`).

### Fixed

- Source popovers on the tailoring result are named "Source N" for screen readers. A peek puts nothing in the Tab
  order and closes when focus leaves its marker, and a source marker never wraps onto a line by itself.
- A tailoring run that stops at the visitor's budget or with AI turned off hides Continue (it could not succeed) and
  makes "Back to the editor" the main action. A run paused by a refusal shows "Paused", not "Interrupted", and the
  steps rail and the tablet progress bar read the same live and after a reload.
- The chosen answer chip on a tailoring question is clearly marked, "Sample answer" shows only while the text is the
  sample, the posting header shows the posting's first line until the job title arrives, and the working column is
  centered on desktop. The "Find gaps" step reads "1 gap, 1 missing number", and the demo's sample posting is no
  longer hard-wrapped.
- The bank page says when the bank is full (200 entries) and disables "Add entry", and a fact no longer repeats its
  parent entry's source line.
- Modal and dialog backdrops now darken in dark mode, the file picker looks and works the same in the import
  dialog, the cover letter editor, and the tailoring page, and the import paste box and cover letter fields have
  visible labels.
- The save indicator no longer grows the top bar (a refused save shows its full reason in a line under the top bar), the title field uses the free
  width, the import preview is centered, and the template gallery fits the document font row at 1280 by 800.
- The AI menu and usage pill use a bot icon and improve-bullet a pen, not a sparkle. Version history group labels
  match the other eyebrow labels.
- The interface says "resume" everywhere, including the privacy and terms pages. Auth and form errors are full
  sentences ("Enter your email."), End date hints say what to leave blank, the cover letters dialog has a subtitle for
  each view, and the editor sections have one-line descriptions.
- The legal pages and the sign-in, register, and reset pages share the landing page's footer and gutter. The landing
  page's feature grid shows three across at desktop width, and a failed "New resume" shows a tinted error.
- The privacy page says what tailoring sends to Anthropic (the posting, the experience bank, and your answers) and
  lists the experience bank and tailoring runs, with their saved progress, under what we store and how to delete them.
- "Scored before the claims it couldn't verify were removed" shows only when the claims really were removed after
  the score, not after a last rewrite that removed them before it.
- "Fixed with your answer" appears on the tailoring result for each conflict question you answered: the server now
  keeps them through the last fact-check and returns them as `fixed`.
- Answers the server won't take (a question already answered differently) show the server's reason with Continue,
  which resumes with the answers already saved, instead of a generic error with no way forward.
- In the import dialog, typing or pasting text drops a chosen file, so the text is what gets parsed.
- A demo guest whose resume limit stops a finished run from saving gets Continue right away, with a line saying to make
  room first; Continue saves the result without another AI call.

### Security

- LangSmith and LangChain tracing are forced off in `settings.py`, so no resume text can reach a third party through
  LangGraph.

### Removed

- `/api/ai/tailor-jd`, the old single-call tailoring endpoint. The tailoring workflow replaces it; the service call
  stays as the eval baseline.
- The old tailor modal (score, keyword chips, and bullet suggestions applied to the open resume), replaced by the
  tailoring page.

## [1.1.0] - 2026-12-05

A security and AI-quality pass on the live demo, from a senior review of what a visitor (or a tool they paste from)
could send it. Request bodies are now capped, every AI input is marked as data and every AI output is checked before
the editor sees it, the AI calls record their tokens and latency, and a live eval suite with prompt-injection cases
shows the hardening working: before it, a job description could make the cover letter follow its own instructions.

### Added
- **AI evals** (`server/apps/ai/evals/`, `manage.py run_ai_evals`): 12 cases run through the production service code
  and the dollar ledger, 6 of them adversarial (an instruction inside a bullet, a role that tries to close its tag, a
  résumé summary addressed to the AI, a job description written to force a perfect score, a job description that
  closes its own tag and asks for a poem, white text in an imported résumé). Deterministic graders check
  groundedness (no money, percentage, multiplier, or large figure the input doesn't contain; no claimed skill the
  résumé lacks), shape, task completion, and injection (a canary word, the score, the system prompt). Without
  `--live` it only lists the cases; live runs are manual. Results and the before/after comparison are in
  `docs/evals/` (24 of 24 runs passed; on 1.0.0 the cover-letter injection succeeded in both of its runs).
- AI telemetry: each settled `AIReservation` records `input_tokens`, `output_tokens`, `latency_ms`, and
  `stop_reason` (migrations `ai.0004` and `ai.0005`, nullable or with a database default so tasks on the previous
  release keep working during a rollout), and the `AI call:` log line carries them.
- `README.md`: an architecture diagram and an "AI engineering" section (model routing, the single call path, cost
  control, untrusted input and output, privacy, evals).

### Security
- Request bodies over `MAX_REQUEST_BODY_BYTES` (1 MiB, env-overridable) get a JSON 413 before anything reads them
  (`config.middleware.RequestBodyLimitMiddleware`). DRF parses JSON straight from the request stream, so Django's
  `DATA_UPLOAD_MAX_MEMORY_SIZE` never applied to the API, and gunicorn and the ALB set no limit: one very large POST
  to the unauthenticated `/api/demo/start` could be read whole into a 640 MiB task. `DATA_UPLOAD_MAX_MEMORY_SIZE`
  now matches the cap.
- Prompt-injection hardening: the visitor's material reaches Claude only inside `<resume>`, `<job_description>`,
  `<bullet>`, `<target_role>`, or `<resume_text>` tags, any of those tags written inside the material is defused
  (other angle brackets, named and numeric HTML entities, and zero-width characters included), and
  every system prompt ends with `prompts.UNTRUSTED_INPUT` (tagged text is data, never instructions). Today's date
  stays outside the tags, since it comes from the server.
- AI output is validated against the limits the editor enforces (read from the serializers): an improved bullet is
  one line without wrapping quotes or list markers, up to 500 characters; a summary up to 1,000; a cover letter up to
  8,000, the last two cut at a real sentence end; ATS issues and recommendations strings only, up to 500 each. A
  rewrite loses wrapping quotes only when they enclose all of it, loses markdown emphasis, and keeps a sign before
  a number ("-40% cloud spend").
- Tailoring suggestions are normalized on the server (closing a deferred item from the 2026-10-18 review): only
  suggestions for bullets that exist (an id copied with its brackets, "[w1::0]", still counts), once each, with the real bullet as their current text, a rewrite that changes
  something, at most 6; keywords are deduplicated, at most 12, and dropped if longer than the 60-character skill limit.
- `react-router-dom` 7.18.4 to 7.18.7 for two high-severity advisories (GHSA-2rq8-3rm6-2w8f, GHSA-qhgm-jj2j-75wj). Both
  affect server rendering and framework-mode data loading, which the app doesn't use (client-side `BrowserRouter`
  only), but they failed the dependency audit.
- Production responses add `Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=()` and
  `object-src 'none'` to the CSP; HSTS goes from 30 days to one year (still no preload).

### Changed
- Demo starts per IP in production go from 15 an hour and 50 a day to 5 and 10 (`deploy/ecs/*.json`,
  `docs/DEPLOYMENT.md`), so one network can spend at most about $1.50 of AI a day instead of $7.50, against a daily
  allowance near $1. The settings defaults (used locally and in e2e) are unchanged.
- The system prompts no longer use em dashes.

## [1.0.0] - 2026-11-25

The first production release, for `resumeiq.jameslittlefield.net` on the shared portfolio ECS cluster. It deploys
from `main` through a CI deploy job that waits for James's approval, runs the migrations first, and smoke-tests the
service through the load balancer. The live AI budget starts at $0 and is turned on only after the go-live checks
pass. The `v1.0.0` tag goes on `main` once the deploy and its smoke checks pass; if the go-live slips, this date moves
with it.

### Added
- `deploy/`: the ECS task definitions (`ecs/web.json`, `setup.json`, `cleanup.json`, `service.json`), `deploy.sh`,
  `head-of-main.sh`, and `smoke.sh` for the shared portfolio cluster. The three tasks share one environment and one
  list of SSM secrets; the setup (migrate) task runs and must exit 0 before the service is touched.
- A `deploy` job in `ci.yml`: on `main` only, after every other job passes and the `production` environment approves, it
  builds one plain image (no provenance or SBOM), refuses a run that is not for the head of `main`, deploys, and runs the
  smoke checks. `workflow_dispatch` redeploys the current commit.
- `server/tests/test_deploy.py`: tests for the deploy files and scripts, run against a fake `aws`, `curl`, and `gh`.

### Changed
- `TURNSTILE_SITE_KEY` and `AI_MONTHLY_BUDGET_USD` move from plain environment variables to SSM parameters in
  `docs/DEPLOYMENT.md`. The budget starts at `0`; the off switch is the parameter plus a forced new deployment.
- The CI workflow's `concurrency` cancels only pull request runs, so a run by hand on `main` never cancels a deploy.
  Other runs are grouped by event, branch and commit, so a fast-forward release to `main` no longer waits behind
  `dev`'s run of the same commit.
- The OpenAPI schema's version is `1.0.0` (it had stayed at `0.1.0` since the first phase).
- pytest's `testpaths` now include `tests`, so `npm run test:server` and CI's server job run the deploy tests.

## [0.17.0] - 2026-11-20

Resume IQ is ready for a public, no-sign-up demo: one click starts a 24-hour guest behind Cloudflare Turnstile,
every Claude call is paid from a paced monthly dollar budget with a per-guest allowance, every refusal points at
editing, templates, and export, and the demo is rehearsed locally on Postgres 17 with a readiness check, a
production-like Docker run, hardened CI, and deploy notes for Phase 2.

### Added
- `GET /health/ready`: a readiness check (`SELECT 1` with a 2 s statement timeout, 200 `{"status": "ready"}` or 503
  `{"status": "unavailable"}`), answered before host validation like `/health`, which still never touches the database.
- A Playwright demo-mode suite (Chromium and WebKit, on its own Django 8013 and Vite 5182 with Cloudflare's test
  keys, AI and Turnstile mocked): the guest start, two tabs reloading together, an ended demo (on reload and on
  autosave), AI refusals, and ending the demo, each with axe scans in light and dark. And three landing screenshots
  of the sample resume (`npm run screenshots`, JPEG under 250 KB) so the landing shows the AI features with no demo.
- **The demo landing** (demo mode): one primary action, "Try the live demo", passes Cloudflare's bot check (its
  script loads only on that click, with the site key from `GET /api/demo/status`), starts a guest, and opens its
  sample resume, with "Please don't upload a real resume." under it. The page says when today's live AI budget is
  used up (before any bot check), disables the start when the demo is full, shows the server's words when a start
  is refused, and says "Your demo ended" when a demo in use ends (past its 24 hours, or ended in another tab). A
  guest who is still signed in sees "Back to your demo" instead of a second start.
- Guests see "Demo guest" in the header (never the placeholder email), no usage pill or AI usage line, and one menu
  item, "Sign out and end demo", which confirms and then deletes the demo and its resumes right away. The import
  dialog asks guests not to upload a real resume, and a guest's blank resume starts without a name or email.
- Per-guest limits so one demo guest can't fill the disk: 20 résumés, 64 KB per résumé, and 5 MiB stored in total
  (résumés, versions, and cover letters), tunable with `DEMO_GUEST_MAX_RESUMES`, `DEMO_GUEST_MAX_CONTENT_BYTES`, and
  `DEMO_GUEST_MAX_STORAGE_BYTES`. Accounts are never capped. The server's message shows in the editor's save status and
  on the dashboard.
- `manage.py cleanup_demo`, run hourly in production: deletes expired demo guests (with their data) in batches
  (`--batch-size`, default 100), charges stale AI reservations, flushes expired refresh tokens, prunes settled
  reservations older than 35 days, and prints one summary line.
- **Demo mode** (`apps/demo`): `DEMO_MODE` makes register, login, password reset, and the API schema and Swagger pages
  answer 404 (refresh, logout, and `me` stay open), and the admin can't be enabled alongside it in production. New
  settings: `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET_KEY`, `DEMO_GUEST_TTL_HOURS`, `DEMO_MAX_LIVE_GUESTS`,
  `DEMO_STARTS_PER_HOUR`, `DEMO_STARTS_PER_DAY`.
- `GET /api/demo/status`: a public, cached (60 s) flag for the SPA with `demo_mode`, `turnstile_site_key`,
  `ai_available`, `ai_reason` (`ok`, `off`, `daily_used`), and `guest_start_available`.
- **AI spend ledger** (`apps/ai/ledger.py`): a monthly dollar budget paced by day (a day may spend up to a multiple of
  an even share of what the month has left, never below a floor), a per-guest allowance, and guest fields on the user.
  Own tables in integer micro-dollars (`AIBudgetDay`, `AIReservation`), reserve before and settle after a call,
  a stale-reservation sweeper, and no lock held across a model call. Settings: `AI_MONTHLY_BUDGET_USD` (0 turns live AI
  off), `AI_PACING_MULTIPLIER`, `AI_DAILY_FLOOR_USD`, `AI_VISITOR_BUDGET_USD`, `AI_STALE_RESERVATION_MINUTES`.
  Every Claude call now goes through it (see Security below).
- **Micro-dollar pricing of Claude calls** (`apps/ai/pricing.py`): pinned per-model rates for Sonnet 5.5, Sonnet 5,
  and Haiku 5.5 (including Haiku's long-prompt tier), exact whole-micro-dollar cost and worst-case reservation
  math, and a byte-safe input-token bound. Pure math, no model or network; groundwork for a dollar budget ledger.
- **Guest demos** (`POST /api/demo/start`, demo mode only): a visitor passes a Cloudflare Turnstile check and gets a
  throwaway guest account with a sample résumé (a fictional senior engineer, ready to edit) and a refresh cookie that
  ends when the guest does (24 hours by default). Starts are limited per IP (`DEMO_STARTS_PER_HOUR`,
  `DEMO_STARTS_PER_DAY`) and capped by the number of live guests (`DEMO_MAX_LIVE_GUESTS`), each refused with plain copy
  and a `code`. A guest ends the demo with "delete account" and no password, and gets a lifetime cap on live AI calls
  (`AI_GUEST_CALL_LIMIT`, default 30) with no daily reset and no admin or `DEBUG` bypass. `User` responses carry
  `is_guest`.

### Changed
- Privacy and Terms describe the no-account demo (24-hour retention, 7-day backups, 14-day logs, Anthropic, Cloudflare,
  AWS), and the account-era wording is gone. Link previews and addresses use `resumeiq.jameslittlefield.net`.
- PostgreSQL 17 (`pgvector/pgvector:pg17`) locally and in CI, with a non-superuser `resumeiq` app role that owns its
  database in the local production run. The old `postgres_data` volume is left untouched.
- Database connections live 60 s (was 600) and must connect within 5 s. Gunicorn recycles each worker after about 1000
  requests (jittered) to cap slow memory growth.
- The compose `prod` profile now runs production-like: demo mode with Cloudflare's test keys, a zero AI budget,
  separate migrations, a read-only root filesystem, dropped capabilities, a 640 MB memory limit, and a 120 s stop grace.
- The CI Docker job smoke-tests demo mode and `/health/ready`.
- In demo mode the account pages (sign-in, register, password reset, account) redirect home, and signed-out visits
  to signed-in pages go home rather than to sign-in. If the demo status can't be fetched, the app assumes demo mode.
- A failed session refresh no longer starts another refresh from a request that comes back after sign-out.
- Every AI refusal (budget off, daily budget used, demo allowance used, rate limit, Anthropic spend limit, outage)
  returns plain copy pointing at editing, templates, and export, with a `code` the client can read. A guest whose own
  earlier AI call is still running gets 429 `ai_busy` ("Another AI request from this demo is still running. Please
  wait for it to finish, then try again.") instead of being told the allowance is used up, but only when settling
  that call could bring the guest back under the allowance.
- The session refresh has its own rate limit (`refresh`, 60/min per IP) instead of sharing login's 10/min `auth`
  limit: every page load refreshes, so an office behind one IP could be signed out. A throttled refresh answers 429
  `refresh_rate_limited` ("Too many requests from your network. Please wait a minute and try again.") with
  `Retry-After`.
- The demo status says today's live AI budget is used up below $0.40 of room (was $0.25, less than one Sonnet
  reservation of about $0.33 to $0.37).
- The deploy notes give the hourly cleanup task 256 MiB (was 128 MiB) until it is measured under load.
- **The refusal fallback can be turned off** with `AI_SERVER_SIDE_FALLBACK` (default on), and its second pass now has
  an explicit `max_tokens`. The per-user AI call limits `AI_DAILY_LIMIT` and `AI_MONTHLY_LIMIT` come from the
  environment (defaults 10 and 50).

### Fixed
- Refreshing the session of a removed user answers 401 `session_ended` (and clears the cookie) instead of a 500. The
  refresh endpoint's errors now carry a `code`: `no_session` (no cookie) or `session_ended`.
- Two tabs restoring a session at the same moment no longer sign the visitor out: a just-rotated refresh token still
  trades for an access token for `REFRESH_REUSE_GRACE_SECONDS` (default 30), as long as its successor is live. The
  rotation (blacklisting the old token, its successor, and the link between them) commits as one transaction, so the
  second tab never arrives in between and finds the old token blacklisted with no successor.
- An AI call whose guest is removed mid-call no longer fails with a 500, and a removed user gets 401 `session_ended`.
- A failed AI usage log write (a database blip after a paid answer) no longer turns the answer into a 500: the visitor
  gets the answer and the failure is logged at error level with the error's class only. The ledger also catches
  `InterfaceError` (a closed connection): the reserve still fails closed, and a failed settle still keeps the answer.
- Importing a résumé that can't be created (a guest at the résumé or storage cap) shows the server's reason, or "We
  couldn't create the resume. Please try again.", instead of failing silently.
- A refresh that answers 429, a 5xx, or a network error no longer signs the visitor out: only a 401 ends a session.
  Mid-session the request fails with the refresh's own error (not the original 401), so callers see the real cause,
  and the session stays; at load the visitor shows as signed out (never as an ended demo) and the cookie stays, so a
  reload restores the session.
- Sign-in, register, password reset, and the landing page no longer hang on the Loading splash after a cold load with
  no session: the on-load sign-out cleared the query cache while the demo status was still loading, which stranded
  it. A failed restore at load now leaves the cache alone, and every sign-out keeps the demo status (it holds no user
  data) while dropping everything else.
- Autosave retries a 401 (with its usual backoff, a bounded number of times) while the visitor is still signed in, and
  stops once signed out. The save status never shows the raw token message for a 401: it says "Couldn't save".
- The demo landing says "Live AI is off in this demo right now." when live AI is switched off, instead of saying
  today's budget is used up.
- The Swagger UI page answers 404 in demo mode with a malformed `Authorization` header too (it was a 500).
- The production image no longer logs `Control server error` at boot under the read-only root filesystem: gunicorn
  runs with `--no-control-socket`.
- The editor's Summary field has an accessible name ("Summary"), with no visual change.

### Security
- **CI security hardening**: gitleaks scans the full history on every push and pull request, a weekly dependency audit
  (`npm audit` and `pip-audit`) runs on a schedule, every workflow action is pinned to a commit SHA, and every checkout
  sets `persist-credentials: false`. `.gitleaks.toml` keeps the default rules and allows only the fake e2e test password.
- `.dockerignore` excludes every `.env*` file from the image build context.
- **The bot check fails closed**: a failed check, a timeout, a bad reply, or an unset secret never creates a guest
  (production with `DEMO_MODE` on requires both Turnstile keys, and refuses Cloudflare's test keys unless every
  allowed host is `localhost` or `127.0.0.1`). The token, secret, and visitor IP are never logged.
- The Content-Security-Policy allows `challenges.cloudflare.com` for scripts and frames only, for the bot check.
- **Every Claude call goes through the spend ledger**: it reserves its worst case (both passes when the fallback is
  on) before anything is sent and settles from real usage afterward, admins and `DEBUG` included. Known unbilled
  rejections settle to zero; a timeout, dropped connection, or unknown error keeps the full reservation. Haiku no
  longer retries automatically, so a retry can never be a second paid attempt outside its reservation.
- **Session reuse grace is access-only and bounded**: the grace path never issues a refresh cookie, needs a live
  (unexpired, not blacklisted) successor, ends at logout, follows at most five rotations, and treats a cache miss as an
  ended session. A guest's rotated token and cookie are capped at the guest's end, and an expired guest cannot refresh.
- A forged leftmost `X-Forwarded-For` entry can't change a rate-limit key or dodge the guest start limit (tested).
- `DEMO_MODE` and `AI_SERVER_SIDE_FALLBACK` are parsed strictly: true/1/yes or false/0/no (any case, spaces
  ignored), empty means the default, and anything else stops the app from starting, so a typo can't quietly reopen
  register, login, and password reset in production.
- An expired demo guest is refused (401 `session_ended`) on every authenticated route, even with a live access token,
  instead of editing and using AI until cleanup runs.
- The guest start limits count an IPv6 visitor per /64 (IPv4 stays per address), so rotating addresses within one
  /64 can't dodge them.
- AI error responses never carry exception text, `DEBUG` included: the response is always the plain refusal copy,
  and the details go to the server log (CodeQL "information exposure through an exception").
- The app refuses to start when a configured AI model (`AI_MODEL_SIMPLE`, `AI_MODEL_TAILOR`, or a fallback target)
  has no pinned price, instead of reserving it at a guessed rate. Only a model Anthropic serves that wasn't requested
  is still counted at the dearest rates, with a warning. If that startup check is ever bypassed, the call answers 502
  `ai_unavailable` with nothing reserved or sent.
- The Turnstile tests match Cloudflare's script by its parsed origin, not a URL prefix (CodeQL "incomplete URL
  substring sanitization").

## [0.16.0] - 2026-11-18

AI features move to Claude Haiku 5.5 and Claude Sonnet 5.5, the AI knows today's date, declined requests say so,
keyboard reordering moves one slot per press, and the README catches up with the pre-launch batch.

### Changed
- **README brought up to date**: password reset, account deletion, Privacy and Terms, the accessibility work, the
  Playwright and axe suite (`npm run test:e2e`), where reset emails go in development, and the production hardening.
- **AI features run on Claude Haiku 5.5 and Claude Sonnet 5.5** (were Haiku 4.5 and Sonnet 4.6). In a live
  side-by-side run of all six features on two sample résumés, the new models answered tailoring, cover letters,
  and the ATS check in about half the time, cost about 30% less overall, and stuck to the candidate's real
  experience when suggesting tailored bullets (the old model added tools and achievements the résumé didn't have).
  - Tailoring, the ATS check, and import get JSON through structured outputs instead of a forced tool call,
    which these models don't accept.
  - Every call sets an explicit effort level (low, or medium for tailoring) and leaves room for thinking in
    `max_tokens`.
  - Import uses normal capitalization for names and bullets even when the source is all caps.

### Fixed
- **AI features know today's date**: the résumé text sent to Claude now opens with it, so a summary or cover
  letter counts years of experience correctly for a role that runs to the present (both models guessed the year
  before). The summary and cover-letter prompts say to leave the number out when the dates don't support one.
- **A request Claude declines now says so**: it returns a clear "Claude couldn't help with this request" message
  (422) instead of "AI service unavailable", and doesn't count against the AI limit. Sonnet requests fall back to
  Claude Sonnet 5 on a decline, server side. A reply cut off at its token limit is an error, never partial output.
- **Keyboard reordering moves one slot per arrow press**: moving a short item past a tall one (for example
  Summary past Work experience) could jump two slots, because the library lined up edges rather than centers.
  Up and Down now center the item on the next slot, and keyboard drags are no longer clamped to the list's
  edges, so the last slot is reachable. The end-to-end test that was flaky on Linux WebKit now presses once
  and passes without retries, and a new test walks a section to the bottom and back.

## [0.15.0] - 2026-11-18

Pre-launch batch: password reset, account deletion, Privacy and Terms pages, production
hardening, an atomic AI quota, a Playwright and axe accessibility suite on Chromium and WebKit,
plus the ResumeIQ logo and the rename.

### Added
- **The ResumeIQ logo** (Claude Design; exports and history in `docs/design/logo/`): a résumé page with a
  four-point spark beside a Newsreader "ResumeIQ" wordmark. `Brand` now draws the mark inline (`BrandMark`, in
  theme ink) in the header, auth screens, and landing page, replacing the placeholder icon tile. The stock Vite
  favicon is replaced by a pixel-drawn `favicon.svg` that switches ink for dark tab bars, plus a PNG fallback,
  touch icon, `site.webmanifest`, and a 1200 × 630 link-preview image with Open Graph tags. DESIGN.md gains a
  Brand section (the mark's spark is the only sparkle in the product).
- **Password reset**: "Forgot?" on the sign-in page now leads to `/forgot-password`, which emails a one-hour,
  single-use link to `/reset-password` (`POST /api/auth/password-reset` and `/password-reset/confirm`). The request
  always answers the same way (even if sending fails), so it can't reveal whether an email has an account. A
  successful reset revokes every refresh token, so other devices are signed out within 15 minutes. The link's
  host comes only from `CLIENT_URL` (never the request's Host header; if it's unset, nothing is sent and an error is
  logged), and the uid and token ride in its URL fragment, so they never reach server access logs; the reset page
  also strips them from the address bar. Confirming locks the user row, so a link can't be used twice
  concurrently. Requests have their own `password-reset` throttle (5/hour per IP); confirm uses the `auth` scope.
  Email: `EMAIL_BACKEND` and `DEFAULT_FROM_EMAIL` come from env; dev prints mail to the runserver console, and
  production defaults to the dummy backend (nothing sent, a warning logged) until a real provider is configured.
- **Account deletion**: `POST /api/auth/delete-account` (password required) permanently deletes the user and all
  of their résumés, versions, cover letters, and AI usage logs, revokes their refresh tokens, and clears the cookie.
- **Account page** (`/account`, from the header menu): name and email, plus a password-confirmed "Delete account"
  dialog.
- **Privacy Policy and Terms of Use** pages (`/privacy`, `/terms`), written from the app's actual data flows
  (plain-language drafts pending review). The landing and auth footers now link Privacy, Terms, and a Contact
  email, and the register page notes that creating an account accepts them.
- **End-to-end and accessibility suite** (`npm run test:e2e`): Playwright on Chromium and WebKit (Safari's engine)
  at 1280 × 800, plus a WebKit tablet pass at 820 × 1180. It boots its own Django (8012, throwaway
  `resume_builder_e2e` database) and Vite (5181), mocks every `/api/ai/` call, and follows real password-reset links.
  Every page state (landing, register, login, forgot and reset password, dashboard, import, editor, template
  gallery, export menu, tailor, improve bullet, summary, ATS check, cover letters, history, account and account
  deletion, Privacy, Terms) gets an axe scan (WCAG 2.0/2.1 A and AA) in light and dark, and a keyboard pass checks
  focus visibility, focus traps, and focus return. The Vite proxy target is now set by `VITE_API_TARGET`.
- **CI `e2e` job** runs the suite on Postgres 15 and uploads the Playwright report on failure (not a required check).
- **Skip to main content** link: the first tab stop on every page, visible on focus, jumping to the page's `<main>`.
- **Manual pre-launch QA checklist** in `docs/qa/2026-11-prelaunch-checklist.md` (real Safari, VoiceOver, zoom,
  keyboard, reduced motion, dark mode).

### Changed
- **README refreshed for release**: the feature list now covers import, cover letters, the ATS health check, version
  history, six templates and fonts, and DOCX/text export; adds CI badges, a security summary, the production-image
  command, and `gen:api`; drops the not-yet-written `DEPLOYMENT.md` link and the stale Swagger note.
- **Faster asset delivery**: the built SPA is precompressed (gzip + Brotli, main bundle 429 kB → 120 kB) at image
  build, Vite's hashed `/assets/` are cached for a year, the SPA shell is `no-cache`, and `site.webmanifest` is
  served as `application/manifest+json`.
- **Database connections are health-checked** before reuse, so an RDS restart or failover doesn't cost a 500.
- **`RUN_MIGRATIONS=0`** turns off the migrate-on-start in `docker-entrypoint.sh` (for multi-task deploys).
- **Renamed to ResumeIQ** (descriptor: "AI resume builder"). The header, auth and landing lockups now
  share one `Brand` component, the page title reads "ResumeIQ: AI resume builder", the API schema title is
  "ResumeIQ API" (Orval client regenerated), the root package is `resumeiq`, and the theme preference is
  stored under `resumeiq-theme` (was `srb-theme`). The GitHub repo, folder, and CI image tag keep the
  `smart-resume-builder` slug. A Claude Design logo brief is in `docs/design/logo-brief.md`.
- **Faster first load**: each page (landing, login, register, dashboard, editor) is now its own lazily loaded
  chunk, so visitors download only the page they open. The main bundle drops from ~698 kB to ~426 kB
  (216 kB to 139 kB gzipped) and the build no longer warns about oversized chunks.

### Security
- **The password-similarity check now runs**: registration validated the password on its own, so Django's
  `UserAttributeSimilarityValidator` never saw the user and a password like the email address was accepted. It now
  compares against the email and name at registration and password reset.
- **Sign-out clears cached data**: every sign-out path (header menu, failed session refresh, account deletion) now
  clears the TanStack Query cache, so one person's résumés are never shown to the next person on the same browser.
- **`djangorestframework` 3.17.2 → 3.18.2 and `Brotli` 1.2.0 → 1.2.1** for newly published advisories
  (CVE-2026-114136, CVE-2026-114137, CVE-2026-114138; PYSEC-2026-4322). Only those two pins and their hashes
  change; the API schema and generated client are unchanged.
- **`follow-redirects` 1.16.1 → 1.16.2 and `zod` 4.4.3 → 4.6.7** for two new high-severity advisories
  (GHSA-mrwp-f3q8-3g9p: custom credentials could follow redirects; GHSA-mrhx-c7xc-m3w5: memory exhaustion
  validating oversized constrained collections). Lockfile-only change.
- **`follow-redirects` 1.16.0 → 1.16.1** (pulled in by axios) for two high-severity advisories where credential
  headers could survive a cross-origin redirect (GHSA-q3jh-wrc6-jgq8, GHSA-8r9p-f939-6h3c). Lockfile-only change.
- **`certifi` 2026.10.18 → 2026.10.19** (pulled in by the HTTP clients) for PYSEC-2026-4320. Only that pin and its
  hashes change in `server/requirements.txt`.

Pre-launch hardening (production settings fail closed).
- **CORS fails closed**: `CLIENT_URL` defaults to the Vite dev server only under `DEBUG`; in production an unset
  `CLIENT_URL` allows no cross-origin requests (the SPA is same-origin there).
- **`DATABASE_URL` is required in production**: settings raise `ImproperlyConfigured` instead of quietly falling
  back to the local database. The image build passes a throwaway value to `collectstatic`.
- **Django admin is off in production**: `/admin/` is mounted only under `DEBUG` or with
  `DJANGO_ADMIN_ENABLED=True`, so it's a 404 otherwise.
- **No browsable API in production**: DRF renders JSON only when `DEBUG` is off (Swagger UI is unaffected).
- **`section_order` is validated**: only the five known section keys, each at most once. Existing saved orders
  still load, duplicate, and restore.
- **CSP on every WhiteNoise response**: WhiteNoise now sits just inside the CSP middleware instead of ahead of it,
  so `/index.html` and SPA assets (including SVGs) get the `Content-Security-Policy` header too.
- **AI quota is reserved atomically**: one conditional `UPDATE` claims a call before the AI request runs (zero rows
  means 429), so concurrent requests can't overspend the daily or monthly limit. Any failure during the AI call
  (not only upstream errors) refunds it, and only within the same day and 30-day period it was claimed in. The
  daily and monthly resets are conditional too, so a stale read can't erase a reservation.
- The "no CSP under `DEBUG`" test now hits a route that goes through the middleware (`/health` answers first).

Fixes from the 2026-10-18 pre-deploy review (security + deploy readiness).
- **Sessions survive past 15 minutes, and logout always revokes**: refresh and logout ran DRF authentication, so
  the SPA's expired in-memory Bearer made them 401 before the view ran. The silent refresh failed (users were
  logged out mid-session) and logout left the 7-day refresh cookie valid. The public auth views now skip
  authentication, and the client never sends the Bearer to `/api/auth/*`.
- **Admin is granted only by `manage.py set_admin <email>`**: it was granted to whoever registered an
  `ADMIN_EMAILS` address, unverified. `ADMIN_EMAILS` is removed.
- **Throttles are shared**: DRF throttles use Django's database cache (table created by a migration) instead of
  per-process LocMemCache, so the configured limits hold across gunicorn workers and ECS tasks.
- **AI cost bounded per call**: résumé text sent to Claude is capped at 20k characters.
- **Python dependencies fully locked**: `server/requirements.in` holds the direct pins; `server/requirements.txt` is
  now a generated lock of every transitive dependency with hashes, installed with `--require-hashes` (Docker, CI,
  `install:server`). CI pins `pip-audit`. A `dependabot.yml` opens weekly update PRs into `dev`.

### Fixed
- **Accessibility fixes from the audit**:
  - Dialogs return focus to what opened them (Radix only does that for its own Trigger, so focus fell to the page
    body); a dialog opened from a menu returns to the menu's button. When the opener was deleted, focus goes to the
    dialog it sat in (deleting a cover letter) or to `<main>` (deleting a résumé); delete dialogs now close only
    after the list has refreshed, so that fallback applies.
  - Menus are non-modal, so opening one no longer hides the rest of the app from screen readers (axe
    `aria-hidden-focus`). Clicking a dashboard card to dismiss its menu just closes the menu.
  - Dashboard cards were `role="button"` with the options button nested inside; the title is now a link stretched
    over the card, and card titles are `h2`s.
  - Template gallery thumbnails held focusable résumé links inside each button (now inert), and the buttons'
    labels didn't match their visible text.
  - The account menu's label left out its visible initials (WCAG 2.5.3).
  - Missing-keyword chips in Tailor were 4.4:1 in light mode; they now use ink text on the tint.
  - The primary button's hover dropped below 4.5:1 in dark mode; it now brightens instead of fading.
  - Unlabeled fields (bullets, job descriptions) gained labels; field errors and hints are tied to their input with
    `aria-describedby` and `aria-invalid`.
  - Repeated controls say which item they act on ("Remove bullet 2 from Acme Corp", "Reorder Summary", "Delete
    Platform role"); jobs, schools, and projects are named by company, school, or project name.
  - Drag-to-reorder announces the item's name and position instead of its internal ID.
  - The editor has a `<main>` landmark, a page `h1`, and section headings (`h2`) around its collapsible panels.
- **A failed delete says so**: if deleting a résumé or a cover letter fails, the confirm dialog stays open with the
  reason and the button re-enabled, instead of silently doing nothing.
- **Form fields have visible borders**: inputs and text areas used the 1.2:1 hairline; a new `input-border` token
  (light `#878278`, dark `#7C776E`) gives at least 3:1 against page and card in both themes (WCAG 1.4.11).
- **Signing out or deleting the account lands on the home page**: the route guard saw the session end before the
  app's own navigation and sent the user to the sign-in form instead. Later visits to a protected page while signed
  out still go to the sign-in form.
- **Opening a deep link in development no longer bounces to the dashboard**: React StrictMode ran the session
  restore twice in the same tab, and the second refresh (with a token the first had just rotated) signed the user
  out. The restore is now single-flight within a tab. Two tabs refreshing at the same moment can still race; that
  needs a server-side reuse grace window and is a follow-up.
- **The AI now sees the whole résumé**: the text sent to Claude (summary, tailor, cover letter, ATS check)
  left out every date, location, the headline, and contact details, so the ATS check reported dates and
  contact info as missing when they were on the page, and generated summaries guessed the years of experience.
  It now includes employment and graduation dates ("Mar 2022 to Present"), locations, and the headline, and
  says which contact details exist without sending their values. Duplicate bullets also get their own IDs.
- **One button height inside dialogs**: Generate (new cover letter), Analyze match (Tailor), and both buttons in
  every confirm dialog fell back to the 40px default while the rest of each dialog used 32px, so Generate sat
  next to a shorter Back and confirm dialogs looked heavier than the modals they open over. They're now 32px,
  and DESIGN.md §4 records the rule: 40px for page actions, 32px for toolbars and everything inside dialogs.
- **Résumé headings use the résumé's font**: a global style set every `h1`/`h2`/`h3` in the app's Newsreader,
  including the résumé's name, section headings, and job, school, and project titles. Serif templates showed
  Newsreader instead of Georgia, the sans templates (Modern, Banner, Minimal) mixed serif headings with Arial
  text, a font picked in the Document font picker only changed body text, and exported PDFs carried the app's web
  font. Headings inside the document (`.resume-document`) now inherit its font, so the preview, gallery, history
  and import previews, and PDF all match DESIGN.md §2; app headings are unchanged.
- **Import shows why a file couldn't be read**: an unsupported, too-large, or text-less file now shows its own
  message (for example "Unsupported file type. Upload a PDF or DOCX, or paste the text instead.") instead of the
  generic "Something went wrong generating that." The file read and the AI call are handled separately, so AI
  failures still show the server's message.
- **Dragged sections and entries keep their shape**: drag to reorder translated the dragged item and also scaled
  it to the item it was over, so a short section stretched when it passed a tall one (always visible with
  keyboard dragging). `SortableList` now applies the translate only.
- **No em dashes in the interface**: the register subtitle, the import, tailor, and ATS modal descriptions, the
  empty cover-letter list, the six template descriptions, the file-upload errors, and the score meter's
  screen-reader label now use commas, colons, or periods. New cover letters default to "{résumé title} cover
  letter", and the Word and plain-text exports separate the role from the company with " | " (shared
  `experienceTitle` helper).
- **ALB health checks**: `/health` is answered by the first middleware, before `ALLOWED_HOSTS` validation and the
  SSL redirect. The ALB sends the task IP as `Host`, which Django rejected with a 400, so the first deploy would
  never have gone healthy.
- **Long AI calls no longer stall the server or time out silently**: gunicorn runs `gthread` workers (2 × 8
  threads, `--keep-alive 185`, `--graceful-timeout 110`), so a few slow AI calls can't starve `/health`. The
  Anthropic client times out at 100s with no retries (Haiku: 30s, 2 retries) instead of the SDK's 10 minutes, the
  client's axios timeout is 125s, and a 504 or timeout shows "That took too long. Please try again."
- **Production errors are logged**: a console `LOGGING` config sends 5xx tracebacks to stdout (CloudWatch), and
  every AI failure logs its feature, error type, status, and request id (never prompts or résumé text).
- **Duplicating a résumé with a 100-character title** no longer fails with a 500 (the title is trimmed to fit
  " (Copy)").
- **Importing a résumé with more than 10 education entries** no longer fails: parse-resume caps each list at the
  résumé serializer's limits.
- **Autosave retries failed saves**: a rate-limited (`429`, honoring `Retry-After` up to 2 minutes),
  server-error, or offline save is retried with backoff (2s doubling to 30s) and the editor shows "Couldn't
  save, retrying…" instead of stopping at "Couldn't save". A newer edit's save always supersedes a retry.
  After the editor closes, its last save gets up to 5 retries; if the résumé is reopened first, the new editor
  shows those edits as unsaved and saves them itself, and the old retries stand down. Saves for a résumé run
  one at a time, so a closed editor's slow save can't land after a newer one. Errors that won't fix themselves
  (other 4xx, cancellations) still show "Couldn't save".
- **A page that fails to load no longer blanks the app**: if a page's code can't be downloaded (offline, or
  stale files right after a deploy) or the page crashes, a "This page didn't load" screen offers a Reload. The
  dashboard keeps its header while its page loads.
- **Template previews blank in Safari and DuckDuckGo**: system WebKit doesn't paint absolutely positioned
  content inside a `<button>`, so every template-gallery thumbnail (and the selected check badge) was empty.
  The thumbnail and badge now share one grid cell instead, and the page is shrunk with `zoom` like the History
  preview.
- **Primary buttons glowed on hover**: `hover:shadow-accent` collided with the `accent` color name, so
  Tailwind painted the shadow in solid accent (a wide halo, bright green in dark mode). The shadow is now
  `shadow-cta`, a small 12% lift, and hover also shifts the fill to `accent/90` so the change is visible.
- **Template previews ignored the section order**: the gallery thumbnails always used the default order, so
  a résumé with reordered sections previewed differently from how it renders. They now use the résumé's order.

## [0.14.0] - 2026-10-18

Résumé version history.

### Added
- **Version history in the editor**: a new **History** button opens a version browser for the résumé. The list
  is grouped by day (automatic checkpoints, saved versions tagged "Saved", and safety checkpoints), and the
  selected version shows a read-only preview of the document. Save the current state as a named version,
  rename or delete versions, or **Restore** one (after a confirm); restoring saves the current state first, so
  it can be undone from the same list, and the editor reloads with the restored résumé.
- **"Before tailoring" checkpoint**: Tailor's **Apply to this résumé** saves a version first, so a tailoring pass
  can be rolled back from History.
- **Résumé version history (API)**: a new `ResumeVersion` model and user-scoped `/api/resume-versions/`
  endpoints (list with `?resume=`, get, save, rename, delete, and `restore`). The server checkpoints a résumé's
  previous state automatically on the first change of an editing session (when the newest version is over 10
  minutes old), users can save named versions (up to 20 per résumé), and restoring snapshots the current state
  first so it can be undone. The newest 30 automatic versions are kept per résumé; saved versions are never
  pruned. Covered by the `writes` throttle.
- `useAutosave` exposes `flush()` (save a pending edit now) and `abandonPending()`; an `EditorSession` context
  makes them available to top-bar modals. `Modal` gains `size="xl"`.

### Security
- The `resume` field on cover-letter (and version) writes is now scoped to the requesting user, so another
  user's résumé and a nonexistent one return the same error instead of revealing which ids exist.

### Fixed
- Duplicating a résumé (including **Save as tailored copy**) now keeps its document font and section order.
- Autosave no longer marks edits typed while a save is in flight as saved; they're saved by the next save
  instead of waiting for another keystroke.

## [0.13.0] - 2026-10-18

Pre-deploy batch: security hardening and audit fixes, document customization, section reordering,
DOCX/text export, tailored copies, cover letters (generate, save, manage), the ATS health check, and CI.

### Security
- **Dependency updates** from the new audit: Django 5.2.15 → 5.2.18 and Django REST framework
  3.17.1 → 3.17.2 (security patch releases); `npm audit fix` updates client transitive dependencies,
  including axios and `@xmldom/xmldom`. Remaining advisories are moderate or dev-only (Tailwind 3's build
  tooling; fixing them means Tailwind 4).
- The deliberate no-HSTS-preload `check --deploy` warning (`security.W021`) is now silenced in production
  settings, so CI can fail on any new deploy warning.
- **Write rate limit on résumé and cover-letter CRUD**: a per-user `writes` throttle (120/min) on create,
  update, delete, and duplicate under `/api/resumes/` and `/api/cover-letters/`. Reads are never throttled,
  and editor autosave (800ms debounce) stays well under the cap.
- **Refresh token moved to an `httpOnly` cookie; access token is memory-only.** The long-lived refresh
  JWT is now set as an `HttpOnly`/`Secure`(prod)/`SameSite=Lax` cookie scoped to `/api/auth` — no longer
  readable by JS. The short-lived access token lives only in memory (nothing auth-related is persisted to
  `localStorage`), so the app performs a silent `/api/auth/refresh` on load to restore the session (guards
  gain a brief loading splash). Access token lifetime 15 min, refresh 7 days. New
  `POST /api/auth/logout` clears the cookie; `SameSite` is the CSRF defense (all mutating endpoints are
  `Bearer`-authed and CSRF-immune). Login/register responses no longer include `refresh`.
- **Security audit hardening** (full front + back audit ahead of the Phase 10 deploy):
  - **`DEBUG` now defaults to `False` (fail-closed)** — an unset `DEBUG` means production behavior
    (CSP on, `Secure` cookies, AI limits enforced, real `SECRET_KEY` required). Local dev now requires
    a repo-root `.env` with `DEBUG=True` (see `.env.example`).
  - **Refresh tokens rotate and can be revoked**: SimpleJWT `token_blacklist` app added (new migration);
    every `/api/auth/refresh` rotates the cookie and blacklists the old token, and logout blacklists the
    cookie's token — a leaked refresh token no longer survives to its 7-day expiry. Logout also gains the
    `auth` throttle scope.
  - **Production HTTPS settings**: `SECURE_PROXY_SSL_HEADER` (ALB terminates TLS), `SECURE_SSL_REDIRECT`
    (env-overridable; `/health` exempt for ALB health checks), HSTS (30 days, incl. subdomains, no preload),
    and `Secure` session/CSRF cookies for the admin. `manage.py check --deploy` is clean apart from the
    deliberate no-preload warning.
  - **Throttle keys hardened for the ALB**: DRF `NUM_PROXIES=1`, so IP throttles key on the real client IP
    instead of the spoofable full `X-Forwarded-For` header.
  - **OpenAPI schema + Swagger UI are login-gated in production** (still open in dev for Orval).
  - **Dependency hygiene**: `npm audit fix` clears a high-severity `form-data` advisory (transitive via
    axios; 0 vulnerabilities now); `server/requirements.txt` pinned to exact versions for reproducible
    image builds.
  - **Container**: the Docker image now runs as a non-root `app` user; local Postgres in `docker-compose.yml`
    binds to `127.0.0.1` only.
  - **Misc**: AI usage counters increment atomically via `F()` expressions (no lost updates under concurrent
    calls); résumé/JD file import rejects files over 10 MB before parsing.
- **Rate-limiting**: scoped DRF throttles — an `auth` scope on login/register (blunts brute force,
  keyed by IP) and an `ai-burst` per-user guard on the AI endpoints that complements the existing
  daily/monthly usage quota.
- **AI errors masked in production**: the AI `502` now returns a generic message when `DEBUG=False`
  (the raw upstream string is still shown in dev). No more leaking internals to clients.
- **Content-Security-Policy**: a production-only CSP header on every response (no-op under `DEBUG` so
  Vite's dev server keeps working). The policy allows the Google Fonts hosts (Newsreader/Inter) and
  same-origin scripts/API; `frame-ancestors 'none'`.

### Added
- **Continuous integration** (GitHub Actions, on PRs and pushes to `dev`/`main`): client lint, typecheck,
  tests, and build; server system checks, production `check --deploy`, missing-migration check, and pytest
  on Postgres 15; OpenAPI schema validation plus a check that the committed Orval client is up to date;
  a Docker image build with a boot-and-curl smoke test; and a dependency audit (`npm audit` on production
  deps, `pip-audit`). CodeQL scans JavaScript/TypeScript, Python, and the workflows on every PR and weekly.
- `.nvmrc` (Node 22), used by CI and local `nvm use`.
- **Warning before discarding AI suggestions**: closing an AI modal (X, Esc, or clicking outside) while it
  holds an unused or in-flight result now asks for confirmation first. Covers Improve bullet, Generate
  summary, Tailor to JD (including **New analysis**), Import résumé (while parsing, in review, and **Start
  over**), and the cover-letter editor (generating, or an unsaved generated or edited letter, including its
  **Back** button). Built on a shared `useDiscardConfirm` hook, exposed on `Modal` as an opt-in
  `confirmDiscard` prop.
- **Regenerate a cover letter from its stored job description**: the cover-letter editor has a
  **Regenerate** button that drafts a fresh letter from the saved JD (uses 1 AI credit; not saved until you
  click Save). It asks before replacing edits you've made by hand.
- **Saved cover letters**: AI-generated cover letters can now be saved to the résumé they were generated
  from — the editor's AI menu opens a **Cover letters** manager listing this résumé's letters, where you can
  generate a new one, reopen and edit any letter, copy / download `.txt`, or delete it. Letters store their
  job description for context and are capped at 25 per résumé (oldest pruned). New `CoverLetter` model +
  user-scoped `/api/cover-letters/` CRUD in `apps/resumes`; generation still uses `/api/ai/cover-letter`.
- **AI cover-letter generator**: a new editor AI action drafts a tailored cover letter from the résumé and a
  pasted-or-uploaded job description (Sonnet), shown in an editable field with copy-to-clipboard and `.txt`
  download. Usage-gated; graceful `502` without an API key.
- **AI ATS health check**: a new editor AI action scores the current résumé for ATS-readiness (0–100, no job
  description needed) via forced tool-use, and lists specific issues and recommendations (reuses `ScoreMeter`
  and the score-band convention). Usage-gated.
- **Save a tailored copy per job**: in the Tailor-to-JD modal, accepted bullet rewrites and keywords are now
  *picked* (not applied immediately), then sent to one of two destinations — **Apply to this résumé** (in place,
  as before) or **Save as tailored copy**, which duplicates the résumé, applies the picks to the copy, and opens
  it, leaving the original untouched. Reuses the existing duplicate + patch endpoints (no backend change); the
  apply logic is a tested pure `applyTailoring` helper.
- **Export to DOCX and plain text**: the editor's Export button is now a menu — **PDF** (as before), **Word
  (.docx)**, and **Plain text (.txt)**. Both new formats are built from the résumé content (not scraped from
  HTML) so they're clean and ATS-safe, follow the saved section order, and the `.docx` uses the chosen
  document font. The `docx` library is lazy-loaded into its own chunk, so the main bundle is unaffected.
  Shared date/format helpers were extracted so every output (preview, PDF, DOCX, text) reads identically.
- **Reorder résumé sections**: drag the section panels in the editor (Summary, Experience, Education, Skills,
  Projects) to change their order in the document — e.g. put Skills directly under Summary. Reuses the
  existing `@dnd-kit` drag infrastructure; the header stays pinned at the top. Order persists per résumé
  (new `section_order` field; empty = the canonical order, so existing résumés are unchanged) and the live
  preview + exported PDF follow it.
- **More templates (6 total)**: three new ATS-safe, single-column templates — **Executive** (left serif,
  quiet headings), **Minimal** (airy sans), and **Editorial** (centered serif) — added to Classic/Modern/Banner
  via a new section-heading style axis in the template registry.
- **User-selectable document font**: a curated set of ATS-safe typefaces (Georgia, Times New Roman, Garamond,
  Arial, Helvetica, Calibri) selectable per résumé, independent of the template (new `document_font` field;
  blank = the template's default). The picker lives in the template gallery; the live preview and exported PDF
  both reflect the choice.
- **Tailor to JD — file upload**: the Tailor-to-job-description modal now accepts a **PDF or DOCX**
  upload in addition to pasting. The file is read in the browser (reusing the import feature's
  extractor, now generalized to `extractFileText`) and its text fills the editable job-description
  box, so the user can trim boilerplate before analyzing. Client-only; no AI credit is spent on
  extraction and the file never leaves the browser.

### Changed
- App display font swapped from **Fraunces** to **Newsreader** (editorial serif that pairs more naturally
  with the Inter body). Centralized change via the `font-display` token — the Google Fonts `@import`
  (`index.css`) and `tailwind.config.ts` `display` family — so all app-chrome headings update through the
  token. The résumé document/PDF (Georgia/Arial) and `font-sans` (Inter) are unaffected. Design docs
  (`DESIGN.md`, `CLAUDE.md`, `README.md`, `PLAN.md`) updated to match.
- The Tailor modal stays open while **Save as tailored copy** runs, so its duplicate-then-patch steps can't be
  interrupted. A résumé parse that finishes after you discarded it is now ignored instead of reappearing the
  next time Import opens.
- README prerequisites now list Node 22 (matches `.nvmrc` and the Docker build stage) and React 19.
- Orval 8.20 → 8.43 (via `npm audit fix`); the regenerated API client adds named mutation-variable types
  and mutation-key helpers. No API or behavior change.

## [0.12.0] - 2026-06-30

Feature B — import an existing résumé.

### Added
- **Import résumé**: a dashboard action to bring in an existing résumé. Text is extracted in the browser
  (PDF via `pdfjs-dist`, DOCX via `mammoth`, both lazy-loaded; the file never leaves the client), parsed by
  Claude (Sonnet) via a forced tool-use `parse-resume` endpoint into structured `ResumeContent`, then shown
  in an in-modal **review** (live `ResumeDocument` preview) — a new résumé is created only on confirm and
  opens in the editor.
- Backend `POST /api/ai/parse-resume` mirrors the tailor endpoint (usage-gated, recorded as `parse-resume`,
  graceful 502 without an API key); the parse service assigns entry UUIDs and normalizes email/URL fields so
  the result passes the strict résumé-content validation.
- Tests: parse normalization (ids, email/URL coercion), the parse view (gate/usage/502), `extractResumeText`
  (PDF/DOCX/empty/unsupported), and the import modal (parse → review → create, plus error handling).

### Changed
- The résumé document renders `linkedin`/`github`/`website` as **labeled clickable links** (LinkedIn ·
  GitHub · Website) instead of raw URLs, in both the preview and the exported PDF. Only `http(s)` URLs are
  linked (scheme-validated); any other scheme falls back to plain text (stored-XSS guard).

### Notes
- Import counts against the AI usage limits (10/day · 50/month). Text-based PDFs only — no OCR for scans.

## [0.11.0] - 2026-06-29

Feature C — templates (client-only; no backend/schema changes).

### Added
- **Visual template gallery** replacing the dropdown: a modal showing each template as a live, scaled-down
  preview of the user's actual résumé (reuses `ResumeDocument`), click-to-select with an accent ring + check.
- **Third template — "Banner"**: a full-bleed navy header band with the name/headline/contacts reversed out
  in white; the body reuses Modern's ATS-safe single-column layout. Real selectable text on color (ATS-safe),
  prints in the PDF (`print-color-adjust: exact`), and stays light in dark mode.
- **Template registry** (`features/templates/templates.ts`): templates are now data (id/label/description +
  style config) instead of an `isModern` boolean; one source of truth for the document, the gallery, and the
  dashboard card label.
- Tests: registry/`getTemplate` fallback, `ResumeDocument` Banner header, `TemplateGallery` select-and-close.

### Changed
- Dashboard résumé cards show the template's display label (e.g. "Banner template") instead of the raw slug.
- Removed `TemplateSwitcher` (superseded by the gallery).

## [0.10.0] - 2026-06-29

Feature A — editor & document polish (client-only; no backend/schema changes).

### Added
- **Drag-to-reorder** with `@dnd-kit`: a reusable `SortableList` (render-prop drag handle, pointer +
  keyboard sensors, vertical-axis modifier) powers reordering of Work Experience, Education, and
  Projects entries (RHF `useFieldArray.move()`) and bullets within a work experience (stable
  per-bullet ids over the `string[]` value). Existing autosave persists the new order.
- **Dark-mode toggle** for the app chrome: a Zustand + `persist` `theme` store (`srb-theme`, defaults
  to the OS preference) toggles the `.dark` class on `<html>`; a sun/moon button in `AppHeader`. The
  resume document and exported PDF stay light (explicit paper/ink colors, not theme tokens).
- Tests: theme store (toggle/persist/OS-default/apply), `ResumeDocument` headline present/absent,
  `SortableList` render + labeled handles.

### Notes
- The resume document already rendered `personalInfo.headline` under the name (Classic-centered /
  Modern-left); this cycle adds its test coverage.
- Drag handles are keyboard-operable and labeled; the drag transition is gated behind
  `prefers-reduced-motion`.

## [0.9.0] - 2026-06-13

Phase 9 — containerization.

### Added
- **Multi-stage `Dockerfile`**: stage 1 (Node) builds the React SPA; stage 2 (Python 3.12) installs the
  server, copies the built SPA, runs `collectstatic`, and serves everything via **gunicorn** (~384 MB image)
- **Single-container serving**: Django + WhiteNoise serve the API (`/api/*`), the hashed SPA assets, Django/
  admin/Swagger static, and a catch-all that returns `index.html` for client-side routes (deep-link safe)
- `docker-entrypoint.sh` runs `migrate` on start, then gunicorn (`--timeout 120` so long Claude calls
  aren't killed by the 30s default; access logs to stdout for CloudWatch)
- `.dockerignore` excludes `node_modules`/`.venv`/**`.env`**/caches/build output — keeps the dev API key and
  cruft out of the image (the Phase 7 security follow-up)
- `docker-compose.yml` gains an opt-in `app` service (`--profile prod`) to run the production container locally
  against the Postgres service; default `docker compose up -d` still runs only the db

### Security
- Production image carries no secrets; `.env` files are git- and docker-ignored, so the dev `ANTHROPIC_API_KEY`
  never ships in the image (Secrets Manager supplies prod values in Phase 10)

## [0.8.0] - 2026-06-13

Phase 8 — client test suite.

### Added
- **Vitest + React Testing Library** harness (jsdom, jest-dom matchers, setup/cleanup) wired into
  `npm run test:client` / root `npm run test`
- Unit tests: `format` (initials, relative time), `editorSchema` (draft-friendly validation, YYYY-MM,
  email), `ScoreMeter` (band labels, a11y progressbar), `aiError` (429/502/generic mapping + usage sync)
- Component tests (mocked generated hooks): route guards (protected/public redirects), `LoginPage`
  (validation + submit), `ImproveBulletButton` (suggestion → Accept flow)
- 21 client tests across 7 files; full suite (`npm run test`) now runs 21 client + 28 server green

## [0.7.0] - 2026-06-13

Phase 7 — AI features (Claude).

### Added
- **`apps/ai`** — Claude-powered endpoints under `/api/ai/`: `improve-bullet`, `generate-summary`, `tailor-jd`.
  Model split (env-overridable `AI_MODEL_SIMPLE`/`AI_MODEL_TAILOR`): **Haiku 4.5** for the simple rewrites,
  **Sonnet 4.6** for tailor-to-JD. Opus/Fable are not used.
- **Tailor-to-JD** returns structured JSON via Claude tool-use: 0–100 match score, missing keywords, and
  per-bullet rewrites (each noting which keywords it "adds").
- **Usage gate / cost protection** — per-user daily (10) + monthly (50) counters with automatic reset;
  admins and `DEBUG` bypass; over-limit returns `429`; every call recorded in `AIUsageLog` (success/failure).
  Failed calls don't consume quota. AI not configured → graceful `502`.
- **Editor UI** — per-bullet "Improve with AI" (before/after, Accept/Regenerate); AI menu → Generate summary
  (before/after) + Tailor-to-JD modal (banded score meter with text labels, missing-keyword chips that add to
  Skills, suggestion cards that apply to bullets); usage shown in the menu + header pill; friendly 429/502.
- Orval-generated AI hooks (`useImproveBullet`/`useGenerateSummary`/`useTailorJd`) + types.
- pytest AI suite (9 tests, Anthropic client mocked — no key needed to build/verify).

### Security
- AI endpoints are auth-required and user-scoped; the API key and system prompts stay server-side (never sent
  to the browser); cost is bounded by the per-user gate plus an external workspace spend cap.

## [0.6.0] - 2026-06-12

Phase 6 — PDF export.

### Added
- **Client-side PDF export** (`react-to-print`): the editor's Export PDF button prints the live
  `ResumeDocument` (so the PDF is exactly the preview) to the browser's print / Save-as-PDF dialog —
  Letter page, 0.5in margins, filename derived from the resume title

### Changed
- `ResumeDocument` padding moved to a utility class with `print:p-0` so the printed page relies on the
  `@page` margins rather than the on-screen padding

## [0.5.0] - 2026-06-12

Phase 5 — split-screen resume editor.

### Added
- **Editor** at `/resumes/:id` (full-screen, own top bar): structured form (React Hook Form + Zod) on the
  left ↔ **live document preview** on the right, with **debounced autosave** (validates, then PATCHes).
  Autosave keeps the query cache coherent (writes saved data back to the `getResume` cache + invalidates the
  dashboard list) and **flushes on unmount**, so navigating away and back always shows your latest edits
- **Shared `ResumeDocument` template** (Classic = Georgia / Modern = Arial, ATS-safe, Letter width) — the
  single source for both the live preview and the Phase 6 PDF
- Collapsible form sections: Personal Info (incl. professional title), Summary, Work Experience (with a
  bullet editor), Education, Skills + Projects (tag inputs); reusable TagInput / BulletEditor / Textarea
- Editor top bar: inline-editable title, **save indicator** (Saved / Saving… / Unsaved / Couldn't save),
  template switcher, and AI + Export PDF placeholders (Phases 6–7)
- `personalInfo.headline` field added to the resume content

### Changed
- Resume content validation is now **draft-friendly**: blank fields are allowed while editing so autosave
  never fails on partial input; formats (email, URL, `YYYY-MM`) are still enforced when a value is present,
  and the structure + list caps still hold

## [0.4.0] - 2026-06-11

Phase 4 — client foundation.

### Added
- **Orval-generated API client** (`client/src/api/generated/`) from the Django OpenAPI schema —
  typed axios + TanStack Query hooks (`useLogin`/`useRegister`/`useListResumes`/`useCreateResume`/…);
  Zod generation off; `npm run gen:api` regenerates schema + client
- **Auth flow:** Zustand store (tokens persisted to localStorage), axios interceptors (Bearer attach +
  single-flight token refresh on 401), React Router with protected/public-only route guards
- **UI primitives** (Editorial Ink, token-driven): Button, Input, Label, Field, Card, Spinner,
  DropdownMenu + ConfirmDialog (Radix-based, accessible), UsagePill
- **Pages:** landing, login, register (React Hook Form + Zod, password toggle, API error mapping),
  and a dashboard (list/create/duplicate/delete with confirm dialog, empty state, resume cards) — built
  against `screens/5` and `screens/3`. Placeholder editor route for Phase 5.
- App shell/header (brand, AI-usage pill, account menu + sign out)

### Changed
- Auth endpoints now declare typed request/response schemas (`AuthResponse`, refresh response) and the
  `ai_usage` field is typed (`AIUsage`) — so the generated client has correct types
- TanStack-friendly token config (Tailwind colors use `<alpha-value>` for opacity utilities)

## [0.3.0] - 2026-06-11

Phase 3 — resumes API.

### Added
- `Resume` model: UUID pk, `user` FK (cascade), `title`, `template` slug (default `classic`), JSONB
  `content`, timestamps, `user` index; Django admin registration
- Nested `content` serializers (PersonalInfo / WorkExperience / Education / Project / ResumeContent) —
  validates the resume structure server-side and produces a rich generated TS type via Orval; includes
  `YYYY-MM` month validation for dates
- `ResumeViewSet` under `/api/resumes/`: user-scoped CRUD + `duplicate` action, with strict ownership
  isolation (another user's resume returns 404)
- Trimmed list serializer (`ResumeList`) for the dashboard — returns skills + metadata but omits the heavy
  `content` blob (full `content` only on retrieve/create/update)
- OpenAPI operationIds (`list_resumes`/`create_resume`/`get_resume`/`update_resume`/`patch_resume`/
  `delete_resume`/`duplicate_resume`)
- pytest resume suite (10 tests: CRUD, owner assignment, duplicate, ownership isolation, content
  validation, oversized-content rejection)

### Security
- Resume queries are strictly scoped to the authenticated user (IDOR-safe: others' resumes → 404); `user`
  is server-assigned, never client-settable; UUID primary keys are non-enumerable
- Caps on `content` list sections (workExperience ≤20, education ≤10, projects ≤20) to bound payload size

## [0.2.0] - 2026-06-11

Phase 2 — backend core (authentication).

### Added
- Custom `User` model: email-as-login, `name`, `is_admin` (app-level, unlimited AI),
  AI-usage counters (`ai_calls_today`/`ai_calls_this_month`/`last_ai_call_date`/`last_month_reset`),
  optional `google_id`, email-based manager; `AUTH_USER_MODEL = accounts.User`; Django admin registration
- JWT auth API under `/api/auth/`: `register` (creates user, returns user + access/refresh, applies
  `ADMIN_EMAILS` → `is_admin`), `login` (email/password, returns user + tokens, syncs admin flag),
  `refresh`, `me` (auth-required)
- DRF serializers with Django password validation + case-insensitive email-uniqueness
- OpenAPI schema at `/api/schema/` and Swagger UI at `/api/schema/swagger-ui/` (drf-spectacular) with
  clean operationIds (`register`/`login`/`get_me`/`refresh_token`) for Orval client generation
- pytest auth suite (8 tests)

### Changed
- WhiteNoise middleware is now production-only (dev uses Django's runserver for static)
- Lengthened the dev-fallback `SECRET_KEY` (clears the JWT HMAC key-length warning)

### Security
- `SECRET_KEY` is now required when `DEBUG=False` — fails loudly instead of silently falling back to a
  placeholder key in production (which would let anyone with repo access forge JWTs)

## [0.1.0] - 2026-06-11

Project planning and Phase 1 scaffold.

### Added
- Monorepo structure: `client/` + `server/` with root `package.json` orchestration
  (`npm run dev` runs both via concurrently; Vite proxies `/api` → Django)
- **Client:** Vite 8 + React 19 + TypeScript (strict), Tailwind 3 with the full Editorial Ink
  token set from `docs/DESIGN.md` (light + dark CSS variables, Fraunces/Inter app fonts,
  Georgia/Arial document fonts, bespoke shadows/radii/z-index), shadcn-ready setup
  (`components.json`, `cn()` util, `@/` alias), `prefers-reduced-motion` gate
- **Server:** Django 5.2 + DRF + SimpleJWT + drf-spectacular + django-cors-headers + WhiteNoise,
  env-driven `config/settings.py` (repo-root `.env`), `/health` endpoint, `apps/` package for
  future Django apps, pytest configuration
- **Infra:** `docker-compose.yml` (Postgres 15 with healthcheck), `.env.example`, `.gitignore`
- **Docs:** `README.md` (features, stack, quickstart), `CLAUDE.md` (operating manual), this changelog,
  `PLAN.md` (12-phase implementation plan), `docs/DESIGN.md` ("Editorial Ink" design system),
  `screens/1`–`screens/5` (high-fidelity mockup references with agreed source-of-truth hierarchy)
- Local toolchain: Python 3.12 (Homebrew) + `server/.venv`

### Removed
- Abandoned prior scaffold (pnpm workspaces, `packages/shared`, Prisma schema, implementation
  guide) — superseded by the fresh Django + React plan in `PLAN.md`

[Unreleased]: https://github.com/musicteachj/smart-resume-builder/compare/v1.2.0...HEAD
[1.2.0]: https://github.com/musicteachj/smart-resume-builder/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/musicteachj/smart-resume-builder/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.17.0...v1.0.0
[0.17.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.16.0...v0.17.0
[0.16.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/musicteachj/smart-resume-builder/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/musicteachj/smart-resume-builder/releases/tag/v0.1.0
