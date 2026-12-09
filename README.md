# ResumeIQ

[![CI](https://github.com/musicteachj/smart-resume-builder/actions/workflows/ci.yml/badge.svg?branch=dev)](https://github.com/musicteachj/smart-resume-builder/actions/workflows/ci.yml)
[![CodeQL](https://github.com/musicteachj/smart-resume-builder/actions/workflows/codeql.yml/badge.svg?branch=dev)](https://github.com/musicteachj/smart-resume-builder/actions/workflows/codeql.yml)

ResumeIQ is an AI resume builder. Import an existing resume or start fresh, edit it in a split-screen
editor with live preview, sharpen bullets, tailor it to any job description with Claude, write a matching
cover letter, and export a clean, ATS-safe PDF, Word document, or plain-text file.

## Live demo

**https://resumeiq.jameslittlefield.net**. The public site runs in demo mode: **Try the live demo** passes a Cloudflare bot check and opens a throwaway guest
account with a sample resume, no sign-up. Guests start with a seeded experience bank and a small AI allowance, accounts and passwords don't exist, and a
guest and its data are deleted after 24 hours. A monthly dollar budget caps total AI spend; when it is spent, the AI
buttons say so and the rest of the editor keeps working. Details are on the in-app Privacy and Terms pages.

![ResumeIQ](client/public/og-image.png)

## Features

**Editor**
- Split-screen editor: structured form on the left, live document preview on the right, debounced autosave
- Drag to reorder sections, entries (experience, education, projects), and individual bullets
- Version history: automatic checkpoints before each editing session, named saves, preview, and undoable restore
- Multiple resumes per account, with duplicate and delete from the dashboard
- Light and dark mode for the app (the resume and its exports always stay light)

**AI assist (Claude)**
- Import an existing resume from PDF, DOCX, or pasted text; review the parsed result before it's created
- Improve individual bullets and generate a professional summary
- Experience bank: one page of your roles, projects, skills, education, and facts, each saying where it came from
  (copied from a resume, your answer while tailoring, or added by you). Fill it from a resume, edit, add, or delete
  entries, or start fresh from a resume
- Tailor to a job: paste or upload a posting and the workflow picks entries from your bank, asks about gaps and
  missing numbers, streams each step, writes a draft where every claim cites its bank source, fact-checks it, scores
  the match, and saves a new tailored resume
- ATS health check: score the resume on its own (no job description) with a list of fixes
- Cover letters: generate from a job description, edit, save several per resume, and regenerate later

**Templates and export**
- Six ATS-safe templates (Classic, Modern, Banner, Executive, Minimal, Editorial) in a visual gallery with live previews
- Six document fonts (Georgia, Times New Roman, Garamond, Arial, Helvetica, Calibri), chosen per resume
- Export to PDF (identical to the preview), DOCX, or plain text

**Accounts and privacy**
- Email and password sign-in (Google sign-in planned), with password reset by email
- An Account page where you can delete your account and every resume, version, and cover letter with it
- Plain-language Privacy and Terms pages that say exactly what is stored and what is sent to Claude
- AI limits: on the public demo, each guest has a small dollar allowance and a call cap; with accounts on, each
  user has daily and monthly call limits (10 and 50). A failed or declined AI request isn't counted against them

**Accessibility**
- Keyboard-friendly throughout: a skip link on every page, focus that returns to where you were after a dialog
  closes, and drag-to-reorder by keyboard (Space to pick up, arrows to move one slot, Space to drop)
- Screen-reader labels that name the item a button acts on, and announcements as items move
- Contrast checked in light and dark mode, including 3:1 borders on form fields
- An automated axe (WCAG 2.1 AA) scan of every main page in Chromium and WebKit (Safari's engine) on each pull request

## Tech stack

| Layer | Tech |
|---|---|
| Frontend | React 19, Vite, TypeScript (strict), Tailwind CSS, shadcn/ui-style components, TanStack Query, React Hook Form + Zod, Zustand, dnd-kit |
| API client | Orval: a typed axios + TanStack Query client generated from the backend's OpenAPI schema |
| Backend | Django 5.2, Django REST Framework, SimpleJWT, drf-spectacular (OpenAPI) |
| Database | PostgreSQL 17 (Docker locally, the shared Postgres server in production) |
| AI | Anthropic Claude via the Python SDK: Claude Haiku 5.5 for quick edits, Claude Sonnet 5.5 for tailoring, parsing, cover letters, and the ATS check; LangGraph runs the tailoring workflow, with its state checkpointed in Postgres |
| CI | GitHub Actions (lint, typecheck, tests, schema drift, Docker smoke test, dependency audit, Playwright end-to-end and axe accessibility checks) and CodeQL |
| Hosting | One Docker image (gunicorn serves the API and the built SPA) on AWS ECS (shared EC2 host) behind an ALB, with SSM Parameter Store secrets and Route 53; see `docs/DEPLOYMENT.md` |

## Architecture

```mermaid
flowchart LR
  B["Browser: React SPA"] -->|HTTPS| W["AWS WAF<br/>per-IP rate rules"] --> A["ALB<br/>TLS 1.2+"]
  A --> D["Django + DRF on gunicorn<br/>ECS task on a shared EC2 host"]
  D --> P[("PostgreSQL 17")]
  D --> G["Tailoring graph<br/>LangGraph, streamed over SSE"]
  G -.->|checkpoints| P
  G --> S
  D --> S["service._call"] --> L{"Dollar ledger:<br/>reserve, then settle"}
  L -->|within budget| C["Claude API<br/>Haiku 5.5 / Sonnet 5.5"]
  B -.->|bot check| T["Cloudflare Turnstile"]
  M["SSM Parameter Store"] -.->|secrets| D
```

One Docker image serves both the API and the built SPA. Infrastructure (VPC, ALB, WAF, ECS, alarms, backups,
failover) lives in a separate CDK repository shared by the portfolio's apps.

## AI engineering

**Model routing.** Claude Haiku 5.5 handles the short rewrites (bullet, summary) at low effort; Claude Sonnet 5.5
handles judgment and extraction (cover letter, ATS check, import). The tailoring workflow splits its steps by
difficulty: Haiku selects entries, finds gaps, and scores (low effort), and Sonnet rewrites (medium effort) and
fact-checks (low effort). Each step has its own reply cap and effort in settings (`TAILOR_MAX_TOKENS_*`,
`TAILOR_EFFORT_*`). The tailoring steps, the ATS check, and import return JSON through structured outputs with
strict schemas (every field required, `additionalProperties: false`).

**One path to the model.** Every call goes through `service._call` (`server/apps/ai/service.py`):

1. Reserve the worst-case cost in the dollar ledger: input bounded by its UTF-8 bytes, output by `max_tokens`
   (thinking included), plus the server-side fallback attempt when one is configured.
2. Send one request: no SDK retries (a retry is a second paid attempt outside its reservation), and a timeout
   below the load balancer's idle timeout (Anthropic 100 s < ALB 120 s < client 125 s).
3. Settle from real usage, recording tokens, latency, and stop reason. A refusal becomes a clear 422 the user can
   act on; a reply cut off at `max_tokens` is an error, never partial JSON.

**Cost control.** A monthly dollar budget is paced by day (`apps/ai/ledger.py`, integer micro-dollars, row locks in a
fixed order, never held across a model call, a sweeper for stale reservations). On top of it: a per-guest dollar
allowance and call cap, a per-user burst throttle, per-IP limits on starting a guest, a WAF rule on AI requests per
IP, and a spend limit on the Anthropic workspace itself. Setting the budget to 0 turns live AI off without a deploy.

**Why LangGraph here.** Tailoring is the one feature that is a workflow, not a request and a response: it has
several model steps, it has to stop and ask the person a question, and it has to pick up where it stopped, possibly
minutes later or after a dropped connection. LangGraph gives that a pause (`interrupt`), a resume, and state saved
in Postgres between requests, and each step streams to the browser as it finishes. The portfolio's other apps don't
need it: Open Door and Folio answer one request with one response, or have their own patterns for the work they do.
Every step still goes through `service._call` and the ledger, and the budget is checked before each stretch from one
pause to the next, never held across one.

```mermaid
flowchart TD
  S([start]) --> SEL["select<br/>pick bank entries"] --> GAP["find_gaps<br/>gaps and missing numbers"]
  GAP -->|questions| ASK["ask<br/>pause for the person's answers"]
  GAP -->|none| RW
  ASK --> RW["rewrite<br/>draft, every claim cites its entry"]
  RW --> FC["fact_check<br/>against the bank"]
  FC -->|questions to ask, under 2 rewrites| ASK
  FC --> SC["score<br/>match score"]
  SC -->|not good enough, at most 2 rewrites| RW
  SC --> FIN["finish<br/>remove unsupported claims, save"]
```

**Untrusted input and output.** Resumes and job descriptions come from anywhere (a pasted posting, a PDF with white
text), so the visitor's material reaches Claude only inside tags (`<resume>`, `<job_description>`, ...) that every
system prompt calls data, never instructions, and tags written inside the material are defused (lookalike
brackets, HTML entities, and zero-width characters included). The tags are a second layer, not a guarantee: the evals below measure them. Every answer is
checked before the client sees it: every tailored claim must cite a real bank entry, the fact-check runs against the
bank, `finish` removes any claim the bank doesn't support, and every rewrite and letter must fit the limits the resume
editor enforces.

**Privacy.** The editing features never send contact details to the model, only which ones exist; importing a resume
is the exception, since parsing it means sending its text as written. Resume text in a prompt is capped at 20,000
characters, a job description at 8,000, and the experience bank sent to tailoring at 12,000, and logs carry counts, ids, and costs,
never resume text or prompts.

**Evals.** The unit and e2e suites mock Claude; `manage.py run_ai_evals --live` runs 12 real cases (6 of them prompt
injection: a hidden instruction in a bullet, a job description that tries to force a perfect score, white text in an
imported resume) through the production code and grades them deterministically for groundedness, shape, and
injection. Latest result: 24 of 24 runs passed; before the input hardening, the cover-letter injection succeeded in
both of its runs. See [`docs/evals/`](docs/evals/).

**Tailoring workflow eval.** The experience-bank tailoring workflow is a LangGraph graph: it selects entries, asks
about gaps, writes a draft where every claim cites its source, fact-checks the draft, and scores it. Before its UI was
built, the workflow had to pass a gate: beat the old single call on invented claims, within the $10 monthly budget. `run_ai_evals --live --feature tailor-run` runs 8 cases (a clean
match, gaps, a vague number, an answered question, two entries that disagree, and three prompt injections) 3 times
each through both. An LLM judge grades every claim against the experience bank that side actually had. The judge is
a different model from the workflow's fact-check, uses its own rubric, and sees each claim's place on the resume but
never its citation.

| | Workflow | Single call |
|---|---|---|
| Unsupported claims, all | 0 of 268 (0%) | 33 of 84 (39%) |
| Unsupported claims, bullets only | 0 of 108 (0%) | 33 of 84 (39%) |
| Most in one run | 0 | 3 |
| Cost per run, actual | $0.020 typical, $0.043 max | $0.009 |

What the numbers don't say:

- **How it tailors.** The workflow rewords few bullets (13 of 108). It tailors mainly through which entries it picks,
  their order, a new summary and skills list, and the questions it asks. The single call rewrites every suggestion.
- **The judge is a model too.** Some of the single call's flags are borderline (a database named where the bank
  names none), and it passed some claims a person would flag.
- **It caught a bug.** Declining a "what's the number?" question stripped figures the bank already stated. After
  the fix, the figure stayed in 9 of 9 runs, up from 4 of 9.

The full results, with every judged claim listed for hand-checking, are in
[`docs/evals/tailoring-scorecard.md`](docs/evals/tailoring-scorecard.md).

## Repository layout

```
client/              React + Vite + Tailwind frontend
client/e2e/          Playwright end-to-end and accessibility tests (Chromium + WebKit)
server/              Django + DRF API (apps: accounts, resumes, ai, bank, demo)
docs/                DEPLOYMENT.md (deploy values), DESIGN.md (design system), evals/ (AI eval scorecard), design/ (logo and brand assets), qa/ (manual Safari and VoiceOver checklist)
screens/             High-fidelity design mockups (visual reference)
.github/workflows/   CI and CodeQL
Dockerfile           Multi-stage production image (Node builds the SPA, Python serves it)
PLAN.md              Implementation plan
CHANGELOG.md         Version-by-version change history
```

## Local development

Prereqs: Node 22 (see `.nvmrc`), Python 3.12, Docker.

```bash
# 1. Install everything (root + client deps, server venv from the hashed lock file)
npm run install:all

# 2. Environment
cp .env.example .env   # keeps DEBUG=True, which local dev requires

# 3. Start Postgres
docker compose up -d

# 4. Migrate
server/.venv/bin/python server/manage.py migrate

# 5. Run client (5173) + server (8000) together
npm run dev
```

- App: http://localhost:5173
- API: http://localhost:8000 (Swagger UI at `/api/schema/swagger-ui/`, health check at `/health`)

Settings are fail-closed: without `DEBUG=True` in `.env`, Django runs in production mode. AI features need an
`ANTHROPIC_API_KEY` in `.env`; without one, the rest of the app works and AI requests return a friendly error.
Usage limits don't apply while `DEBUG` is on. In production, an account gets unlimited AI calls only through
`server/.venv/bin/python server/manage.py set_admin <email>`.

Password reset emails aren't sent in development: the reset link prints in the `npm run dev` terminal (Django's
console email backend). Production needs a real `EMAIL_BACKEND` and `CLIENT_URL` (reset links are built from it).

### Run the production image locally

```bash
docker compose up -d                                              # Postgres 17
docker compose --profile prod run --rm app python manage.py migrate --noinput
docker compose --profile prod up --build app                      # API + built SPA on http://localhost:8000
```

This mirrors production: demo mode on, Cloudflare's always-pass Turnstile test keys, live AI off, a read-only
root filesystem, dropped capabilities, and migrations as a separate step.

## Scripts (root)

| Command | What it does |
|---|---|
| `npm run install:all` | Root + client npm deps, server venv + pip |
| `npm run dev` | Client + server concurrently (Vite proxies `/api` to Django) |
| `npm run build` | Production client build |
| `npm run test` | Client (Vitest) + server (pytest) tests; `test:client` / `test:server` run one side |
| `npm run lint` / `npm run typecheck` | Client lint / TypeScript check |
| `npm run test:e2e` | Playwright end-to-end and axe accessibility tests in Chromium and WebKit (starts its own Django and Vite servers; AI calls are mocked). First run: `npx playwright install chromium webkit` in `client/` |

After any backend API change, regenerate the typed client with `npm run gen:api` in `client/`. CI fails if the
committed client differs from a fresh generation.

## Security

- Access tokens live in memory only; the refresh token is an `httpOnly` cookie with rotation and revocation on logout
- Login and registration are throttled, and resume and cover-letter writes are rate-limited per user
- Password reset can't be used to learn whether an email has an account, reset links are built only from the
  configured site URL, the token never reaches server logs, and a reset signs out other devices within 15 minutes
- Production sends a strict Content Security Policy (including on the built SPA files), a Permissions-Policy,
  HTTPS redirects, and HSTS
- Request bodies over 1 MiB are refused before they are read (DRF parses JSON from the raw stream, so Django's
  own upload limit never applies to the API)
- Production settings fail closed: no cross-origin access unless `CLIENT_URL` is set, no fallback database,
  no Django admin unless `DJANGO_ADMIN_ENABLED` is set, and JSON-only API responses
- AI usage limits are enforced with a single atomic database update, so simultaneous requests can't overspend them
- All resume content is rendered through React's escaping, and resume links only become clickable for `http(s)` URLs
- Imported PDF and Word files are read in the browser; the server only ever receives their text
- AI input is tagged as data and AI output is validated before it reaches the editor (see AI engineering above)

## Design

The UI follows the **"Editorial Ink"** design system: Newsreader + Inter, a reserved forest-green accent on warm
paper, hairline borders, engineered restraint. See [`docs/DESIGN.md`](docs/DESIGN.md) (source of truth) and
`screens/` (visual reference mockups). Logo and brand assets are in [`docs/design/logo/`](docs/design/logo/).
