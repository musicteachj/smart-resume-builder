import type { TailorQuestion } from "@/api/generated/model";

/** One finished step, as the stream or the run detail reports it (server step name, server summary). */
export interface StepEvent {
  step: string;
  summary: string;
}

type StepKey = "select" | "find_gaps" | "ask" | "rewrite" | "fact_check" | "score";

/** The six steps the page shows, in order, with the server step each one stands for. `finish` only ends a run. */
const STEPS: { key: StepKey; label: string; running: string; gerund: string }[] = [
  { key: "select", label: "Pick experience", running: "Reading your bank", gerund: "picking experience" },
  { key: "find_gaps", label: "Find gaps", running: "Comparing the posting with your bank", gerund: "finding gaps" },
  { key: "ask", label: "Your answers", running: "Saving your answers", gerund: "saving your answers" },
  { key: "rewrite", label: "Write", running: "Writing from your bank", gerund: "writing" },
  { key: "fact_check", label: "Fact-check", running: "Checking every line against your bank", gerund: "fact-checking" },
  { key: "score", label: "Score", running: "Scoring the match", gerund: "scoring" },
];

export const STEP_COUNT = STEPS.length;

/** The page's label for a server step name ("select" is "Pick experience"); null for `finish` or an unknown name. */
export function stepLabel(step: string): string | null {
  return STEPS.find((s) => s.key === step)?.label ?? null;
}

/** Where the run is, as the rail needs it: before a run, streaming, waiting on answers, finished, stopped (a dropped
 * stream, a failed run, or an error after the run began), or held (a refusal paused it between steps, so no step was
 * cut off). */
export type RailPhase = "idle" | "running" | "paused" | "done" | "stopped" | "held";

/** `paused` waits on the visitor's answers; `held` is a step a refusal kept from starting (the run picks it up). */
export type ItemState = "waiting" | "running" | "paused" | "held" | "done" | "skipped" | "interrupted";

export interface RailItem {
  key: StepKey;
  label: string;
  state: ItemState;
  /** The line under the label: the server's summary, a count, or the running and waiting copy. */
  summary: string;
  /** "writing", for "The connection dropped while writing." */
  gerund: string;
}

export interface RailInput {
  steps: StepEvent[];
  phase: RailPhase;
  /** The questions of the latest pause, kept while the answers are being sent (until the `ask` step arrives). */
  questions: TailorQuestion[];
}

export interface Rail {
  items: RailItem[];
  /** The index of the step running, waiting, held, or interrupted; null before a run, once it is done, and when a
   * stopped or held run's next step can't be known. */
  current: number | null;
  /** The newest finished step ("Find gaps", "finding gaps") with its line, for "It dropped after finding gaps." */
  lastDone: { label: string; gerund: string; summary: string } | null;
  /** The compact (tablet) header: a step's name always comes with that step's own line, never another step's. */
  progress: { headline: string; detail: string };
}

const WORDS = ["Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"];

/** "Two questions before writing": the pause's heading, and what the live region says when it comes. */
export function questionsHeading(n: number): string {
  return `${WORDS[n] ?? n} ${n === 1 ? "question" : "questions"} before writing`;
}

/** The step expected after the last one, or "finishing" when it can't be known (after a score: another rewrite, or
 * the end). Questions still being answered mean `ask` runs next. */
function nextStep(last: string | undefined, answering: boolean): StepKey | "finishing" | null {
  switch (last) {
    case undefined:
      return "select";
    case "select":
      return "find_gaps";
    case "find_gaps":
    case "fact_check":
      return answering ? "ask" : last === "find_gaps" ? "rewrite" : "score";
    case "ask":
      return "rewrite";
    case "rewrite":
      return "fact_check";
    case "score":
      return "finishing";
    default:
      return null; // finish, or a step this client doesn't know
  }
}

/** What the steps rail shows for a run: pure, so the page and its tests agree. */
export function railState({ steps, phase, questions }: RailInput): Rail {
  const latestOf = new Map<string, string>();
  const counts = new Map<string, number>();
  for (const s of steps) {
    latestOf.set(s.step, s.summary);
    counts.set(s.step, (counts.get(s.step) ?? 0) + 1);
  }
  const last = steps.at(-1)?.step;

  let currentKey: StepKey | null = null;
  let finishing = false;
  if (phase === "paused") {
    currentKey = "ask";
  } else if (phase === "running" || phase === "stopped" || phase === "held") {
    const next = nextStep(last, questions.length > 0);
    // A live stream would have sent the questions right after Find gaps or Fact-check, so it is writing or scoring;
    // a stopped run may have been about to ask, and after a score anything may follow: don't guess.
    const guess = next === "finishing" || ((last === "find_gaps" || last === "fact_check") && questions.length === 0);
    if (phase === "running" || !guess) {
      finishing = next === "finishing";
      currentKey = next === "finishing" ? "score" : next;
    }
  }
  // Writing (or anything after it) has happened, or is streaming now: the answers step was skipped unless it ran.
  // A stopped run's next step is only a guess, so it isn't evidence.
  const pastAsk =
    ["rewrite", "fact_check", "score", "finish"].some((k) => counts.has(k)) ||
    (currentKey === "rewrite" && phase === "running");

  // The one source of a finished step's line, so a live run and the same run read back after a reload say the same:
  // the server's summary, or a count of drafts once there are several.
  const finished = (key: StepKey): string => {
    if (key === "rewrite" && (counts.get("rewrite") ?? 0) > 1) return `${counts.get("rewrite")} drafts`;
    return latestOf.get(key) ?? "";
  };

  const items = STEPS.map(({ key, label, running, gerund }): RailItem => {
    const item = { key, label, gerund };
    if (key === currentKey) {
      if (phase === "paused") return { ...item, state: "paused", summary: "Waiting for you" };
      if (phase === "stopped") return { ...item, state: "interrupted", summary: "Interrupted" };
      if (phase === "held") return { ...item, state: "held", summary: "Paused" };
      return { ...item, state: "running", summary: finishing ? "Finishing up" : running };
    }
    if (latestOf.has(key)) return { ...item, state: "done", summary: finished(key) };
    if (key === "ask" && pastAsk) return { ...item, state: "skipped", summary: "Nothing to ask" };
    return { ...item, state: "waiting", summary: "" };
  });

  const current = currentKey === null ? null : STEPS.findIndex((s) => s.key === currentKey);
  const lastItem = items.find((i) => i.key === last);
  const lastDone = lastItem
    ? { label: lastItem.label, gerund: lastItem.gerund, summary: finished(lastItem.key) }
    : null;

  let progress = { headline: "", detail: "" };
  if (current !== null) {
    const item = items[current]!;
    progress = { headline: `Step ${current + 1} of ${STEP_COUNT}: ${item.label}`, detail: item.summary };
  } else if (phase === "done") {
    progress = { headline: "All steps done", detail: steps.at(-1)?.summary ?? "" };
  } else if (lastDone) {
    progress = { headline: `${phase === "held" ? "Paused" : "Stopped"} after ${lastDone.label}`, detail: lastDone.summary };
  }
  return { items, current, lastDone, progress };
}
