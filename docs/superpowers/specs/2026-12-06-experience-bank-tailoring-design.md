# ResumeIQ: experience bank, gap questions, and a LangGraph tailoring workflow (design)

Status: **approved by James, 2026-12-06.** Brainstormed the same day. Next step: an implementation plan
(superpowers:writing-plans). Supersedes the "ideas only" note
`docs/ideas/2026-11-15-experience-bank-and-gap-questions.md` wherever they differ.

## Context and intent

ResumeIQ is one of four live portfolio apps (resumeiq.jameslittlefield.net). It is the thinnest AI project of the
four: six independent single calls to Claude. James wants a portfolio piece that uses LangGraph where it genuinely
belongs, so a hiring manager sees judgment, not tool collecting. His other apps document why they *don't* use a
framework (Open Door ADR 0002, Folio DECISIONS #8); this feature is the counterpart: a workflow whose shape needs one.

The test from the idea note still holds: a real job seeker needs it, and a single model call can't do it well.

## Goals

1. **Experience bank:** one per user, a fuller record of roles, projects, skills, and numbers than fits on a page.
2. **Bank-based tailoring** that builds a new tailored resume from the bank for a pasted job posting, where every
   claim links to the bank entry it came from.
3. **Ask, never invent.** The workflow pauses to ask the person about:
   - gaps: requirements the bank doesn't cover ("This role wants Terraform. Have you used it? Where?")
   - missing numbers: claims that would need a figure the bank lacks ("Improved load times by how much?")
   - fact-check conflicts: a draft claim that disagrees with the bank ("Bullet says 8 people, bank says 5.")
   Answers are saved into the bank for next time.
4. **An independent fact-checker** that sees only the bank and the draft (not the writer's reasoning) and flags any
   claim that can't be traced to an entry.
5. **Visible steps:** the visitor watches each step finish, live.
6. **Proof it's better:** an eval comparison of today's single tailor call against the workflow, on invented claims
   and match quality, shown in the README/docs.

## Non-goals

- Tailoring the cover letter in the same run (later candidate).
- Changing improve-bullet, summary, ATS check, cover letter, or import (they stay single calls).
- Vector search over the bank (a bank is a few dozen entries; it fits in the prompt).
- Amazon Bedrock or AgentCore; LangChain's model classes; LangSmith or any paid LangChain product.
- Async Django / ASGI.
- Any change to Open Door, Packwright, Folio, or `portfolio-infra`.

## Anti-goals (failure even if it technically works)

- **It looks like LangGraph was bolted on:** the demo run goes straight through with no pause or loop, or the
  steps are hidden behind a spinner.
- **It invents experience,** including invented numbers.
- **It breaks the budget promise:** the $10/month ResumeIQ budget or the $50 ceiling is exceeded, or a visitor is
  stranded mid-run by a budget refusal after already answering questions.
- **It weakens a security invariant** in `CLAUDE.md` (untrusted input tagging, output checks, ledger on every call).

## Constraints

- Every model call goes through `service._call` and the ledger (`apps/ai/ledger.py`). Visitor text (including gap
  answers and bank entries) reaches Claude only through `service._tagged`; every system prompt ends with
  `prompts.UNTRUSTED_INPUT`; every AI answer passes server-side output checks before use. New AI steps get eval cases.
- Model calls use the Anthropic SDK inside graph steps (structured outputs via `output_config.format`, as today).
- Production: ECS on the shared t3a.medium, gunicorn gthread 2 workers x 8 threads, ALB idle timeout 120 s,
  deregistration 120 s, gunicorn graceful timeout 110 s, memory 320/640 MiB (120 MiB used on 2026-11-28).
- Shared PostgreSQL 17; ResumeIQ's own `resumeiq` database; connection budget today 16 per task.
- Demo guests are temporary (`DEMO_GUEST_TTL_HOURS`, hourly `cleanup_demo`); their data must be deleted with them.
- Python deps go through `server/requirements.in` and the hashed lock; `pip-audit` runs in CI.
- No paid API runs without James's OK for that run. Tests and CI use a fake model.
- American English, no em dashes, in code, copy, and docs.

## Decisions (made with James, 2026-12-06)

| Topic | Decision |
|---|---|
| Framework | Official open-source **LangGraph** (`langgraph`, `langgraph-checkpoint-postgres`). LangChain's model classes not used. |
| Where it runs | **Inside the existing Django app** (option 1 of the idea note). No new service. |
| AI provider | **Claude API** as today (not Bedrock). |
| Scope | Core (bank, gap questions, rewrite/fact-check/score loop) **plus number questions**. |
| Bank home | **Its own page, one bank per user.** |
| Old tailor modal | **Replaced.** The editor's Tailor button opens the bank workflow. `tailor_to_jd` stays in code only as the eval baseline. |
| Demo | **Guided first, own data optional.** |
| Cost | **Fit in $10/month by design;** measure with one approved eval run before launch. |
| Streaming | **Server-Sent Events from Django** (approach A), heartbeats about every 10 s. |

## Approaches considered (streaming the visible steps)

- **A. SSE from Django (chosen).** One response streams an event per finished step until the run ends or pauses.
  Holds one of 16 threads only while steps run; pausing ends the request. Same pattern Folio uses in production. No
  infra change.
- **B. Run, then poll.** Simpler plumbing, jumpier UI, extra requests, still holds a thread; moving runs to a
  background thread would orphan them on deploys without a task queue.
- **C. Async Django (ASGI).** Scales far better but changes the whole server stack and needs every feature
  retested. Overkill for demo traffic; kept as the upgrade path.

Where the graph runs was also weighed: a separate FastAPI agent service (second container, a new `portfolio-infra`
slot, service-to-service auth) and Bedrock AgentCore (ties dev and CI to AWS, loses Anthropic's hard workspace spend
cap as the budget backstop). Both rejected for this version.

## The design

### Experience bank

- One bank per user; entries of a few kinds (role with its bullets, project, skill, education/certification, and
  standalone facts such as a number attached to an entry). Exact schema is the builder's call, but each entry has:
  a stable id (for citations), its text/fields, and a **provenance** note (copied from resume X, imported, answered
  on date D for job posting P, edited).
- A new **Experience bank** page: list, view, edit, delete entries; shows provenance.
- Filling the bank:
  1. **From a resume:** a plain copy of the structured resume JSON. No AI call. Happens automatically the first time
     a user tailors with an empty bank.
  2. **From import:** the existing `parse-resume` feature ("try with your own resume").
  3. **From answers** to gap, number, and conflict questions during a run.
- Bank entries and answers are visitor text: tagged on the way to Claude, length-limited, and validated like resume
  content. Bank CRUD gets the existing per-user `writes` throttle. Deleted with the user (guest cleanup included).

### The tailoring workflow (LangGraph)

```
 job posting + bank
        |
    [select]        Haiku: pick entries that fit the job
        |
    [find gaps]     Haiku: uncovered requirements + claims needing a number
        |
   questions? --yes--> [ask] interrupt(): run pauses, visitor answers
        |                    answers saved to bank, run resumes
        v  <-----------------+
    [rewrite]       Sonnet: tailored resume, each claim cites a bank entry id
        |
    [fact-check]    Sonnet: sees only bank + draft; flags untraceable or conflicting claims
        |
   conflict needing the person? --yes--> [ask] (same pause mechanism)
        |
    [score]         Haiku: match score against the posting
        |
   good enough, or 2 rewrites used? --no--> back to [rewrite] with fact-check notes
        | yes
        v
   tailored resume saved as a new resume ("tailored copy"), claims linked to entries
```

- State is checkpointed in ResumeIQ's Postgres via LangGraph's Postgres checkpointer, keyed by a run (thread) id
  owned by the user. A run can only be read or resumed by its owner.
- **Loop limit:** at most 2 rewrites per run. Questions are batched: one pause asks everything found at that point.
- **After the last rewrite (my call):** a fact-check problem never triggers a third rewrite. The claim is left out of
  the saved resume and listed to the visitor as "removed: couldn't verify"; any answer the visitor gives is still saved
  to the bank. The no-invented-claims guarantee holds at the end of every run, and the eval grades the saved resume.
- Output checks: every step's JSON is normalized server-side (like `_normalize_tailor`); citations must reference
  real entry ids in this user's bank, or the claim is dropped/flagged. The final resume validates against the
  existing resume content serializer.
- The result is saved like today's "tailored copy" (a new `Resume`), with the claim-to-entry links stored so the UI
  can show them. Applying in place is not offered (my call: a bank-built resume can differ structurally from the
  source resume).

### Streaming and the UI

- Starting or resuming a run is one request whose response is an SSE stream of step events (step started/finished,
  short human summary, questions when pausing, the result when done, errors), with a heartbeat about every 10 s.
- The client reads the stream with `fetch` and the existing JWT handling (Orval does not generate SSE; this one
  client is hand-written). The rest of the API (bank CRUD, run status) stays in the OpenAPI schema and Orval.
- The tailoring screen (replacing `TailorModal`): paste posting, watch steps, answer questions inline (in the guided
  demo, a suggested answer is prefilled and editable), see fact-check findings, open the result. Each claim in the
  result shows its source entry on hover/focus (keyboard accessible).
- If a stream drops (deploy, network), the client can resume from the last checkpoint.
- UI follows `docs/DESIGN.md`; mockups for the bank page and the tailoring screen are made before building
  (visual companion), and the builder must not copy mockup code.

### Demo

- Guests start with a **seeded bank** richer than the sample resume (extra projects and facts) and a **sample job
  posting** chosen so the run reliably produces at least one gap question, one number question, and one fact-check
  finding with real AI output.
- **Prefilled answers are hand-written, never model-generated (my call).** The seed holds a few true-for-Riley facts
  deliberately left out of the bank (for example, where Riley used Terraform, and the number behind a vague claim).
  When a question matches one (deterministic match on the requirement or entry it is about), its answer is prefilled
  and labeled as a sample answer; otherwise the visitor types. A model-written prefill would save invented experience
  when a visitor just clicks submit.
- Guided path is the default; "try with your own resume" goes through import and is secondary.
- **Importing your own resume starts a fresh bank (my call),** after a confirmation, replacing the seeded bank. Merging
  would let the rewrite cite Riley's experience on the visitor's resume.
- Bank, runs, and checkpoints are deleted when the guest expires.

### Cost

Why this section is strict: today every call reserves its worst case (`pricing.reservation_micros`: input bound plus
full `max_tokens`, and Sonnet 5.5 also reserves its server-side fallback attempt). At today's tailor size one Sonnet
step reserves about $0.26, a whole run about $1, against a $0.15 visitor cap and about $1/day of allowance at $10/month.

- **ResumeIQ stays at $10/month (James, 2026-12-06).** No change to the $50 ceiling or the other apps' shares.
- Haiku for select, find gaps, and score; Sonnet for rewrite and fact-check; prompt caching on the bank block; at most
  2 rewrites.
- **Server-side fallback off for the workflow's steps** (as Folio does), so a Sonnet step reserves one attempt, not two.
- **Tight `max_tokens` per step** and a cap on bank size sent per call (values set by the builder, then confirmed by
  the measured run).
- **Budget is confirmed per stretch, not per run:** before each stretch (start to the next pause, or resume to the next
  pause or the end) the app checks the stretch fits and refuses up front with the normal friendly 429 if not.
  Reservations are never held across a pause (the sweeper would charge them in full after
  `AI_STALE_RESERVATION_MINUTES`). Exact mechanism is the builder's call.
- **Raise `AI_VISITOR_BUDGET_USD` to fit one full guided run (James, 2026-12-06),** value set from the measured eval
  run (expected around $0.40 to $0.60). **Lower `DEMO_STARTS_PER_DAY`** (today 10 per IP) so per-IP spend
  (starts x cap) stays near today's ~$1.50. Accept a handful of full runs a day.
- If the day's room runs out at a pause, the visitor sees a friendly message: today's demo budget is used up, and
  their answers are already saved in the bank.
- **Count limits (my call):** a run counts as **one** AI use against `AI_GUEST_CALL_LIMIT` / `AI_DAILY_LIMIT`;
  resuming or reconnecting a run does not count again and must not trip the `ai-burst` throttle (scope run resumes
  separately). The dollar ledger remains the real limit.
- "Bring your own" (import + run) costs more; whether it needs its own allowance or a daily cap is decided from the
  measured numbers.

### Evals

- Extend `apps/ai/evals` (`cases.py`, `graders.py`, `runner.py`, `run_ai_evals`):
  - **No invented claims:** every claim in the output traces to a bank entry (graded deterministically where
    possible via citations, plus a judge for paraphrase).
  - **Gap detection:** known gaps in a case's bank/posting are asked about.
  - **Number questions:** vague claims trigger a question rather than an invented figure.
  - **Prompt injection** cases in bank entries, answers, and postings.
  - **Baseline comparison:** today's `tailor_to_jd` vs the workflow on the same cases.
- A **fake model** drives all tests and CI (no AWS, no Anthropic key).
- One live eval run (paid) only with James's OK; it also produces the real cost per run.

### Deployment

- Same image, pipeline, task definitions, and `deploy.sh`. New Django migrations (bank, runs, claim links).
  The checkpointer's tables are created by the existing `resumeiq-setup` task, not at app start.
- New endpoints live under `/api/ai/` (or another prefix covered by the WAF `expensivePaths` rule for the run
  endpoints); bank CRUD can live under `/api/`.
- Check total Postgres connections if the checkpointer uses its own pool alongside Django's 16 per task.
- Measure memory after the first release; adjust ResumeIQ's reservation only if needed.
- **No changes to `portfolio-infra` or the other three apps.**

## Left to the builder

- The bank's exact schema and models; the state shape of the graph; step boundaries beyond the diagram.
- Prompt wording, effort levels, `max_tokens` per step (within the cost plan).
- The SSE event format and the reconnect protocol.
- How claim-to-entry links are stored.
- The budget mechanism for "no mid-run strand" (within the rule above).
- How cleanup deletes checkpoint rows (Django models vs LangGraph's tables).

## Verification (for the eventual implementation)

- `npm run test`, `npm run lint`, `npm run typecheck`, `npm run build`, `npm run test:e2e` (AI mocked), CI green.
- `run_ai_evals` (fake model) covers every new step; one approved live run records the scorecard and cost per run.
- Production-like local run (`docker compose --profile prod`) with the guided demo: the run pauses, resumes,
  fact-check finding appears, result saves, guest cleanup removes bank, runs, and checkpoints.
- After deploy: smoke test, `docker stats` memory, ledger shows run costs within the visitor allowance.
