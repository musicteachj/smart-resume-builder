import type {
  TailorAnswer,
  TailorQuestion,
  TailorQuestionsEventData,
  TailorResult,
  TailorResultEventData,
  TailorRunEventData,
  TailorStepEventData,
  TailorUsageLimit,
} from "@/api/generated/model";
import { refreshAccessTokenOnce } from "@/api/interceptors";
import { FALLBACK, TIMEOUT_MESSAGE } from "@/features/ai/aiError";
import { applyAiUsage } from "@/features/ai/aiUsage";
import { useAuthStore } from "@/stores/auth";

export type TailorEvent =
  | { type: "run"; runId: string }
  | { type: "step"; step: string; summary: string }
  | { type: "questions"; questions: TailorQuestion[] }
  | { type: "result"; result: TailorResult | null; resultResumeId: string | null }
  | { type: "error"; code: string; detail: string; retryAfter?: number }
  /** The stream ended (or the connection broke) before a questions, result, or error event. */
  | { type: "dropped" };

export type TailorRunRequest =
  | { kind: "start"; resumeId: string; jobDescription: string }
  | { kind: "answers"; runId: string; answers: TailorAnswer[] }
  | { kind: "continue"; runId: string };

const SESSION_ENDED = "Your session ended. Sign in again.";

function endpoint(req: TailorRunRequest): { url: string; body?: unknown } {
  switch (req.kind) {
    case "start":
      return { url: "/api/ai/tailor-runs", body: { resume_id: req.resumeId, job_description: req.jobDescription } };
    case "answers":
      return { url: `/api/ai/tailor-runs/${encodeURIComponent(req.runId)}/answers`, body: { answers: req.answers } };
    case "continue":
      return { url: `/api/ai/tailor-runs/${encodeURIComponent(req.runId)}/continue` };
  }
}

const isAbort = (err: unknown) => (err as { name?: string } | null)?.name === "AbortError";

function post(req: TailorRunRequest, token: string | null, signal: AbortSignal): Promise<Response> {
  const { url, body } = endpoint(req);
  const headers: Record<string, string> = { Accept: "text/event-stream" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  return fetch(url, {
    method: "POST",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "include",
    signal,
  });
}

/** Map one SSE event (name plus parsed JSON data) to a client event, or null to ignore it. */
function toEvent(name: string, data: unknown): TailorEvent | null {
  if (typeof data !== "object" || data === null) return null;
  switch (name) {
    case "run":
      return { type: "run", runId: (data as TailorRunEventData).run_id };
    case "step": {
      const d = data as TailorStepEventData;
      return { type: "step", step: d.step, summary: d.summary };
    }
    case "questions":
      return { type: "questions", questions: (data as TailorQuestionsEventData).questions };
    case "result": {
      const d = data as TailorResultEventData;
      return { type: "result", result: d.result, resultResumeId: d.result_resume_id };
    }
    case "error": {
      const d = data as { code: string; detail: string };
      return { type: "error", code: d.code, detail: d.detail };
    }
    default:
      return null;
  }
}

function parseBlock(block: string): TailorEvent | null {
  let name = "";
  const dataLines: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith(":")) continue;
    if (line.startsWith("event:")) name = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
  }
  if (!name || dataLines.length === 0) return null;
  try {
    return toEvent(name, JSON.parse(dataLines.join("\n")));
  } catch {
    return null;
  }
}

/** The first message in a DRF field-error body or value: a string, a list of them, or nested per-item errors. */
function firstMessage(value: unknown): string | null {
  if (typeof value === "string") return value.trim() || null;
  const values = Array.isArray(value) ? value : value && typeof value === "object" ? Object.values(value) : [];
  for (const v of values) {
    const message = firstMessage(v);
    if (message) return message;
  }
  return null;
}

/** A non-2xx response before the stream opened, as an error event. */
async function errorEvent(res: Response, req: TailorRunRequest): Promise<TailorEvent> {
  type Body = { code?: string; detail?: string; ai_usage?: TailorUsageLimit["ai_usage"]; answers?: unknown };
  const body: Body | null = await res.json().catch(() => null);
  if (body && typeof body === "object") {
    if (res.status === 429 && !body.code && body.ai_usage) {
      applyAiUsage(body.ai_usage);
      return { type: "error", code: "ai_limit", detail: body.detail ?? FALLBACK };
    }
    if (body.detail) {
      const event: TailorEvent = { type: "error", code: body.code ?? `http_${res.status}`, detail: body.detail };
      const retryAfter = Number(res.headers.get("Retry-After"));
      if (res.headers.get("Retry-After") && Number.isFinite(retryAfter)) event.retryAfter = retryAfter;
      return event;
    }
    // Answers the server won't take (already answered differently, an unknown question) come as field errors with
    // no `detail`: say what the server said, under a code the page knows.
    const message = req.kind === "answers" && res.status === 400 ? (firstMessage(body.answers) ?? firstMessage(body)) : null;
    if (message) return { type: "error", code: "invalid_answers", detail: message };
  }
  return { type: "error", code: `http_${res.status}`, detail: res.status === 504 ? TIMEOUT_MESSAGE : FALLBACK };
}

/** The server's own `detail` from a JSON error body, if it has one. */
async function serverDetail(res: Response): Promise<string | null> {
  const body: { detail?: unknown } | null = await res.json().catch(() => null);
  return typeof body?.detail === "string" && body.detail ? body.detail : null;
}

/** Open the request, refreshing once on a 401. Returns a response to read, or an error to report. */
async function open(
  req: TailorRunRequest,
  signal: AbortSignal,
): Promise<{ res: Response } | { event: TailorEvent } | null> {
  try {
    let res = await post(req, useAuthStore.getState().accessToken, signal);

    if (res.status === 401 && useAuthStore.getState().accessToken !== null) {
      const firstDetail = await serverDetail(res);
      const refreshed = await refreshAccessTokenOnce();
      if ("access" in refreshed) {
        res = await post(req, refreshed.access, signal);
      } else if (refreshed.ended) {
        return { event: { type: "error", code: "session_ended", detail: firstDetail ?? SESSION_ENDED } };
      } else {
        return { event: { type: "error", code: "refresh_failed", detail: FALLBACK } };
      }
    }

    if (!res.ok || !res.body) return { event: await errorEvent(res, req) };
    return { res };
  } catch (err) {
    if (isAbort(err) || signal.aborted) return null;
    return { event: { type: "error", code: "network", detail: FALLBACK } };
  }
}

/**
 * Run one tailoring request and report its server-sent events. Resolves when the stream ends; HTTP
 * and stream failures arrive as `error` or `dropped` events, and an abort ends it quietly.
 * An exception thrown by `onEvent` is not a stream problem: it rejects the returned promise.
 */
export async function streamTailorRun(
  req: TailorRunRequest,
  onEvent: (event: TailorEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const opened = await open(req, signal);
  if (!opened) return;
  if ("event" in opened) {
    onEvent(opened.event);
    return;
  }

  const reader = opened.res.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let terminal = false;
  try {
    for (;;) {
      let chunk: ReadableStreamReadResult<Uint8Array>;
      try {
        chunk = await reader.read();
      } catch {
        break; // an abort or a broken connection: `dropped` below unless aborted
      }
      if (chunk.done) break;
      // Normalize after joining, and keep a trailing "\r" back: its "\n" may open the next chunk.
      buffer = (buffer + decoder.decode(chunk.value, { stream: true })).replace(/\r\n|\r(?!$)/g, "\n");
      let end: number;
      while ((end = buffer.indexOf("\n\n")) !== -1) {
        if (signal.aborted) return;
        const event = parseBlock(buffer.slice(0, end));
        buffer = buffer.slice(end + 2);
        if (!event) continue;
        if (event.type === "questions" || event.type === "result" || event.type === "error") terminal = true;
        onEvent(event);
      }
    }
  } finally {
    // However the reading ends (the stream finished, an abort, a broken connection, or an onEvent throw), stop the
    // body and let go of it, so an unread response doesn't hold the connection open.
    reader.cancel().catch(() => {});
    try {
      reader.releaseLock();
    } catch {
      // Already released, or the stream is gone: nothing left to free.
    }
  }
  if (signal.aborted) return;
  if (!terminal) onEvent({ type: "dropped" });
}
