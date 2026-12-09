import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useAuthStore } from "@/stores/auth";

import { streamTailorRun, type TailorEvent } from "./stream";

const refreshMock = vi.fn();
vi.mock("@/api/interceptors", () => ({ refreshAccessTokenOnce: () => refreshMock() }));

const enc = new TextEncoder();

function sseResponse(chunks: string[], status = 200): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const c of chunks) controller.enqueue(enc.encode(c));
      controller.close();
    },
  });
  return new Response(body, { status, headers: { "Content-Type": "text/event-stream" } });
}

function jsonResponse(data: unknown, status: number, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

const frame = (name: string, data: unknown) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;

async function collect(
  req: Parameters<typeof streamTailorRun>[0],
  signal: AbortSignal = new AbortController().signal,
): Promise<TailorEvent[]> {
  const events: TailorEvent[] = [];
  await streamTailorRun(req, (e) => events.push(e), signal);
  return events;
}

const START = { kind: "start", resumeId: "r1", jobDescription: "jd" } as const;

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  refreshMock.mockReset();
  useAuthStore.setState({ accessToken: "tok1" });
});

afterEach(() => {
  vi.unstubAllGlobals();
  useAuthStore.setState({ accessToken: null });
});

describe("streamTailorRun", () => {
  it("sends the start request with the bearer token", async () => {
    fetchMock.mockResolvedValue(sseResponse([frame("result", { result: null, result_resume_id: null })]));
    await collect(START);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/ai/tailor-runs");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    expect(init.headers.Authorization).toBe("Bearer tok1");
    expect(JSON.parse(init.body)).toEqual({ resume_id: "r1", job_description: "jd" });
  });

  it("targets the answers and continue endpoints", async () => {
    fetchMock.mockImplementation(() => Promise.resolve(sseResponse([])));
    await collect({ kind: "answers", runId: "abc", answers: [] });
    await collect({ kind: "continue", runId: "abc" });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/ai/tailor-runs/abc/answers");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ answers: [] });
    expect(fetchMock.mock.calls[1][0]).toBe("/api/ai/tailor-runs/abc/continue");
    expect(fetchMock.mock.calls[1][1].body).toBeUndefined();
  });

  it("parses events split across chunks", async () => {
    const full = frame("run", { run_id: "r9" }) + frame("step", { step: "match", summary: "Matched" });
    const cut = full.indexOf("r9") + 1;
    fetchMock.mockResolvedValue(
      sseResponse([full.slice(0, cut), full.slice(cut, cut + 20), full.slice(cut + 20), frame("questions", { questions: [] })]),
    );
    const events = await collect(START);
    expect(events).toEqual([
      { type: "run", runId: "r9" },
      { type: "step", step: "match", summary: "Matched" },
      { type: "questions", questions: [] },
    ]);
  });

  it("handles CRLF line endings and result events", async () => {
    const crlf = frame("result", { result: null, result_resume_id: "x1" }).replace(/\n/g, "\r\n");
    fetchMock.mockResolvedValue(sseResponse([crlf]));
    expect(await collect(START)).toEqual([{ type: "result", result: null, resultResumeId: "x1" }]);
  });

  it("ignores heartbeats, unknown events, and malformed data", async () => {
    fetchMock.mockResolvedValue(
      sseResponse([
        ": heartbeat\n\n",
        frame("mystery", { a: 1 }),
        "event: step\ndata: {not json\n\n",
        frame("error", { code: "boom", detail: "Bad" }),
      ]),
    );
    expect(await collect(START)).toEqual([{ type: "error", code: "boom", detail: "Bad" }]);
  });

  it("emits dropped once when the body ends without a terminal event", async () => {
    fetchMock.mockResolvedValue(sseResponse([frame("run", { run_id: "r1" })]));
    expect(await collect(START)).toEqual([{ type: "run", runId: "r1" }, { type: "dropped" }]);
  });

  it("emits dropped when the read fails mid-stream", async () => {
    let sent = false;
    const body = new ReadableStream<Uint8Array>({
      pull(c) {
        if (sent) return c.error(new TypeError("network"));
        sent = true;
        c.enqueue(enc.encode(frame("run", { run_id: "r1" })));
      },
    });
    fetchMock.mockResolvedValue(new Response(body, { status: 200 }));
    expect(await collect(START)).toEqual([{ type: "run", runId: "r1" }, { type: "dropped" }]);
  });

  it("refreshes once on 401 and retries with the new token", async () => {
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ detail: "expired" }, 401))
      .mockResolvedValueOnce(sseResponse([frame("result", { result: null, result_resume_id: null })]));
    refreshMock.mockResolvedValue({ access: "tok2" });
    const events = await collect(START);
    expect(refreshMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe("Bearer tok2");
    expect(events).toEqual([{ type: "result", result: null, resultResumeId: null }]);
  });

  it("emits session_ended when the refresh ends the session", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "Your demo ended." }, 401));
    refreshMock.mockResolvedValue({ error: new Error("401"), ended: true });
    const events = await collect(START);
    expect(events).toEqual([{ type: "error", code: "session_ended", detail: "Your demo ended." }]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("falls back to the default session_ended copy when the 401 has no detail", async () => {
    fetchMock.mockResolvedValue(new Response("nope", { status: 401 }));
    refreshMock.mockResolvedValue({ error: new Error("401"), ended: true });
    expect(await collect(START)).toEqual([
      { type: "error", code: "session_ended", detail: "Your session ended. Sign in again." },
    ]);
  });

  it("emits the fallback error when the refresh fails without ending the session", async () => {
    fetchMock.mockResolvedValue(jsonResponse({}, 401));
    refreshMock.mockResolvedValue({ error: new Error("503"), ended: false });
    const [e] = await collect(START);
    expect(e).toMatchObject({ type: "error", detail: expect.stringContaining("Something went wrong with the AI") });
  });

  it("does not refresh a 401 when there is no session", async () => {
    useAuthStore.setState({ accessToken: null });
    fetchMock.mockResolvedValue(jsonResponse({ detail: "Please sign in.", code: "session_ended" }, 401));
    const events = await collect(START);
    expect(refreshMock).not.toHaveBeenCalled();
    expect(events).toEqual([{ type: "error", code: "session_ended", detail: "Please sign in." }]);
  });

  it("does not retry a second 401 after refreshing", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "no" }, 401));
    refreshMock.mockResolvedValue({ access: "tok2" });
    const events = await collect(START);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ type: "error" });
  });

  it("turns a refusal body into an error event with retryAfter", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ code: "tailor_busy", detail: "Busy" }, 503, { "Retry-After": "7" }));
    expect(await collect(START)).toEqual([{ type: "error", code: "tailor_busy", detail: "Busy", retryAfter: 7 }]);
  });

  it("turns a 429 refusal with a code into an error event", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ code: "budget", detail: "Out of budget" }, 429));
    expect(await collect(START)).toEqual([{ type: "error", code: "budget", detail: "Out of budget" }]);
  });

  it("maps a count-limit 429 to ai_limit and syncs usage", async () => {
    const usage = { daily_used: 10, daily_limit: 10 };
    const setUser = vi.fn();
    useAuthStore.setState({ user: { id: 1 } as never, setUser } as never);
    fetchMock.mockResolvedValue(jsonResponse({ detail: "Daily limit", scope: "daily", ai_usage: usage }, 429));
    expect(await collect(START)).toEqual([{ type: "error", code: "ai_limit", detail: "Daily limit" }]);
    expect(setUser).toHaveBeenCalledWith(expect.objectContaining({ ai_usage: usage }));
  });

  const SAVED =
    "You already answered these questions, and those answers are in your experience bank. Continue picks up with them.";
  it.each([
    ["a plain string", { answers: SAVED }, SAVED],
    ["a list", { answers: ["Each question can be answered once."] }, "Each question can be answered once."],
    ["a nested item", { answers: [{}, { text: ["Ensure this field has no more than 500 characters."] }] }, "Ensure this field has no more than 500 characters."],
  ])("turns an answers field error (%s) into invalid_answers with its first message", async (_shape, body, detail) => {
    fetchMock.mockResolvedValue(jsonResponse(body, 400));
    expect(await collect({ kind: "answers", runId: "abc", answers: [] })).toEqual([
      { type: "error", code: "invalid_answers", detail },
    ]);
  });

  it("keeps the fallback for a field error on a request that isn't answers", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ job_description: ["This field may not be blank."] }, 400));
    const [e] = await collect(START);
    expect(e).toMatchObject({ type: "error", code: "http_400", detail: expect.stringContaining("Something went wrong") });
  });

  it("turns a non-JSON error body into an http_<status> error", async () => {
    fetchMock.mockResolvedValue(new Response("<html>bad</html>", { status: 502 }));
    const [e] = await collect(START);
    expect(e).toMatchObject({ type: "error", code: "http_502", detail: expect.stringContaining("Something went wrong") });
  });

  it("uses the timeout copy for a 504", async () => {
    fetchMock.mockResolvedValue(new Response("gateway", { status: 504 }));
    const [e] = await collect(START);
    expect(e).toMatchObject({ code: "http_504", detail: expect.stringContaining("took too long") });
  });

  it("turns a network failure into a network error", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const [e] = await collect(START);
    expect(e).toMatchObject({ type: "error", code: "network" });
  });

  it("stops quietly when aborted before the response", async () => {
    const ac = new AbortController();
    fetchMock.mockImplementation(() => {
      ac.abort();
      return Promise.reject(new DOMException("Aborted", "AbortError"));
    });
    expect(await collect(START, ac.signal)).toEqual([]);
  });

  it("stops reading when aborted mid-stream and emits nothing more", async () => {
    const ac = new AbortController();
    let ctrl!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        ctrl = c;
        c.enqueue(enc.encode(frame("run", { run_id: "r1" })));
      },
    });
    fetchMock.mockResolvedValue(new Response(body, { status: 200 }));
    const events: TailorEvent[] = [];
    const done = streamTailorRun(START, (e) => {
      events.push(e);
      if (e.type === "run") {
        ac.abort();
        ctrl.error(new DOMException("Aborted", "AbortError"));
      }
    }, ac.signal);
    await done;
    expect(events).toEqual([{ type: "run", runId: "r1" }]);
  });

  it("handles a CRLF split between chunks right after the carriage return", async () => {
    const full = frame("step", { step: "a", summary: "b" }).replace(/\n/g, "\r\n") + frame("questions", { questions: [] });
    const cut = full.indexOf("\r\n\r\n") + 3; // after the second "\r" of the blank line
    fetchMock.mockResolvedValue(sseResponse([full.slice(0, cut), full.slice(cut)]));
    expect(await collect(START)).toEqual([
      { type: "step", step: "a", summary: "b" },
      { type: "questions", questions: [] },
    ]);
  });

  it("rejects when onEvent throws, without a dropped event", async () => {
    fetchMock.mockResolvedValue(sseResponse([frame("run", { run_id: "r1" })]));
    const seen: TailorEvent[] = [];
    await expect(
      streamTailorRun(START, (e) => {
        seen.push(e);
        throw new Error("callback bug");
      }, new AbortController().signal),
    ).rejects.toThrow("callback bug");
    expect(seen).toEqual([{ type: "run", runId: "r1" }]);
  });

  it("cancels and releases the body when onEvent throws", async () => {
    const cancel = vi.fn();
    // A stream that stays open after its first frame: only a cancel ends it.
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(enc.encode(frame("run", { run_id: "r1" })));
      },
      cancel,
    });
    fetchMock.mockResolvedValue(new Response(body, { status: 200 }));
    await expect(
      streamTailorRun(START, () => {
        throw new Error("callback bug");
      }, new AbortController().signal),
    ).rejects.toThrow("callback bug");
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(body.locked).toBe(false);
  });

  it("releases the body after a read fails mid-stream", async () => {
    let fail: (e: Error) => void = () => {};
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(enc.encode(frame("run", { run_id: "r1" })));
        fail = (e) => controller.error(e);
      },
    });
    fetchMock.mockResolvedValue(new Response(body, { status: 200 }));
    const events: TailorEvent[] = [];
    await streamTailorRun(START, (e) => {
      events.push(e);
      if (e.type === "run") queueMicrotask(() => fail(new Error("reset")));
    }, new AbortController().signal);
    expect(events).toEqual([{ type: "run", runId: "r1" }, { type: "dropped" }]);
    expect(body.locked).toBe(false);
  });

  it("dispatches no more blocks from the same chunk after an abort", async () => {
    const ac = new AbortController();
    fetchMock.mockResolvedValue(sseResponse([frame("run", { run_id: "r1" }) + frame("step", { step: "a", summary: "b" })]));
    const events: TailorEvent[] = [];
    await streamTailorRun(START, (e) => {
      events.push(e);
      ac.abort();
    }, ac.signal);
    expect(events).toEqual([{ type: "run", runId: "r1" }]);
  });
});
