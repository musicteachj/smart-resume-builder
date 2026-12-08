import { describe, expect, it } from "vitest";

import type { TailorQuestion } from "@/api/generated/model";

import { railState, type RailInput, type StepEvent } from "./railState";

const s = (step: string, summary = `${step} summary`): StepEvent => ({ step, summary });
const q = (kind: TailorQuestion["kind"], id: string = kind): TailorQuestion => ({
  id,
  kind,
  topic: "Terraform",
  entry_id: null,
  text: "?",
  suggested_answer: null,
});

const view = (input: Partial<RailInput>) => {
  const rail = railState({ steps: [], phase: "idle", questions: [], gapQuestions: [], ...input });
  return {
    ...rail,
    states: rail.items.map((i) => i.state),
    summaries: rail.items.map((i) => i.summary),
  };
};

describe("railState", () => {
  it("lists six waiting steps before a run", () => {
    const rail = view({});
    expect(rail.items.map((i) => i.label)).toEqual([
      "Pick experience",
      "Find gaps",
      "Your answers",
      "Write",
      "Fact-check",
      "Score",
    ]);
    expect(rail.states).toEqual(Array(6).fill("waiting"));
    expect(rail.current).toBeNull();
  });

  it("runs the first step as soon as a run starts", () => {
    const rail = view({ phase: "running" });
    expect(rail.states[0]).toBe("running");
    expect(rail.current).toBe(0);
  });

  it("keeps each finished step's server summary and runs the next one", () => {
    const rail = view({ phase: "running", steps: [s("select", "Picked 12 of 22 entries")] });
    expect(rail.states.slice(0, 2)).toEqual(["done", "running"]);
    expect(rail.summaries[0]).toBe("Picked 12 of 22 entries");
    expect(rail.summaries[1]).toBe("Comparing the posting with your bank");
    expect(rail.latest).toBe("Picked 12 of 22 entries");
  });

  it("counts the questions by kind once they are known, and waits on the answers", () => {
    const rail = view({
      phase: "paused",
      steps: [s("select"), s("find_gaps", "Found 2 questions to ask")],
      questions: [q("gap", "a"), q("number", "b")],
      gapQuestions: [q("gap", "a"), q("number", "b")],
    });
    expect(rail.summaries[1]).toBe("1 gap, 1 missing number");
    expect(rail.states[2]).toBe("paused");
    expect(rail.summaries[2]).toBe("Waiting for you");
    expect(rail.current).toBe(2);
  });

  it("pluralizes the counts and adds conflicts", () => {
    const rail = view({
      phase: "paused",
      steps: [s("select"), s("find_gaps")],
      questions: [],
      gapQuestions: [q("gap", "a"), q("gap", "b"), q("number", "c"), q("number", "d"), q("conflict", "e")],
    });
    expect(rail.summaries[1]).toBe("2 gaps, 2 missing numbers, 1 conflict");
  });

  it("goes to the answers step (not Write) while answers are being sent", () => {
    const rail = view({
      phase: "running",
      steps: [s("select"), s("find_gaps")],
      questions: [q("gap")],
      gapQuestions: [q("gap")],
    });
    expect(rail.current).toBe(2);
    expect(rail.states[2]).toBe("running");
  });

  it("says nothing was asked when the run went straight to writing", () => {
    const rail = view({ phase: "running", steps: [s("select"), s("find_gaps", "Found nothing to ask")] });
    expect(rail.current).toBe(3);
    expect(rail.states[2]).toBe("skipped");
    expect(rail.summaries[2]).toBe("Nothing to ask");
  });

  it("follows the rewrite loop: rewrite, fact-check, ask, rewrite again", () => {
    const steps = [
      s("select"),
      s("find_gaps", "Found nothing to ask"),
      s("rewrite", "Wrote draft 1: 1 role, 4 bullets, 4 skills"),
      s("fact_check", "Flagged 1 claim, 1 question to ask"),
    ];
    const paused = view({ phase: "paused", steps, questions: [q("conflict")], gapQuestions: [] });
    expect(paused.current).toBe(2);
    expect(paused.states[2]).toBe("paused");
    expect(paused.summaries[3]).toBe("Wrote draft 1: 1 role, 4 bullets, 4 skills");
    // The conflict came from the fact-check, so Find gaps keeps the server's words.
    expect(paused.summaries[1]).toBe("Found nothing to ask");

    const answered = [...steps, s("ask", "Got answers to 1 of 1 question")];
    const rewriting = view({ phase: "running", steps: answered });
    expect(rewriting.current).toBe(3);
    expect(rewriting.states[2]).toBe("done");
    expect(rewriting.summaries[2]).toBe("Got answers to 1 of 1 question");

    const twice = view({ phase: "running", steps: [...answered, s("rewrite", "Wrote draft 2: 1 role, 4 bullets")] });
    expect(twice.summaries[3]).toBe("2 drafts");
    expect(twice.current).toBe(4);
  });

  it("shows Score as still finishing after a score (the next node is unknowable)", () => {
    const rail = view({
      phase: "running",
      steps: [s("select"), s("find_gaps"), s("rewrite"), s("fact_check"), s("score", "Match score 82 of 100, strong")],
    });
    expect(rail.current).toBe(5);
    expect(rail.states[5]).toBe("running");
    expect(rail.summaries[5]).toBe("Finishing up");
  });

  it("marks every step that ran done when the run is done", () => {
    const rail = view({
      phase: "done",
      steps: [
        s("select"),
        s("find_gaps"),
        s("rewrite"),
        s("fact_check"),
        s("score", "Match score 82 of 100, strong"),
        s("finish", "Finished after 1 rewrite"),
      ],
    });
    expect(rail.states).toEqual(["done", "done", "skipped", "done", "done", "done"]);
    expect(rail.summaries[5]).toBe("Match score 82 of 100, strong");
    expect(rail.current).toBeNull();
    expect(rail.latest).toBe("Finished after 1 rewrite");
  });

  it("marks the step that was going as interrupted when the run stopped", () => {
    const rail = view({ phase: "stopped", steps: [s("select"), s("find_gaps"), s("ask"), s("rewrite")] });
    expect(rail.current).toBe(4);
    expect(rail.states[4]).toBe("interrupted");
    expect(rail.summaries[4]).toBe("Interrupted");
    expect(rail.items[4].gerund).toBe("fact-checking");
  });

  it("doesn't guess the next step when a run stopped right after Find gaps", () => {
    const rail = view({ phase: "stopped", steps: [s("select"), s("find_gaps", "Found 2 questions to ask")] });
    expect(rail.current).toBeNull();
    expect(rail.states).toEqual(["done", "done", "waiting", "waiting", "waiting", "waiting"]);
    expect(rail.lastDone).toEqual({ label: "Find gaps", gerund: "finding gaps" });
  });

  it("doesn't guess after a score either, or after a fact-check with nothing known to ask", () => {
    const steps = [s("select"), s("find_gaps"), s("rewrite"), s("fact_check")];
    expect(view({ phase: "stopped", steps }).current).toBeNull();
    expect(view({ phase: "stopped", steps: [...steps, s("score")] }).lastDone?.gerund).toBe("scoring");
    expect(view({ phase: "stopped", steps: [...steps, s("score")] }).current).toBeNull();
    // With the questions known, the run was sending answers: that step was going.
    expect(view({ phase: "stopped", steps, questions: [q("conflict")] }).current).toBe(2);
  });
});
