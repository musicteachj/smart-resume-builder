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
  const rail = railState({ steps: [], phase: "idle", questions: [], ...input });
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
  });

  it("keeps the server's Find gaps summary while waiting on the answers", () => {
    const rail = view({
      phase: "paused",
      steps: [s("select"), s("find_gaps", "1 gap, 1 missing number")],
      questions: [q("gap", "a"), q("number", "b")],
    });
    expect(rail.summaries[1]).toBe("1 gap, 1 missing number");
    expect(rail.states[2]).toBe("paused");
    expect(rail.summaries[2]).toBe("Waiting for you");
    expect(rail.current).toBe(2);
  });

  it("gives each step the same line live and after a reload (one source: the steps)", () => {
    const steps = [s("select", "Picked 9 of 14 entries"), s("find_gaps", "1 gap, 1 missing number"), s("ask", "Got answers to 2 of 2 questions")];
    // Live: the questions were on screen moments ago. Restored: only the steps came back.
    const live = view({ phase: "running", steps, questions: [q("gap", "a"), q("number", "b")] });
    const restored = view({ phase: "stopped", steps });
    expect(live.summaries.slice(0, 3)).toEqual(restored.summaries.slice(0, 3));
    expect(live.summaries[1]).toBe("1 gap, 1 missing number");
  });

  it("goes to the answers step (not Write) while answers are being sent", () => {
    const rail = view({ phase: "running", steps: [s("select"), s("find_gaps")], questions: [q("gap")] });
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
    const paused = view({ phase: "paused", steps, questions: [q("conflict")] });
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
    expect(rail.progress).toEqual({ headline: "All steps done", detail: "Finished after 1 rewrite" });
  });

  it("marks the step that was going as interrupted when the run stopped", () => {
    const rail = view({ phase: "stopped", steps: [s("select"), s("find_gaps"), s("ask"), s("rewrite")] });
    expect(rail.current).toBe(4);
    expect(rail.states[4]).toBe("interrupted");
    expect(rail.summaries[4]).toBe("Interrupted");
    expect(rail.items[4].gerund).toBe("fact-checking");
  });

  it("doesn't guess the next step when a run stopped right after Find gaps", () => {
    const rail = view({ phase: "stopped", steps: [s("select"), s("find_gaps", "1 gap, 1 missing number")] });
    expect(rail.current).toBeNull();
    expect(rail.states).toEqual(["done", "done", "waiting", "waiting", "waiting", "waiting"]);
    expect(rail.lastDone).toEqual({ label: "Find gaps", gerund: "finding gaps", summary: "1 gap, 1 missing number" });
    expect(rail.progress).toEqual({ headline: "Stopped after Find gaps", detail: "1 gap, 1 missing number" });
  });

  it("doesn't guess after a score either, or after a fact-check with nothing known to ask", () => {
    const steps = [s("select"), s("find_gaps"), s("rewrite"), s("fact_check")];
    expect(view({ phase: "stopped", steps }).current).toBeNull();
    expect(view({ phase: "stopped", steps: [...steps, s("score")] }).lastDone?.gerund).toBe("scoring");
    expect(view({ phase: "stopped", steps: [...steps, s("score")] }).current).toBeNull();
    // With the questions known, the run was sending answers: that step was going.
    expect(view({ phase: "stopped", steps, questions: [q("conflict")] }).current).toBe(2);
  });

  it("holds the next step, not interrupted, when a refusal paused the run between steps", () => {
    const rail = view({ phase: "held", steps: [s("select"), s("find_gaps"), s("ask"), s("rewrite")] });
    expect(rail.current).toBe(4);
    expect(rail.states[4]).toBe("held");
    expect(rail.summaries[4]).toBe("Paused");
    expect(rail.states).not.toContain("interrupted");
    expect(rail.summaries).not.toContain("Interrupted");
    expect(rail.progress).toEqual({ headline: "Step 5 of 6: Fact-check", detail: "Paused" });
  });

  it("doesn't guess the held step when it can't be known, and says where it paused", () => {
    const rail = view({ phase: "held", steps: [s("select"), s("find_gaps", "1 gap, 1 missing number")] });
    expect(rail.current).toBeNull();
    expect(rail.states).not.toContain("interrupted");
    expect(rail.progress).toEqual({ headline: "Paused after Find gaps", detail: "1 gap, 1 missing number" });
  });

  describe("the compact (tablet) progress line", () => {
    const wrote = [s("select"), s("find_gaps", "Found nothing to ask"), s("rewrite", "Wrote draft 1: 1 role, 4 bullets, 4 skills")];

    it("pairs the running step with its own line, not the previous step's summary", () => {
      expect(view({ phase: "running", steps: [s("select", "Picked 12 of 22 entries")] }).progress).toEqual({
        headline: "Step 2 of 6: Find gaps",
        detail: "Comparing the posting with your bank",
      });
    });

    it("says Interrupted for the step a drop cut off, never the last step's summary", () => {
      const { progress } = view({ phase: "stopped", steps: wrote });
      expect(progress).toEqual({ headline: "Step 5 of 6: Fact-check", detail: "Interrupted" });
      expect(progress.detail).not.toContain("Wrote draft");
    });

    it("waits for you on the answers step", () => {
      expect(view({ phase: "paused", steps: [s("select"), s("find_gaps")], questions: [q("gap")] }).progress).toEqual({
        headline: "Step 3 of 6: Your answers",
        detail: "Waiting for you",
      });
    });

    it("says nothing before a run", () => {
      expect(view({}).progress).toEqual({ headline: "", detail: "" });
    });
  });
});
