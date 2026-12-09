# Deployment

Runbook values for deploying Resume IQ as the public demo. Source of truth for the infrastructure is the
portfolio-infra design (`portfolio-infra/docs/design/2026-11-18-portfolio-apps-aws-deployment-design.md`, sections
5.4, 5.5, 5.10); this file holds the values the deploy copies.

## Where it runs

ECS on the shared EC2 server behind the shared ALB, per the portfolio-infra design. Host:
`resumeiq.jameslittlefield.net`. The image is built for `linux/amd64`.

The deploy files live in `deploy/`: `ecs/web.json`, `ecs/setup.json`, `ecs/cleanup.json` and `ecs/service.json` hold
the values below, `deploy.sh` registers them, runs the setup task, and creates or updates the service, `smoke.sh` runs
the smoke test, and `head-of-main.sh` refuses a run that is not for the head of `main`. The `deploy` job in
`.github/workflows/ci.yml` runs it all on `main`, after every other job passes and James approves the `production`
environment. `server/tests/test_deploy.py` tests the files and the scripts.

## Environment

The service, the setup (migrate) task, and the cleanup task share one environment and one list of secrets: the
settings refuse to start in demo mode in production without the secret key, the database URL and both Turnstile keys,
and `manage.py` loads them for every task.

SSM parameters under `/portfolio/resumeiq/`, injected through each container's `secrets`:

| Name | Value |
|---|---|
| `SECRET_KEY` | generated |
| `DATABASE_URL` | `postgres://resumeiq:<password>@172.17.0.1:5432/resumeiq` |
| `ANTHROPIC_API_KEY` | the Resume IQ workspace key (workspace monthly limit $12, alerts at $5 and $9) |
| `TURNSTILE_SITE_KEY` | the Turnstile site key (public, but kept here so one list serves all three tasks) |
| `TURNSTILE_SECRET_KEY` | the Turnstile site's secret |
| `AI_MONTHLY_BUDGET_USD` | a String parameter holding the monthly dollar budget; starts at `0` (live AI off); raised to `10` at go-live by James |

Plain environment variables:

| Name | Value |
|---|---|
| `ALLOWED_HOSTS` | `resumeiq.jameslittlefield.net` |
| `CLIENT_URL` | `https://resumeiq.jameslittlefield.net` |
| `DEMO_MODE` | `true` |
| `RUN_MIGRATIONS` | `0` |
| `AI_PACING_MULTIPLIER` | `3` |
| `AI_DAILY_FLOOR_USD` | `0.50` |
| `AI_VISITOR_BUDGET_USD` | `0.60` |
| `DEMO_STARTS_PER_HOUR` | `5` |
| `DEMO_STARTS_PER_DAY` | `3` |

Demo starts are counted per IP (IPv4 per address, IPv6 per /64). `DEMO_STARTS_PER_DAY` (3) counts successful starts
only: a failed bot check, a full demo, or a bad request does not use one up, and a network already at 3 is refused
before the bot check is called. `DEMO_STARTS_PER_HOUR` (5) counts every attempt, refused or not, as the burst guard.
That early check is a cheap pre-filter. The binding check runs again inside the transaction that creates the guest,
under a per-network lock, and records the start in that same transaction: concurrent starts from one network cannot
pass 3 (a raced loser is refused with the same "too many demos" answer after its bot check), and a start that fails
after that point records nothing.

Each guest can spend up to `AI_VISITOR_BUDGET_USD` ($0.60). A tailoring run is preflighted, not reserved: before a
stretch starts (the start, the answers, a continue), the guest's spend plus the stretch's worst case must fit under
the cap. That worst case is about $0.38 to $0.44 with the seeded bank (2,000- to 8,000-character posting), $0.46 to
$0.52 with a bank at the 12,000-character cap, and up to $0.55 for a bank well past it (`server/apps/ai/tailor/runs.py`).
Nothing is held across the run: each step reserves only its own call in `service._call` and settles it before the
next, so there are no standing per-run holds. A run settles to its real cost (about $0.02 to $0.05), so a guest on
the seeded bank has room for several runs; with a bank at or past the cap and a long posting, about one or two.

Input is priced by UTF-8 bytes, so a bank or posting in a non-Latin script costs more than the same length in English:
twice as much for 2-byte scripts (Cyrillic, Greek), three times for 3-byte ones (most CJK), and four times for 4-byte
characters (emoji, rarer CJK). Such a run's worst case can pass $0.60, from about $0.68 to $1.41 for 2- and 3-byte
text and about $1.81 when the bank and posting are all 4-byte characters, so it may be refused before it starts, even
for a fresh guest. That refusal is `ai_run_too_large` ("This run is larger than
what's left of your demo's live AI allowance. A shorter job posting or a smaller experience bank may fit."), the same
answer a large English run gets after a guest has spent some of the allowance on other features. "You've used this
demo's live AI allowance" (`ai_visitor_used`) is reserved for a guest who could not fit even a run with an empty bank
and posting. Both are judged on the guest's spend without their own AI calls still in flight: a run that would fit
once such a call settles is told to wait (`ai_busy`).

Accepted risk (James's decision, 2026-12-08): the $0.60 is real money, not only a ceiling on holds. One guest can
spend all of it on imports, cover letters, and ATS checks, so two guests from one network can use up a day's paced
allowance (about $1 early in a $10 month) for everyone. Turnstile, 3 successful starts per network a day, and the
monthly budget bound it; a per-IP dollar cap in the ledger stays on the open list (CLAUDE.md, "Future hardening").
The day's room is a second limit: late in a month the day's allowance can fall to `AI_DAILY_FLOOR_USD` ($0.50), and
then a run whose worst case is more than that (a large bank with a long posting) is refused as "today's budget is
used up" even for a fresh guest. Lower the starts if one network keeps using up the day; raise them if a shared
office network runs out.

Leave `DEBUG`, `DJANGO_ADMIN_ENABLED`, and `SECURE_SSL_REDIRECT` unset. Proxy trust is `NUM_PROXIES = 1` in
`settings.py`, with no environment variable.

The budget lives in SSM, not in the task definition, and starts at `0`, so live AI stays off until James raises it (raised to `10` at go-live by James).
Off switch for live AI: set the `AI_MONTHLY_BUDGET_USD` parameter to `0` and force a new deployment of the service
(no commit needed).

## One-off migrate task

The task definition family `resumeiq-setup` (container `resumeiq-setup`). It runs before every service update; the
deploy waits for it and stops before the service if it does not exit 0.

- Command: `["python", "manage.py", "migrate", "--noinput"]` (the entrypoint `exec`s the command).
- The shared environment, which already has `RUN_MIGRATIONS=0`.
- Memory: 256 MiB hard limit.
- Migrations are readable by the previous image during the two-copy overlap (new columns use `db_default`). The
  previous image cannot delete users or resumes that own bank or run rows (see the 1.2.0 note under "Deploy job").
- This task also creates LangGraph's checkpoint tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`,
  `checkpoint_migrations`), through migration `server/apps/ai/migrations/0006_tailor_checkpoints.py`. The app never
  creates them at start, so the web task's database role needs no more than it has today. After every `migrate`,
  `apps/ai/apps.py` also re-runs LangGraph's idempotent `PostgresSaver.setup()`, which is how a LangGraph upgrade
  reaches production.

## Hourly cleanup task

Scheduled by EventBridge Scheduler. The task definition family is `resumeiq-cleanup` (container `resumeiq-cleanup`).

- Command: `["python", "manage.py", "cleanup_demo"]`.
- The shared environment, which already has `RUN_MIGRATIONS=0`.
- Memory: 256 MiB hard limit until it is measured under load (Django plus the cleanup queries; lower it only after a measured run).
- A non-zero exit raises the failed-task alarm.

## Service

- Container port 8000.
- Target group health check: `/health` (interval 15 s, timeout 5 s, healthy 2, unhealthy 3). The container has its own
  health check on `http://127.0.0.1:8000/health` (interval 15 s, timeout 5 s, 3 retries, start period 30 s).
- Readiness `/health/ready` is for the deploy smoke test.
- Health-check grace 60 s; `stopTimeout` 120; deregistration delay 120 s (AI calls run up to 100 s; gunicorn's
  graceful timeout is 110 s).
- Memory reservation 320 MiB, hard limit 640 MiB.
- Tailoring streams (Server-Sent Events) send a heartbeat comment every 10 s, well inside the ALB's 120 s idle
  timeout. Each process holds at most `TAILOR_STREAMS_PER_PROCESS` (4) streams, so a task serves at most 8 and
  streams can never take every thread (ordinary AI calls can hold the rest for up to 100 s). A deploy drops the streams
  open on the old task, and so does gunicorn's `--max-requests` worker recycling (graceful timeout 110 s); the tailoring page offers to
  Continue, and the run resumes from its last checkpoint at no extra credit.
- `LANGSMITH_*` and `LANGCHAIN_TRACING*` must stay unset. LangGraph's tracing would send resume text to a third
  party, so `settings.py` forces the tracing switches to `false`; do not add a tracing key or project to the SSM
  parameters or the task definitions.
- The tailoring routes live under `/api/ai/`: `POST /api/ai/tailor-runs` (start), `GET /api/ai/tailor-runs/<id>`
  (status), `POST .../<id>/answers`, `POST .../<id>/continue`, and `DELETE /api/ai/tailor-runs/<id>`. The WAF
  expensive-paths rule (POST only, `^/api/ai/`) already covers the POSTs, so it needs no change. Answers and continues
  have their own per-user throttle, `tailor-continue` (60 an hour), apart from `ai-burst`.
- User 1000; `readonlyRootFilesystem: true` with a tmpfs at `/tmp`; drop all capabilities; `no-new-privileges`;
  not privileged.

## Smoke test after deploy

- `GET /` returns 200 with `id="root"`.
- `GET /health/ready` returns 200.
- `POST /api/auth/login` returns 404 (account routes are closed in demo mode).
- `GET /api/demo/status` returns 200 with `"demo_mode":true`.
- `GET /api/ai/tailor-runs/00000000-0000-0000-0000-000000000000` with no sign-in returns 401. That proves the
  tailoring routes are mounted without a POST (the WAF counts POSTs) and without spending anything.

If a smoke check fails, the new release keeps serving (the load balancer and the container check only `/health`),
the deploy exits 1, and no cleanup revision is written. Follow portfolio-infra's `docs/runbooks/incident.md`, "A
deploy's smoke test failed", which rolls back by hand.

## Deploy job

- **Build and push time:** not yet measured for this repo. The deploy builds with no layer cache; the CI docker job's
  partly cached build took 49 seconds. Record the first release's figure here and in the build step's comment in
  `ci.yml` (the step's limit is 8 minutes).
- **After each release:** `deploy.sh` only writes `/portfolio/resumeiq/cleanup-revision`. The hourly cleanup keeps
  running the old revision until the next `PortfolioApps` deploy in portfolio-infra. So after each release, run
  portfolio-infra's revision check (its Phase 3 plan, Task 1, Interfaces) and then a `PortfolioApps` deploy. That
  way the schedule never trails a migration or points at an image that has aged out of ECR (each repository keeps 5).
  **For 1.2.0 this is an immediate release step**: the revision check and the `PortfolioApps` deploy follow the deploy
  job at once, with no slack. The old (1.1.0) cleanup revision knows nothing of the bank or tailoring runs, and
  Postgres keeps no cascade on `bank_bankentry` or `ai_tailorrun` (Django cascades in Python), so its delete of an
  expired guest that owns bank or run rows fails with a foreign key violation. Guests created under 1.1.0 get such
  rows as soon as they use the new UI (starting a run fills an empty bank from the resume, and the bank page can copy
  a resume in) and expire within hours, so the first hourly run after the deploy can already fail. The task then exits
  non-zero (the failed-task alarm fires) and no expired guest is deleted, which breaks the 24-hour deletion promise.
  One failed run is possible if a scheduled run falls before the new revision is in place. Recovery: run the
  `PortfolioApps` deploy. The next hourly cleanup on the new revision deletes the backlog (a run's `post_delete`
  signal removes its LangGraph checkpoint rows with it) and also sweeps any checkpoint thread no run owns
  (`checkpoint_threads_swept` in its summary line).
- **During the two-copy overlap**, 1.1.0 code that deletes a user or a resume owning bank or run rows (the cleanup,
  the 1.1.0 account delete or end-demo, and a resume `DELETE`) answers 500 until the old copy drains. Open 1.1.0 tabs
  also get a 404 from the old tailor modal (`/api/ai/tailor-jd` is gone) until they are reloaded.

## Release tags

Each release is tagged on `main` (an annotated `vX.Y.Z` tag, as `v1.0.0` was) once its deploy and smoke checks pass.
The remote has tags only up to `v1.0.0`, so the CHANGELOG's `[1.1.0]` and `[1.2.0]` compare links answer 404 until
both exist. When `v1.2.0` is tagged (on the 1.2.0 release merge), also tag `v1.1.0` at the 1.1.0 release merge on
`main`: `a14dc53e3d69a8262f41732ad9f9f75ad0283078` ("Merge pull request #64 from musicteachj/dev", 2026-12-05, whose
`package.json` says 1.1.0). For example, `git tag -a v1.1.0 a14dc53 -m "1.1.0"`, then push both tags.

## WAF expensive-paths rule

Rate-limit `/api/ai/*` and `POST /api/demo/start`. The app's own start limits key IPv4 per address and IPv6 per /64.

## PostgreSQL 17 setup

Once, as the init superuser: run the three statements from `docker/postgres-init/01-resumeiq-role.sql` (create the
`resumeiq` login role, create the `resumeiq` database owned by it, revoke `CONNECT` from `PUBLIC`) with a generated
password instead of the local one. Use `scram-sha-256` authentication.

Connection budget: up to 16 Django connections per task (2 workers x 8 threads, `CONN_MAX_AGE` 60), plus one
checkpointer connection per live tailoring stream (its own psycopg connection, closed when the stretch ends): at most
`TAILOR_STREAMS_PER_PROCESS` (4) x 2 workers = 8, so up to 24 per task. A rolling deploy doubles it to 48, plus the two
one-off tasks. The 24 is a soft ceiling: a stream whose client disconnects frees its slot while its worker finishes the
step (up to about 100 s), holding its two connections outside the cap.

The shared server (checked 2026-12-09, read only, through SSM on the server): `max_connections` 100 and
`superuser_reserved_connections` 3 (portfolio-infra sets neither), so the apps share 97; no database or login role has
its own limit. Only Open Door shares it (Packwright and Folio use MongoDB): up to 15 per task (SQLAlchemy's default
pool, 5 plus 10 overflow), 30 during its deploy, and its hourly cleanup up to 15 more. A ResumeIQ deploy therefore
peaks at about 48 + 2 + 15 + 15 = 80. Deploying ResumeIQ and Open Door at the same time could reach about 96, at the
limit, so never run their deploys together. To check again, in a server shell:
`sudo docker exec "$(sudo docker ps --filter label=com.amazonaws.ecs.task-definition-family=postgres --format '{{.Names}}')" psql -X -U postgres -c 'SHOW max_connections'`.

## Turnstile

One site covering the four hostnames; action `start-demo`. The app refuses Cloudflare's test keys in production
unless every `ALLOWED_HOSTS` entry is `localhost` or `127.0.0.1`.

## Rollback

Redeploy the previous image. Migrations are additive, so the previous image reads the migrated schema, but 1.1.0 cannot
delete users or resumes that own 1.2.0 rows (the foreign keys have no database cascade), so after rolling back
from 1.2.0 to 1.1.0 clear those rows, as the `resumeiq` role, or the hourly cleanup, account delete, and resume
delete fail. Run the statements only after the rollback deployment has settled with no 1.2.0 task left (every
running task on the 1.1.0 task definition): during the overlap a demo start on a 1.2.0 task still seeds bank rows. If
rows appeared after you ran them (check `SELECT COUNT(*) FROM bank_bankentry;`), run them again. This discards every
experience bank entry and tailoring run (tailored resumes already saved stay):

```sql
DELETE FROM checkpoint_writes;
DELETE FROM checkpoint_blobs;
DELETE FROM checkpoints;
DELETE FROM ai_tailorrun;
DELETE FROM bank_bankentry;
```

(`ai_tailorrun` and `bank_bankentry` are the 1.2.0 tables with keys to `accounts_user` and `resumes_resume`; the
checkpoint tables have no keys. `bank_bankentry` points at itself for facts, so delete the whole table in one
statement. `checkpoint_migrations` stays.) For a
failed smoke test, follow portfolio-infra's `docs/runbooks/incident.md`, "A deploy's smoke test failed".
