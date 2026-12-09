import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { TailorRun } from "@/api/generated/model";

import type { TailorEvent, TailorRunRequest } from "./stream";

const mocks = vi.hoisted(() => ({
  stream: vi.fn(),
  retrieve: vi.fn(),
  destroy: vi.fn(),
}));

vi.mock("./stream", () => ({ streamTailorRun: mocks.stream }));
vi.mock("@/api/generated/ai/ai", () => ({
  tailorRunRetrieve: (id: string) => mocks.retrieve(id),
  tailorRunDestroy: (id: string) => mocks.destroy(id),
}));
vi.mock("@/api/generated/bank/bank", () => ({ getBankEntriesListQueryKey: () => ["/api/bank/entries"] }));
vi.mock("@/api/generated/resumes/resumes", () => ({ getListResumesQueryKey: () => ["/api/resumes/"] }));

import { answersKey, POLL_GIVE_UP_MS, POLL_MS, runKey, useTailorRun } from "./useTailorRun";

const RESUME = "res-1";

const run = (over: Partial<TailorRun> = {}): TailorRun => ({
  id: "run-1",
  status: "running",
  job_title: "Platform Engineer",
  job_description: "We need a platform engineer.",
  created_at: "2026-12-06T12:00:00Z",
  source_resume_id: RESUME,
  steps: [{ step: "select", summary: "Picked 12 of 22 entries", at: "2026-12-06T12:00:05Z" }],
  pending_questions: [],
  result: null,
  result_resume_id: null,
  live: false,
  ...over,
});

const RESULT = {
  draft: { summary: "Platform engineer.", roles: [], skills: [] },
  removed: [],
  match_score: 82,
  findings: [],
};

let emit: (e: TailorEvent) => void;
let finish: () => void;
let lastSignal: AbortSignal;
let invalidate: ReturnType<typeof vi.spyOn>;

function setup(resumeId = RESUME) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  invalidate = vi.spyOn(client, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(({ id }) => useTailorRun(id), { wrapper, initialProps: { id: resumeId } });
}

describe("useTailorRun", () => {
  beforeEach(() => {
    sessionStorage.clear();
    vi.clearAllMocks();
    mocks.retrieve.mockResolvedValue(run());
    mocks.destroy.mockResolvedValue(undefined);
    mocks.stream.mockImplementation(
      (_req: TailorRunRequest, onEvent: (e: TailorEvent) => void, signal: AbortSignal) => {
        emit = onEvent;
        lastSignal = signal;
        return new Promise<void>((resolve) => {
          finish = resolve;
        });
      },
    );
  });

  it("starts idle with no stored run", () => {
    const { result } = setup();
    expect(result.current.phase).toBe("idle");
    expect(mocks.retrieve).not.toHaveBeenCalled();
  });

  it("stores the run id when the run starts and asks the server for the posting title", async () => {
    const { result } = setup();
    act(() => result.current.start("We need a platform engineer."));
    expect(mocks.stream).toHaveBeenCalledWith(
      { kind: "start", resumeId: RESUME, jobDescription: "We need a platform engineer." },
      expect.any(Function),
      expect.any(AbortSignal),
    );
    act(() => emit({ type: "run", runId: "run-1" }));
    expect(sessionStorage.getItem(runKey(RESUME))).toBe("run-1");
    await waitFor(() => expect(result.current.job?.title).toBe("Platform Engineer"));
  });

  it("forgets a stored run that belongs to another resume", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    mocks.retrieve.mockResolvedValue(run({ source_resume_id: "someone-else" }));
    const { result } = setup();
    expect(result.current.phase).toBe("restoring");
    await waitFor(() => expect(result.current.phase).toBe("idle"));
    expect(sessionStorage.getItem(runKey(RESUME))).toBeNull();
  });

  it("forgets the answer drafts of a stored run that belongs to another resume", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    sessionStorage.setItem(answersKey("run-1"), "{}");
    mocks.retrieve.mockResolvedValue(run({ source_resume_id: "someone-else" }));
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("idle"));
    expect(sessionStorage.getItem(answersKey("run-1"))).toBeNull();
  });

  it("forgets a stored run the server no longer has", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    mocks.retrieve.mockRejectedValue({ isAxiosError: true, response: { status: 404, data: {} } });
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("idle"));
    expect(sessionStorage.getItem(runKey(RESUME))).toBeNull();
  });

  it("restores a paused run with its questions", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    const question = {
      id: "q1",
      kind: "gap" as const,
      topic: "Terraform",
      entry_id: null,
      text: "Have you used Terraform?",
      suggested_answer: null,
    };
    mocks.retrieve.mockResolvedValue(
      run({
        status: "paused",
        steps: [
          { step: "select", summary: "Picked", at: "" },
          { step: "find_gaps", summary: "1 gap", at: "" },
        ],
        pending_questions: [question],
      }),
    );
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("paused"));
    expect(result.current.questions).toEqual([question]);
    expect(result.current.job?.description).toBe("We need a platform engineer.");
  });

  it("offers Continue for a reloaded run that was still running", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("interrupted"));
    expect(result.current.interruption).toBe("dropped");

    act(() => result.current.continueRun());
    expect(mocks.stream).toHaveBeenLastCalledWith(
      { kind: "continue", runId: "run-1" },
      expect.any(Function),
      expect.any(AbortSignal),
    );
    expect(result.current.phase).toBe("running");
  });

  it("offers Continue after a dropped stream", () => {
    const { result } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "run", runId: "run-1" }));
    act(() => emit({ type: "dropped" }));
    expect(result.current.phase).toBe("interrupted");
  });

  it("shows the server's copy for an error event", () => {
    const { result } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "run", runId: "run-1" }));
    act(() => emit({ type: "error", code: "run_failed", detail: "This run has failed too many times." }));
    expect(result.current.phase).toBe("error");
    expect(result.current.error).toEqual({ code: "run_failed", detail: "This run has failed too many times." });
  });

  it.each(["ai_daily_used", "ai_off", "ai_visitor_used", "ai_run_too_large", "ai_busy"])(
    "treats a budget refusal (%s) on a started run as paused: the server copy, and Continue later",
    (code) => {
      const { result } = setup();
      act(() => result.current.start("posting"));
      act(() => emit({ type: "run", runId: "run-1" }));
      act(() => emit({ type: "error", code, detail: "Today's demo AI budget is used up." }));
      expect(result.current.phase).toBe("interrupted");
      expect(result.current.interruption).toBe("paused");
      expect(result.current.error?.detail).toBe("Today's demo AI budget is used up.");
    },
  );

  it("treats the provider limit on a started run as failed, like a restored run, with the server copy", () => {
    const { result } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "run", runId: "run-1" }));
    act(() => emit({ type: "error", code: "ai_provider_limit", detail: "The AI service is at its limit." }));
    expect(result.current.phase).toBe("interrupted");
    expect(result.current.interruption).toBe("failed");
    expect(result.current.error?.detail).toBe("The AI service is at its limit.");
  });

  it("refreshes the bank when a run starts and when it pauses on questions", () => {
    const { result } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "run", runId: "run-1" }));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/bank/entries"] });
    invalidate.mockClear();
    act(() => emit({ type: "questions", questions: [] }));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/bank/entries"] });
  });

  it("keeps the start view for a refusal before the run began", () => {
    const { result } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "error", code: "ai_limit", detail: "You've used today's AI calls." }));
    expect(result.current.phase).toBe("idle");
    expect(result.current.error?.detail).toBe("You've used today's AI calls.");
  });

  it("turns a bug in the event handler into the fallback error, not an unhandled rejection", async () => {
    mocks.stream.mockRejectedValueOnce(new Error("callback threw"));
    const { result } = setup();
    act(() => result.current.start("posting"));
    await waitFor(() => expect(result.current.error).not.toBeNull());
    expect(result.current.error?.detail).toMatch(/Something went wrong/);
  });

  it("announces finished steps, but not the pause, drop, or result (focus moves to their headings)", () => {
    const { result } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "run", runId: "run-1" }));
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    expect(result.current.announcements.at(-1)?.text).toBe("Pick experience done: Picked 12 of 22 entries");
    act(() =>
      emit({
        type: "questions",
        questions: [{ id: "a", kind: "gap", topic: "x", entry_id: null, text: "?", suggested_answer: null }],
      }),
    );
    act(() => emit({ type: "result", result: RESULT, resultResumeId: "res-2" }));
    expect(result.current.announcements.map((a) => a.text)).toEqual(["Pick experience done: Picked 12 of 22 entries"]);
  });

  it("refreshes the resumes list when it restores a done run (its tailored resume exists now)", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    mocks.retrieve.mockResolvedValue(run({ status: "done", result: RESULT, result_resume_id: "res-2" }));
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("done"));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/resumes/"] });
  });

  it("doesn't refresh the resumes list when it restores a run that isn't done", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("interrupted"));
    expect(invalidate).not.toHaveBeenCalledWith({ queryKey: ["/api/resumes/"] });
  });

  it("calls a restored run paused with no questions (a budget refusal mid-run) stopped, not dropped", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    mocks.retrieve.mockResolvedValue(run({ status: "paused", pending_questions: [] }));
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("interrupted"));
    expect(result.current.interruption).toBe("paused");
  });

  it("ignores the posting title of a run the visitor has since left", async () => {
    let resolve: (r: TailorRun) => void = () => {};
    mocks.retrieve.mockImplementation(() => new Promise<TailorRun>((r) => (resolve = r)));
    const { result } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "run", runId: "run-1" }));
    act(() => emit({ type: "error", code: "ai_unavailable", detail: "No AI." }));
    await act(async () => {
      await result.current.startOver();
    });
    await act(async () => resolve(run()));
    expect(result.current.phase).toBe("idle");
    expect(result.current.job).toBeNull();
  });

  it("saves the result, refreshes the resumes and the bank, and drops the answer drafts", () => {
    sessionStorage.setItem(answersKey("run-1"), "{}");
    const { result } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "run", runId: "run-1" }));
    act(() => emit({ type: "result", result: RESULT, resultResumeId: "res-2" }));
    expect(result.current.phase).toBe("done");
    expect(result.current.resultResumeId).toBe("res-2");
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/resumes/"] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/bank/entries"] });
    expect(sessionStorage.getItem(answersKey("run-1"))).toBeNull();
    // The run id stays, so a reload of the done view still shows the result.
    expect(sessionStorage.getItem(runKey(RESUME))).toBe("run-1");
  });

  it("forgets a done run once the visitor leaves the page", () => {
    const { result, unmount } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "run", runId: "run-1" }));
    act(() => emit({ type: "result", result: RESULT, resultResumeId: "res-2" }));
    unmount();
    expect(sessionStorage.getItem(runKey(RESUME))).toBeNull();
  });

  it("aborts the stream when the page unmounts, and keeps a running run to continue", () => {
    const { result, unmount } = setup();
    act(() => result.current.start("posting"));
    act(() => emit({ type: "run", runId: "run-1" }));
    unmount();
    expect(lastSignal.aborted).toBe(true);
    expect(sessionStorage.getItem(runKey(RESUME))).toBe("run-1");
    finish();
  });

  it("starts over: deletes the run, clears what was stored, and keeps the posting", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    sessionStorage.setItem(answersKey("run-1"), "{}");
    mocks.retrieve.mockResolvedValue(run({ status: "failed" }));
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("interrupted"));

    let posting: string | null = null;
    await act(async () => {
      posting = await result.current.startOver();
    });
    expect(mocks.destroy).toHaveBeenCalledWith("run-1");
    expect(posting).toBe("We need a platform engineer.");
    expect(result.current.phase).toBe("idle");
    expect(sessionStorage.getItem(runKey(RESUME))).toBeNull();
    expect(sessionStorage.getItem(answersKey("run-1"))).toBeNull();
  });

  it("starts over even when the run is already gone", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    mocks.retrieve.mockResolvedValue(run({ status: "failed" }));
    mocks.destroy.mockRejectedValue({ isAxiosError: true, response: { status: 404, data: {} } });
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("interrupted"));
    await act(async () => {
      await result.current.startOver();
    });
    expect(result.current.phase).toBe("idle");
  });

  it("stays on the run and shows the server's reason when the run is busy", async () => {
    sessionStorage.setItem(runKey(RESUME), "run-1");
    mocks.retrieve.mockResolvedValue(run({ status: "failed" }));
    mocks.destroy.mockRejectedValue({
      isAxiosError: true,
      response: { status: 409, data: { code: "run_busy", detail: "This run is still going." } },
    });
    const { result } = setup();
    await waitFor(() => expect(result.current.phase).toBe("interrupted"));
    await act(async () => {
      await result.current.startOver();
    });
    expect(result.current.phase).toBe("interrupted");
    expect(result.current.startOverError).toBe("This run is still going.");
    expect(sessionStorage.getItem(runKey(RESUME))).toBe("run-1");
  });

  describe("a run a stream still holds (R48)", () => {
    const QUESTION = {
      id: "q1",
      kind: "gap" as const,
      topic: "Terraform",
      entry_id: null,
      text: "Have you used Terraform?",
      suggested_answer: null,
    };
    const tick = (ms: number) => act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });

    beforeEach(() => {
      vi.useFakeTimers();
      sessionStorage.setItem(runKey(RESUME), "run-1");
    });
    afterEach(() => vi.useRealTimers());

    it("waits, offering nothing, and shows the questions once the run pauses", async () => {
      mocks.retrieve
        .mockResolvedValueOnce(run({ live: true }))
        .mockResolvedValueOnce(run({ live: true, steps: [{ step: "select", summary: "Picked", at: "" }] }))
        .mockResolvedValueOnce(run({ status: "paused", pending_questions: [QUESTION] }));
      const { result } = setup();
      await tick(0);
      expect(result.current.phase).toBe("waiting");
      await tick(POLL_MS);
      expect(result.current.phase).toBe("waiting");
      expect(mocks.retrieve).toHaveBeenCalledTimes(2);
      await tick(POLL_MS);
      expect(result.current.phase).toBe("paused");
      expect(result.current.questions).toEqual([QUESTION]);
      await tick(POLL_MS * 3);
      expect(mocks.retrieve).toHaveBeenCalledTimes(3); // polling stopped
    });

    it("offers Continue once the run is running with no stream", async () => {
      mocks.retrieve.mockResolvedValueOnce(run({ live: true })).mockResolvedValueOnce(run({ live: false }));
      const { result } = setup();
      await tick(0);
      expect(result.current.phase).toBe("waiting");
      await tick(POLL_MS);
      expect(result.current.phase).toBe("interrupted");
      expect(result.current.interruption).toBe("dropped");
    });

    it("gives up after five minutes and offers Continue", async () => {
      mocks.retrieve.mockResolvedValue(run({ live: true }));
      const { result } = setup();
      await tick(0);
      await tick(POLL_GIVE_UP_MS + POLL_MS);
      expect(result.current.phase).toBe("interrupted");
    });

    it("forgets the run and its answer drafts when the run is gone while waiting", async () => {
      sessionStorage.setItem(answersKey("run-1"), "{}");
      mocks.retrieve
        .mockResolvedValueOnce(run({ live: true }))
        .mockRejectedValueOnce({ isAxiosError: true, response: { status: 404, data: {} } });
      const { result } = setup();
      await tick(0);
      expect(result.current.phase).toBe("waiting");
      await tick(POLL_MS);
      expect(result.current.phase).toBe("idle");
      expect(sessionStorage.getItem(runKey(RESUME))).toBeNull();
      expect(sessionStorage.getItem(answersKey("run-1"))).toBeNull();
    });

    it("announces the steps that finish while waiting, as live steps are", async () => {
      const picked = { step: "select", summary: "Picked 12 of 22 entries", at: "" };
      const found = { step: "find_gaps", summary: "1 gap", at: "" };
      mocks.retrieve
        .mockResolvedValueOnce(run({ live: true, steps: [] }))
        .mockResolvedValueOnce(run({ live: true, steps: [picked] }))
        .mockResolvedValueOnce(run({ live: true, steps: [picked] }))
        .mockResolvedValueOnce(run({ status: "paused", steps: [picked, found], pending_questions: [QUESTION] }));
      const { result } = setup();
      await tick(0);
      expect(result.current.announcements).toEqual([]); // a reload reads nothing out
      await tick(POLL_MS);
      expect(result.current.announcements.map((a) => a.text)).toEqual(["Pick experience done: Picked 12 of 22 entries"]);
      await tick(POLL_MS); // no new step: nothing new is said
      expect(result.current.announcements).toHaveLength(1);
      await tick(POLL_MS);
      expect(result.current.phase).toBe("paused");
      expect(result.current.announcements.map((a) => a.text)).toEqual([
        "Pick experience done: Picked 12 of 22 entries",
        "Find gaps done: 1 gap",
      ]);
    });

    it("refreshes the resumes list when the run it waited on is done", async () => {
      mocks.retrieve
        .mockResolvedValueOnce(run({ live: true }))
        .mockResolvedValueOnce(run({ status: "done", result: RESULT, result_resume_id: "res-2" }));
      const { result } = setup();
      await tick(0);
      await tick(POLL_MS);
      expect(result.current.phase).toBe("done");
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/resumes/"] });
    });

    it("stops polling when the page unmounts", async () => {
      mocks.retrieve.mockResolvedValue(run({ live: true }));
      const { result, unmount } = setup();
      await tick(0);
      expect(result.current.phase).toBe("waiting");
      unmount();
      await tick(POLL_MS * 3);
      expect(mocks.retrieve).toHaveBeenCalledTimes(1);
    });
  });
});
