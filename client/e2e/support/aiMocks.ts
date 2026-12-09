import { randomUUID } from "node:crypto";

import type { Page, Route } from "@playwright/test";

import type {
  AIUsage,
  AtsCheckResponse,
  BankEntry,
  CoverLetterResponse,
  GenerateSummaryResponse,
  ImproveBulletResponse,
  ParseResumeResponse,
  Resume,
  ResumeContent,
  TailorAnswer,
  TailorError,
  TailorFinding,
  TailorFixed,
  TailorQuestion,
  TailorQuestionsEventData,
  TailorResult,
  TailorResultEventData,
  TailorRun,
  TailorRunEventData,
  TailorStep,
  TailorStepEventData,
} from "../../src/api/generated/model";

/**
 * Fixtures for every `/api/ai/` endpoint, typed against the generated client so they stay
 * in step with the API. The suite never reaches Anthropic: the e2e Django has no key, and
 * these routes answer before a request leaves the browser.
 */
export const AI_USAGE: AIUsage = {
  calls_today: 1,
  calls_this_month: 1,
  daily_limit: 10,
  monthly_limit: 50,
  is_admin: false,
};

export const IMPROVED_BULLET =
  "Cut checkout latency 38% by rebuilding the payment service's caching layer, lifting conversion 4%.";

export const GENERATED_SUMMARY =
  "Product-minded software engineer with six years of experience shipping reliable web platforms.";

const PARSED_CONTENT: ResumeContent = {
  personalInfo: { name: "Jordan Rivera", email: "jordan@example.com", headline: "Software Engineer" },
  summary: "Engineer who ships.",
  workExperience: [
    {
      id: "8d4b9a52-6a0e-4f3f-9f39-7c3c1d1e2a10",
      company: "Acme Corp",
      position: "Software Engineer",
      startDate: "2021-03",
      endDate: null,
      bullets: ["Built the billing service."],
    },
  ],
  education: [],
  skills: ["TypeScript", "Python"],
  projects: [],
};

function json(route: Route, body: unknown) {
  return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
}

/** Answer every AI endpoint with a realistic fixture. Specs can override one with their own route. */
export async function mockAi(page: Page) {
  await page.route("**/api/ai/**", async (route) => {
    const url = new URL(route.request().url());
    const endpoint = url.pathname.replace(/^\/api\/ai\//, "").replace(/\/$/, "");
    if (endpoint === "tailor-runs" || endpoint.startsWith("tailor-runs/")) {
      try {
        return await handleTailorRuns(page, route, endpoint);
      } catch (err) {
        // Answer the page (so it doesn't hang), then fail the test with the mock's own message.
        await route.fulfill({ status: 500, body: `Tailoring mock failed: ${String(err)}` }).catch(() => {});
        throw err;
      }
    }
    switch (endpoint) {
      case "improve-bullet":
        return json(route, { suggestion: IMPROVED_BULLET, ai_usage: AI_USAGE } satisfies ImproveBulletResponse);
      case "generate-summary":
        return json(route, { summary: GENERATED_SUMMARY, ai_usage: AI_USAGE } satisfies GenerateSummaryResponse);
      case "ats-check":
        return json(route, {
          score: 82,
          issues: ["Two bullets start with the same verb."],
          recommendations: ["Add a measurable result to your most recent role."],
          ai_usage: AI_USAGE,
        } satisfies AtsCheckResponse);
      case "cover-letter":
        return json(route, {
          cover_letter: "Dear Hiring Manager,\n\nI am excited to apply.\n\nSincerely,\nJordan",
          ai_usage: AI_USAGE,
        } satisfies CoverLetterResponse);
      case "parse-resume":
        return json(route, { content: PARSED_CONTENT, ai_usage: AI_USAGE } satisfies ParseResumeResponse);
      default:
        // Unknown endpoint: fail loudly rather than let it through.
        return route.fulfill({ status: 500, body: `Unmocked AI endpoint: ${endpoint}` });
    }
  });
}

// ---------------------------------------------------------------------------------------------------------------
// The tailoring workflow: `POST tailor-runs` (start), `.../answers`, `.../continue` answer with a server-sent event
// stream; `GET` and `DELETE tailor-runs/<id>` are plain JSON. The wire format is the server's (`apps/ai/tailor/sse.py`):
// `event: <name>\ndata: <one-line JSON>\n\n`. Every payload is typed against the generated client.
// ---------------------------------------------------------------------------------------------------------------

export const TAILORED_TITLE = "Tailored: Platform Engineer";
export const GAP_QUESTION_ID = "q-gap-terraform";
export const NUMBER_QUESTION_ID = "q-number-speedup";
export const SAMPLE_ANSWER = "Wrote the Terraform modules for Brightwell's staging environments.";
export const REMOVED_CLAIM = "Led infrastructure for the whole engineering organization";
export const FIXED_CLAIM = "Wrote Terraform modules for staging environments";

/** How the next stream behaves; set on `tailorMock(page)` before the step that triggers it. */
export interface TailorMock {
  /** The match score the result carries. */
  score: number;
  /** The next start is refused with this (HTTP status and body) instead of streaming. */
  refuseStart: { status: number; body: TailorError } | null;
  /** The next answers stream ends after the Write step with no terminal event (a dropped connection). */
  dropAfterAnswers: boolean;
  /** While true, `GET tailor-runs/<id>` says a stream still holds the run (running, `live`), as after a visitor left
   * mid-step; set it back to false and the next read reports the run as it really is. */
  holdLive: boolean;
  /** What the app sent, in order, for assertions. */
  starts: { resume_id: string; job_description: string }[];
  answers: TailorAnswer[][];
  continues: number;
  /** The run ids `DELETE tailor-runs/<id>` was called with (Start over). */
  deleted: string[];
  /** The id of the run in progress, as `GET tailor-runs/<id>` and the stream's `run` event report it. */
  runId: string | null;
}

const mocks = new WeakMap<Page, TailorMock>();

/** The per-page tailoring mock state (created on first use; `mockAi` installs the route that reads it). */
export function tailorMock(page: Page): TailorMock {
  let mock = mocks.get(page);
  if (!mock) {
    mock = { score: 82, refuseStart: null, dropAfterAnswers: false, holdLive: false, starts: [], answers: [], continues: 0, deleted: [], runId: null };
    mocks.set(page, mock);
  }
  return mock;
}

interface RunState {
  resumeId: string;
  jobDescription: string;
  createdAt: string;
  steps: TailorStep[];
  status: TailorRun["status"];
  questions: TailorQuestion[];
  result: TailorResult | null;
  resultResumeId: string | null;
}
const runs = new WeakMap<Page, RunState>();

const SSE_HEADERS = { "content-type": "text/event-stream", "cache-control": "no-cache" };

function sse(name: string, data: unknown): string {
  return `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
}

function stream(route: Route, events: string[]) {
  return route.fulfill({ status: 200, headers: SSE_HEADERS, body: events.join("") });
}

const STEP_SUMMARIES: Record<string, string> = {
  select: "Picked 9 of 14 entries",
  find_gaps: "1 gap, 1 missing number",
  ask: "Saved 2 answers to your bank",
  rewrite: "Wrote draft 1: 1 role, 4 bullets, 4 skills",
  fact_check: "Removed 1 claim the bank doesn't support",
  finish: "Saved the tailored resume",
};

function stepEvent(state: RunState, step: string, summary?: string): string {
  const text = summary ?? STEP_SUMMARIES[step] ?? "";
  state.steps.push({ step, summary: text, at: new Date().toISOString() } satisfies TailorStep);
  return sse("step", { step, summary: text } satisfies TailorStepEventData);
}

function scoreStep(state: RunState, score: number): string {
  const label = score >= 75 ? "strong" : score >= 50 ? "good" : "needs work";
  return stepEvent(state, "score", `Match score ${score} of 100, ${label}`);
}

/** The guest's (or user's) real bank, read with the caller's own token, so citations resolve in the popover. */
async function readBank(page: Page, route: Route): Promise<BankEntry[]> {
  const res = await page.request.get("/api/bank/entries", { headers: authHeader(route) });
  return res.ok() ? ((await res.json()) as BankEntry[]) : [];
}

function authHeader(route: Route): Record<string, string> {
  const auth = route.request().headers()["authorization"];
  return auth ? { Authorization: auth } : {};
}

/**
 * A seeded bank entry the mock cites. Missing means the demo seed changed: fail with what was looked for and what the
 * bank holds, rather than cite some other entry and let a popover or screenshot quietly show the wrong thing.
 */
function need(bank: BankEntry[], what: string, match: (e: BankEntry) => boolean): BankEntry {
  const entry = bank.find(match);
  if (!entry) {
    const held = bank.map((e) => `${e.kind} "${e.title}"`).join(", ") || "nothing";
    throw new Error(`Tailoring mock: the seeded bank has no ${what} (it holds ${held}). Update aiMocks.ts or the demo seed.`);
  }
  return entry;
}

const speedupProject = (bank: BankEntry[]) =>
  need(bank, 'project "Deploy pipeline speedup"', (e) => e.kind === "project" && e.title === "Deploy pipeline speedup");

function questionsFor(bank: BankEntry[]): TailorQuestion[] {
  const speedup = speedupProject(bank);
  return [
    {
      id: GAP_QUESTION_ID,
      kind: "gap",
      topic: "Terraform",
      entry_id: null,
      text: "The posting asks for Terraform. Have you used it?",
      suggested_answer: SAMPLE_ANSWER,
    },
    {
      id: NUMBER_QUESTION_ID,
      kind: "number",
      topic: "Deploy time",
      entry_id: speedup.id,
      text: "How much faster did the deploy pipeline get?",
      suggested_answer: null,
    },
  ];
}

const CITED_SKILLS = ["AWS", "Python", "PostgreSQL", "TypeScript"];

/**
 * For an account (not a demo guest): a resume whose bank, once filled from it, holds every entry the tailoring mock
 * cites (the demo seed holds them too). Fill the bank from it before a run, as the real start would.
 */
export const TAILORABLE_CONTENT: ResumeContent = {
  personalInfo: { name: "Riley Chen", headline: "Senior Software Engineer", email: "riley.chen@example.com" },
  summary: "Senior software engineer.",
  workExperience: [
    {
      id: "tailorable-role",
      company: "Brightwell Commerce",
      position: "Senior Software Engineer",
      location: "Portland, OR",
      startDate: "2021-03",
      endDate: null,
      bullets: ["Cut p95 API latency from 840 ms to 390 ms with read replicas."],
    },
  ],
  education: [],
  skills: CITED_SKILLS,
  projects: [{ id: "tailorable-project", name: "Deploy pipeline speedup", description: "Made deploys faster.", technologies: [] }],
};

/**
 * A finished result citing real seeded bank entries: four bullets for the Brightwell role (in the demo's sample
 * wording) and four skills, plus one claim fixed by an answer and one removed. Throws if the seed lacks an entry.
 */
function resultFor(bank: BankEntry[], score: number): TailorResult {
  const role = need(
    bank,
    'role at "Brightwell Commerce"',
    (e) => e.kind === "role" && e.organization === "Brightwell Commerce",
  );
  const speedup = speedupProject(bank);
  const skills = CITED_SKILLS.map((name) => need(bank, `skill "${name}"`, (e) => e.kind === "skill" && e.title === name));
  return {
    draft: {
      summary:
        "Senior software engineer who makes releases fast and safe: moved deploys to containers, halved API latency, " +
        "and leads a team of five.",
      roles: [
        {
          entry_id: role.id,
          bullets: [
            { text: "Cut release time from about 40 minutes to 6 by moving deploys to containers.", entry_ids: [role.id, speedup.id] },
            { text: "Wrote the Terraform modules for staging and production read replicas, about 30 resources.", entry_ids: [role.id] },
            { text: "Cut p95 API latency from 840 ms to 390 ms with read replicas and caching of hot catalog queries.", entry_ids: [role.id] },
            { text: "Led a team of five engineers through a checkout rebuild that raised conversion by 11 percent.", entry_ids: [role.id] },
          ],
        },
      ],
      skills: skills.map((e) => ({ text: e.title, entry_ids: [e.id] })),
    },
    removed: [REMOVED_CLAIM],
    match_score: score,
    // As the real server leaves them: `findings` are the last fact-check's. After the last rewrite it removes what it
    // flags without asking, so no finding has a `question_id` (the model's `question` text may still be there, or
    // null as here). `fixed` lists the conflict questions an answer settled earlier in the run. The mock skips that
    // conflict pause itself; only the result's shape matters here.
    findings: [
      {
        claim: REMOVED_CLAIM,
        problem: "untraceable",
        entry_id: null,
        question: null,
        question_id: null,
        topic: null,
        declined: false,
      } satisfies TailorFinding,
    ],
    fixed: [
      {
        claim: FIXED_CLAIM,
        question: "Did you write the Terraform modules for staging, or for production too?",
        question_id: "c1-1",
        topic: "wrote terraform modules for staging", // graph._topic(FIXED_CLAIM): lowercase, cut at a word to 40
      } satisfies TailorFixed,
    ],
  };
}

/**
 * The real server saves the tailored resume when a run ends (`runs.save_result`); the mock builds it the same way
 * and saves it through the real resumes API: personal info, education, projects, template, font, and section order
 * copied from the source resume, each role's header from the bank entry it cites, and the draft's own text.
 */
async function saveTailoredResume(page: Page, route: Route, state: RunState, result: TailorResult, bank: BankEntry[]) {
  const headers = authHeader(route);
  const sourceRes = await page.request.get(`/api/resumes/${state.resumeId}/`, { headers });
  if (!sourceRes.ok()) throw new Error(`Tailoring mock: could not read the source resume: ${sourceRes.status()}`);
  const source = (await sourceRes.json()) as Resume;
  const byId = new Map(bank.map((e) => [e.id, e]));
  const content: ResumeContent = {
    personalInfo: source.content.personalInfo,
    summary: result.draft.summary,
    workExperience: result.draft.roles.map((r, i) => {
      const entry = byId.get(r.entry_id)!;
      return {
        id: `tailored-${i + 1}`,
        position: entry.title,
        company: entry.organization ?? "",
        location: entry.location ?? "",
        startDate: entry.start_date ?? "",
        endDate: entry.end_date || null,
        bullets: r.bullets.map((b) => b.text),
      };
    }),
    education: source.content.education,
    skills: result.draft.skills.map((s) => s.text),
    projects: source.content.projects ?? [],
  };
  const res = await page.request.post("/api/resumes/", {
    headers,
    data: {
      title: TAILORED_TITLE,
      template: source.template,
      document_font: source.document_font,
      section_order: source.section_order,
      content,
    },
  });
  if (!res.ok()) throw new Error(`Mock could not save the tailored resume: ${res.status()} ${await res.text()}`);
  return (await res.json()) as Resume;
}

async function finishRun(page: Page, route: Route, state: RunState, mock: TailorMock, events: string[]) {
  const bank = await readBank(page, route);
  state.result = resultFor(bank, mock.score);
  const saved = await saveTailoredResume(page, route, state, state.result, bank);
  state.resultResumeId = saved.id;
  state.status = "done";
  state.questions = [];
  events.push(scoreStep(state, mock.score), stepEvent(state, "finish"));
  events.push(
    sse("result", { result: state.result, result_resume_id: saved.id } satisfies TailorResultEventData),
  );
}

async function handleTailorRuns(page: Page, route: Route, endpoint: string) {
  const mock = tailorMock(page);
  const method = route.request().method();
  const [, id, action] = endpoint.split("/");

  if (!id) {
    // Start.
    const body = route.request().postDataJSON() as { resume_id: string; job_description: string };
    mock.starts.push(body);
    if (mock.refuseStart) {
      return route.fulfill({
        status: mock.refuseStart.status,
        contentType: "application/json",
        body: JSON.stringify(mock.refuseStart.body),
      });
    }
    const bank = await readBank(page, route);
    const state: RunState = {
      resumeId: body.resume_id,
      jobDescription: body.job_description,
      createdAt: new Date().toISOString(),
      steps: [],
      status: "paused",
      questions: questionsFor(bank),
      result: null,
      resultResumeId: null,
    };
    runs.set(page, state);
    mock.runId = randomUUID();
    const events = [
      sse("run", { run_id: mock.runId } satisfies TailorRunEventData),
      stepEvent(state, "select"),
      stepEvent(state, "find_gaps"),
      sse("questions", { questions: state.questions } satisfies TailorQuestionsEventData),
    ];
    return stream(route, events);
  }

  const state = runs.get(page);
  if (!state || id !== mock.runId) {
    return route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ detail: "Not found." }) });
  }

  if (method === "GET") {
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        id,
        status: mock.holdLive ? "running" : state.status,
        job_title: "Senior Platform Engineer",
        job_description: state.jobDescription,
        created_at: state.createdAt,
        source_resume_id: state.resumeId,
        steps: state.steps,
        pending_questions: state.status === "paused" && !mock.holdLive ? state.questions : [],
        result: state.result,
        result_resume_id: state.resultResumeId,
        live: mock.holdLive,
      } satisfies TailorRun),
    });
  }
  if (method === "DELETE") {
    mock.deleted.push(id);
    runs.delete(page);
    mock.runId = null;
    return route.fulfill({ status: 204 });
  }

  if (action === "answers") {
    const { answers } = route.request().postDataJSON() as { answers: TailorAnswer[] };
    mock.answers.push(answers);
    const events = [stepEvent(state, "ask"), stepEvent(state, "rewrite")];
    state.questions = [];
    if (mock.dropAfterAnswers) {
      // The connection ends here: no result, no error. The run stays "running" on the server.
      mock.dropAfterAnswers = false;
      state.status = "running";
      return stream(route, events);
    }
    events.push(stepEvent(state, "fact_check"));
    await finishRun(page, route, state, mock, events);
    return stream(route, events);
  }
  if (action === "continue") {
    mock.continues += 1;
    const events = [stepEvent(state, "fact_check")];
    await finishRun(page, route, state, mock, events);
    return stream(route, events);
  }
  return route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ detail: "Not found." }) });
}
