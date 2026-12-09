import { useQueryClient } from "@tanstack/react-query";
import type { AxiosError } from "axios";
import { useCallback, useEffect, useReducer, useRef } from "react";

import { tailorRunDestroy, tailorRunRetrieve } from "@/api/generated/ai/ai";
import { getBankEntriesListQueryKey } from "@/api/generated/bank/bank";
import type { TailorAnswer, TailorQuestion, TailorResult, TailorRun } from "@/api/generated/model";
import { getListResumesQueryKey } from "@/api/generated/resumes/resumes";
import { FALLBACK } from "@/features/ai/aiError";

import { stepLabel, type StepEvent } from "./railState";
import { streamTailorRun, type TailorEvent, type TailorRunRequest } from "./stream";

// --- the session's memory of a run ---------------------------------------------------------------------
// sessionStorage can throw (Safari private mode, storage off): every access is guarded, and losing it only loses
// the reload convenience.

export const runKey = (resumeId: string) => `resumeiq-tailor-run:${resumeId}`;
export const answersKey = (runId: string) => `resumeiq-tailor-answers:${runId}`;

export function readSession(key: string): string | null {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeSession(key: string, value: string | null): void {
  try {
    if (value === null) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, value);
  } catch {
    // Not kept for a reload; nothing else depends on it.
  }
}

// --- state ---------------------------------------------------------------------------------------------

export type RunPhase =
  | "restoring" // reading a stored run back after a reload
  | "idle" // the start view
  | "running" // a stream is open
  | "paused" // waiting for answers
  | "done"
  | "waiting" // a reloaded run whose step is still running on the server (a live lease): poll until it stops
  | "interrupted" // the stream dropped, or a reloaded run was left running or failed: Continue picks it up
  | "error"; // a refusal or failure once the run exists

export interface RunError {
  code: string;
  detail: string;
  retryAfter?: number;
}

export interface Job {
  title: string;
  description: string;
  createdAt: string;
}

interface State {
  phase: RunPhase;
  runId: string | null;
  steps: StepEvent[];
  questions: TailorQuestion[];
  result: TailorResult | null;
  resultResumeId: string | null;
  error: RunError | null;
  /** Why an interrupted run stopped: the connection, the run itself failed, or a refusal paused it mid-run. */
  interruption: "dropped" | "failed" | "paused" | null;
  job: Job | null;
  announcements: { id: number; text: string }[];
  startOverError: string;
}

type Action =
  | { type: "idle" }
  | { type: "restored"; run: TailorRun }
  | { type: "restoreFailed"; runId: string }
  | { type: "start"; description: string }
  | { type: "resume" }
  | { type: "event"; event: TailorEvent }
  | { type: "job"; job: Job }
  | { type: "crashed" }
  | { type: "startOverFailed"; detail: string }
  | { type: "stillLive"; run: TailorRun }
  | { type: "waitTimedOut" };

const EMPTY: Omit<State, "phase"> = {
  runId: null,
  steps: [],
  questions: [],
  result: null,
  resultResumeId: null,
  error: null,
  interruption: null,
  job: null,
  announcements: [],
  startOverError: "",
};

/** How often a waiting page reads the run, and when it stops and offers Continue instead. */
export const POLL_MS = 3000;
export const POLL_GIVE_UP_MS = 5 * 60 * 1000;

/**
 * Budget refusals (`apps/ai/refusals.py`) that stop a started run without ending it: the server releases it paused,
 * so Continue is free. `ai_provider_limit` is not one of them (see `onEvent`): the server releases that run failed.
 */
const PAUSED_BY_REFUSAL = new Set(["ai_daily_used", "ai_off", "ai_visitor_used", "ai_run_too_large", "ai_busy"]);

const LOAD_FAILED = "We couldn't load your last tailoring run. Continue it, or start over.";

let announcementId = 0;
/** Step progress only: a pause, a drop, and the result move focus to their view's heading, which is read out, so
 * announcing them too would say them twice. Keep the last few: the live region reads each new line. */
const announce = (announcements: State["announcements"], text: string) => [
  ...announcements.slice(-4),
  { id: ++announcementId, text },
];

/** "Pick experience done: Picked 12 of 22 entries", or null for a step the rail doesn't show (`finish`). */
function stepAnnouncement({ step, summary }: StepEvent): string | null {
  const label = stepLabel(step);
  return label ? `${label} done: ${summary}` : null;
}

/** The announcements with a line for each step past the ones already shown (steps only ever grow within a run). */
function announceSteps(state: State, steps: StepEvent[]): State["announcements"] {
  let announcements = state.announcements;
  for (const step of steps.slice(state.steps.length)) {
    const text = stepAnnouncement(step);
    if (text) announcements = announce(announcements, text);
  }
  return announcements;
}

const toSteps = (run: TailorRun): StepEvent[] => run.steps.map(({ step, summary }) => ({ step, summary }));

function onEvent(state: State, event: TailorEvent): State {
  switch (event.type) {
    case "run":
      return { ...state, runId: event.runId };
    case "step": {
      const steps = [...state.steps, { step: event.step, summary: event.summary }];
      // The answers were taken: the questions are no longer the run's next step.
      const questions = event.step === "ask" ? [] : state.questions;
      return { ...state, steps, questions, announcements: announceSteps(state, steps) };
    }
    case "questions":
      return { ...state, phase: "paused", questions: event.questions };
    case "result":
      return { ...state, phase: "done", questions: [], result: event.result, resultResumeId: event.resultResumeId };
    case "error": {
      const { code, detail, retryAfter } = event;
      const error: RunError = retryAfter === undefined ? { code, detail } : { code, detail, retryAfter };
      // Refused before the run began: the start view stays, with the reason.
      if (!state.runId) return { ...state, phase: "idle", error };
      // A budget refusal once the run exists: the server released it paused, and Continue picks it up at no credit.
      if (PAUSED_BY_REFUSAL.has(code)) return { ...state, phase: "interrupted", interruption: "paused", error };
      // The provider limit is released failed, like a reload restores it: Continue uses one of the run's few retries.
      if (code === "ai_provider_limit") return { ...state, phase: "interrupted", interruption: "failed", error };
      return { ...state, phase: "error", error };
    }
    case "dropped":
      if (!state.runId) return { ...state, phase: "idle", error: { code: "dropped", detail: FALLBACK } };
      return { ...state, phase: "interrupted", interruption: "dropped" };
  }
}

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case "idle":
      return { ...EMPTY, phase: "idle" };
    case "restored": {
      const { run } = action;
      const steps = toSteps(run);
      const base: State = {
        ...EMPTY,
        phase: "interrupted",
        interruption: "dropped",
        runId: run.id,
        steps,
        job: { title: run.job_title, description: run.job_description, createdAt: run.created_at },
        // A run read back after a reload says nothing (its steps are on screen); one this page was waiting on announces
        // the steps that finished meanwhile, as a live run does.
        announcements: state.phase === "waiting" ? announceSteps(state, steps) : [],
      };
      // A stream still holds it (the visitor left mid-step and came back): continue and delete would be refused
      // with run_busy, so wait for the step to finish (the hook polls).
      if (run.live) return { ...base, phase: "waiting", interruption: null };
      if (run.status === "done") {
        return { ...base, phase: "done", interruption: null, result: run.result, resultResumeId: run.result_resume_id };
      }
      if (run.status === "paused" && run.pending_questions.length > 0) {
        return { ...base, phase: "paused", interruption: null, questions: run.pending_questions };
      }
      // Running with no stream (the page was left), failed, or paused by a budget refusal mid-run: continue it.
      const interruption = run.status === "failed" ? "failed" : run.status === "paused" ? "paused" : "dropped";
      return { ...base, interruption };
    }
    case "restoreFailed":
      return { ...EMPTY, phase: "error", runId: action.runId, error: { code: "load_failed", detail: LOAD_FAILED } };
    case "start":
      return {
        ...EMPTY,
        phase: "running",
        job: { title: "", description: action.description, createdAt: "" },
        announcements: state.announcements,
      };
    case "resume":
      return { ...state, phase: "running", error: null, interruption: null, startOverError: "" };
    case "event":
      return onEvent(state, action.event);
    case "job":
      return { ...state, job: action.job };
    case "crashed":
      return { ...state, phase: state.runId ? "error" : "idle", error: { code: "client", detail: FALLBACK } };
    case "startOverFailed":
      return { ...state, startOverError: action.detail };
    case "stillLive": {
      if (state.phase !== "waiting") return state;
      const steps = toSteps(action.run);
      return { ...state, steps, announcements: announceSteps(state, steps) };
    }
    case "waitTimedOut":
      return state.phase === "waiting" ? { ...state, phase: "interrupted", interruption: "dropped" } : state;
  }
}

const status = (err: unknown) => (err as AxiosError | null)?.response?.status;

// --- the hook ------------------------------------------------------------------------------------------

/**
 * One tailoring run for a resume: starts it, streams its steps, answers its questions, continues it after a drop,
 * and starts over. The run id is kept in the session (`resumeiq-tailor-run:<resumeId>`) so a reload picks the run
 * up again; a stored run for another resume, or one the server no longer has, is forgotten.
 */
export function useTailorRun(resumeId: string) {
  const queryClient = useQueryClient();
  const [state, dispatch] = useReducer(reducer, resumeId, (id): State => ({
    ...EMPTY,
    phase: readSession(runKey(id)) ? "restoring" : "idle",
  }));
  const controller = useRef<AbortController | null>(null);
  const phaseRef = useRef(state.phase);
  useEffect(() => {
    phaseRef.current = state.phase;
  }, [state.phase]);

  /** Show a run read back from the server. A done one has saved its tailored resume (perhaps while the visitor was
   * away), so the resumes list is refreshed too. */
  const restored = useCallback(
    (run: TailorRun) => {
      if (run.status === "done") void queryClient.invalidateQueries({ queryKey: getListResumesQueryKey() });
      dispatch({ type: "restored", run });
    },
    [queryClient],
  );

  // A reload: read the stored run back.
  useEffect(() => {
    const stored = readSession(runKey(resumeId));
    if (!stored) return;
    let canceled = false;
    tailorRunRetrieve(stored).then(
      (run) => {
        if (canceled) return;
        if (run.source_resume_id !== resumeId) {
          writeSession(runKey(resumeId), null);
          writeSession(answersKey(stored), null);
          dispatch({ type: "idle" });
          return;
        }
        restored(run);
      },
      (err) => {
        if (canceled) return;
        if (status(err) === 404) {
          writeSession(runKey(resumeId), null);
          writeSession(answersKey(stored), null);
          dispatch({ type: "idle" });
        } else {
          dispatch({ type: "restoreFailed", runId: stored });
        }
      },
    );
    return () => {
      canceled = true;
    };
  }, [resumeId, restored]);

  // Waiting on a step that is still running on the server: read the run every POLL_MS until no stream holds it, then
  // show what it became (questions, the result, Continue, or the failure). After POLL_GIVE_UP_MS, offer Continue.
  // The effect is tied to the waiting phase, so leaving the page or Start over stops it.
  useEffect(() => {
    if (state.phase !== "waiting" || !state.runId) return;
    const runId = state.runId;
    const c = new AbortController();
    const since = Date.now();
    let timer: number | undefined;
    const next = () => {
      timer = window.setTimeout(() => {
        if (Date.now() - since >= POLL_GIVE_UP_MS) {
          dispatch({ type: "waitTimedOut" });
          return;
        }
        tailorRunRetrieve(runId, undefined, c.signal).then(
          (run) => {
            if (c.signal.aborted) return;
            if (run.live) {
              dispatch({ type: "stillLive", run });
              next();
            } else {
              restored(run);
            }
          },
          (err) => {
            if (c.signal.aborted) return;
            if (status(err) === 404) {
              // Gone (deleted elsewhere, or swept): forget it and its answer drafts, as a reload does.
              writeSession(runKey(resumeId), null);
              writeSession(answersKey(runId), null);
              dispatch({ type: "idle" });
            } else {
              next(); // a blip: try again on the next tick
            }
          },
        );
      }, POLL_MS);
    };
    next();
    return () => {
      c.abort();
      window.clearTimeout(timer);
    };
  }, [state.phase, state.runId, resumeId, restored]);

  // Leaving: stop reading (the server finishes the step it is on and keeps the run), and forget a done run, whose
  // result is the saved resume now. A reload doesn't unmount, so it still finds the done run.
  useEffect(
    () => () => {
      controller.current?.abort();
      if (phaseRef.current === "done") writeSession(runKey(resumeId), null);
    },
    [resumeId],
  );

  const handle = useCallback(
    (event: TailorEvent, signal: AbortSignal) => {
      if (event.type === "run") {
        writeSession(runKey(resumeId), event.runId);
        // The posting's title and date, for the rail. Tied to this stream: after a Start over or a new run, a late
        // answer must not write the old run's posting into the page.
        tailorRunRetrieve(event.runId, undefined, signal).then(
          (run) => {
            if (signal.aborted) return;
            dispatch({ type: "job", job: { title: run.job_title, description: run.job_description, createdAt: run.created_at } });
          },
          () => {},
        );
      }
      // The bank changes during a run: a start fills an empty bank from the resume, and answers are saved into it
      // (so a question can be about an entry the page hasn't loaded yet).
      if (event.type === "run" || event.type === "questions" || event.type === "result") {
        void queryClient.invalidateQueries({ queryKey: getBankEntriesListQueryKey() });
      }
      if (event.type === "result") void queryClient.invalidateQueries({ queryKey: getListResumesQueryKey() });
      dispatch({ type: "event", event });
    },
    [queryClient, resumeId],
  );

  const stream = useCallback(
    (req: TailorRunRequest) => {
      controller.current?.abort();
      const c = new AbortController();
      controller.current = c;
      streamTailorRun(
        req,
        (event) => {
          if (!c.signal.aborted) handle(event, c.signal);
        },
        c.signal,
      ).catch(() => {
        // Only a bug in the handler rejects (stream problems arrive as events): show the fallback, quietly.
        if (!c.signal.aborted) dispatch({ type: "crashed" });
      });
    },
    [handle],
  );

  const start = useCallback(
    (jobDescription: string) => {
      dispatch({ type: "start", description: jobDescription });
      stream({ kind: "start", resumeId, jobDescription });
    },
    [resumeId, stream],
  );

  const answer = useCallback(
    (answers: TailorAnswer[]) => {
      if (!state.runId) return;
      dispatch({ type: "resume" });
      stream({ kind: "answers", runId: state.runId, answers });
    },
    [state.runId, stream],
  );

  const continueRun = useCallback(() => {
    if (!state.runId) return;
    dispatch({ type: "resume" });
    stream({ kind: "continue", runId: state.runId });
  }, [state.runId, stream]);

  // The answers' drafts go once the run is done (the answers are in the bank by then).
  useEffect(() => {
    if (state.phase === "done" && state.runId) writeSession(answersKey(state.runId), null);
  }, [state.phase, state.runId]);

  /** Delete the run (a 404 means it's gone already) and go back to the start view. Resolves to the posting to keep,
   * or null when the run couldn't be deleted (the reason is in `startOverError`). */
  const startOver = useCallback(async (): Promise<string | null> => {
    const { runId, job } = state;
    if (runId) {
      try {
        await tailorRunDestroy(runId);
      } catch (err) {
        if (status(err) !== 404) {
          const detail = (err as AxiosError<{ detail?: string }>)?.response?.data?.detail;
          dispatch({ type: "startOverFailed", detail: detail ?? "We couldn't delete this run. Please try again." });
          return null;
        }
      }
      writeSession(answersKey(runId), null);
    }
    writeSession(runKey(resumeId), null);
    controller.current?.abort();
    dispatch({ type: "idle" });
    return job?.description ?? "";
  }, [resumeId, state]);

  return { ...state, start, answer, continueRun, startOver };
}
