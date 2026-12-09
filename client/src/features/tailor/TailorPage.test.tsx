import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { BankEntry, TailorQuestion, TailorRun } from "@/api/generated/model";
import { useAuthStore } from "@/stores/auth";

import type { TailorEvent, TailorRunRequest } from "./stream";

const mocks = vi.hoisted(() => ({
  stream: vi.fn(),
  retrieve: vi.fn(),
  destroy: vi.fn(),
  replace: vi.fn(),
  bank: [] as unknown[],
  demo: { demoMode: false, sample: "" },
  extract: vi.fn(),
  /** The status a read of the tailored resume ("res-2") fails with; 0 when it loads. */
  savedStatus: 0,
  /** True while the read of the tailored resume ("res-2") is still going. */
  savedLoading: false,
}));

vi.mock("./stream", () => ({ streamTailorRun: mocks.stream }));
vi.mock("@/api/generated/ai/ai", () => ({
  tailorRunRetrieve: (id: string) => mocks.retrieve(id),
  tailorRunDestroy: (id: string) => mocks.destroy(id),
}));
vi.mock("@/api/generated/bank/bank", async () => {
  const { useQuery } = await import("@tanstack/react-query");
  return {
    getBankEntriesListQueryKey: () => ["/api/bank/entries"],
    // A real query on the real key, so an invalidate (Start fresh) refetches it as the app does.
    useBankEntriesList: () =>
      useQuery({ queryKey: ["/api/bank/entries"], queryFn: async () => mocks.bank, initialData: () => mocks.bank }),
    useBankFillFromResume: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useBankReplaceFromResume: () => ({ mutateAsync: mocks.replace, isPending: false }),
  };
});
vi.mock("@/api/generated/resumes/resumes", () => ({
  getListResumesQueryKey: () => ["/api/resumes/"],
  useGetResume: (id: string) =>
    id === "res-2" && mocks.savedLoading
      ? { data: undefined, isLoading: true, isError: false, error: null }
      : id === "res-2" && mocks.savedStatus
      ? { data: undefined, isLoading: false, isError: true, error: { isAxiosError: true, response: { status: mocks.savedStatus } } }
      : {
          data: {
            id,
            title: id === "res-1" ? "Sample resume: Riley Chen" : "Tailored: Platform Engineer",
            template: "classic",
            section_order: [],
            content: {
              personalInfo: { name: "Riley Chen" },
              summary: "",
              workExperience: [],
              education: [],
              skills: [],
              projects: [],
            },
          },
          isLoading: false,
          isError: false,
        },
  useListResumes: () => ({
    data: [
      { id: "res-0", title: "Backend draft" },
      { id: "res-1", title: "Sample resume: Riley Chen" },
    ],
    isLoading: false,
    isError: false,
  }),
}));
vi.mock("@/lib/extractFileText", () => ({ extractFileText: (file: File) => mocks.extract(file) }));
vi.mock("@/features/demo/useDemoStatus", () => ({
  useDemoStatus: () => ({
    status: { sample_job_posting: mocks.demo.sample },
    isLoading: false,
    demoMode: mocks.demo.demoMode,
  }),
}));

import { TailorPage } from "./TailorPage";
import { answersKey, runKey } from "./useTailorRun";

const SAMPLE = "Platform Engineer at Northgate Logistics. Terraform, AWS, Kubernetes.";

const bankEntry = (over: Partial<BankEntry>): BankEntry =>
  ({
    id: "role-1",
    kind: "role",
    title: "Senior Software Engineer",
    organization: "Brightwell Commerce",
    source: "resume",
    source_note: "",
    source_resume: "res-1",
    seed_key: "",
    created_at: "2026-12-06T12:00:00Z",
    updated_at: "2026-12-06T12:00:00Z",
    parent: null,
    ...over,
  }) as BankEntry;

const GAP: TailorQuestion = {
  id: "q-gap",
  kind: "gap",
  topic: "Terraform",
  entry_id: null,
  text: "This role asks for Terraform. Have you used it?",
  suggested_answer: "I wrote the Terraform modules for staging.",
};

const RESULT = {
  draft: {
    summary: "Platform engineer.",
    roles: [{ entry_id: "role-1", bullets: [{ text: "Cut release time to 6 minutes.", entry_ids: ["role-1"] }] }],
    skills: [],
  },
  removed: [],
  match_score: 82,
  findings: [],
};

const storedRun = (over: Partial<TailorRun> = {}): TailorRun => ({
  id: "run-1",
  status: "running",
  job_title: "Platform Engineer",
  job_description: SAMPLE,
  created_at: "2026-12-06T12:00:00Z",
  source_resume_id: "res-1",
  steps: [{ step: "select", summary: "Picked 12 of 22 entries", at: "2026-12-06T12:00:05Z" }],
  pending_questions: [],
  result: null,
  result_resume_id: null,
  live: false,
  ...over,
});

let emit: (e: TailorEvent) => void;

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/resumes/res-1/tailor"]}>
        <Routes>
          <Route path="/resumes/:id/tailor" element={<TailorPage />} />
          <Route path="/resumes/:id" element={<p>Editor page</p>} />
          <Route path="/bank" element={<p>Bank page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const liveRegion = () => document.querySelector('[aria-live="polite"]') as HTMLElement;
const rail = () => screen.getByRole("complementary", { name: "Tailoring steps" });

async function startRun(posting = "We need a platform engineer who knows Terraform.") {
  renderPage();
  await userEvent.type(screen.getByRole("textbox", { name: "Job posting" }), posting);
  await userEvent.click(screen.getByRole("button", { name: "Start tailoring" }));
  act(() => emit({ type: "run", runId: "run-1" }));
}

describe("TailorPage", () => {
  beforeEach(() => {
    sessionStorage.clear();
    vi.clearAllMocks();
    mocks.bank = [bankEntry({})];
    mocks.savedStatus = 0;
    mocks.savedLoading = false;
    mocks.demo = { demoMode: false, sample: SAMPLE };
    useAuthStore.setState({ status: "authenticated", user: { is_guest: false } as never });
    mocks.retrieve.mockResolvedValue(storedRun());
    mocks.destroy.mockResolvedValue(undefined);
    mocks.stream.mockImplementation((_req: TailorRunRequest, onEvent: (e: TailorEvent) => void) => {
      emit = onEvent;
      return new Promise<void>(() => {});
    });
  });

  it("names the resume in the top bar and links back to the editor", () => {
    renderPage();
    expect(screen.getByText("Sample resume: Riley Chen")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the editor" })).toHaveAttribute("href", "/resumes/res-1");
    expect(screen.getByRole("link", { name: "Experience bank" })).toHaveAttribute("href", "/bank");
    expect(screen.getByText("Uses 1 of your daily AI credits for the whole run.")).toBeInTheDocument();
  });

  it("prefills the sample posting for a demo guest", () => {
    mocks.demo = { demoMode: true, sample: SAMPLE };
    useAuthStore.setState({ status: "authenticated", user: { is_guest: true } as never });
    renderPage();
    expect(screen.getByRole("textbox", { name: "Job posting" })).toHaveValue(SAMPLE);
  });

  it("takes the demo's sample when it arrives after the page renders, unless the visitor has typed", async () => {
    mocks.demo = { demoMode: true, sample: SAMPLE };
    useAuthStore.setState({ status: "authenticated", user: { is_guest: false } as never });
    renderPage();
    const posting = screen.getByRole("textbox", { name: "Job posting" });
    expect(posting).toHaveValue("");
    act(() => useAuthStore.setState({ user: { is_guest: true } as never })); // the guest session is now known
    expect(posting).toHaveValue(SAMPLE);
    await userEvent.type(posting, " Remote.");
    expect(posting).toHaveValue(`${SAMPLE} Remote.`);
  });

  it("lets the visitor clear the posting, and keeps it cleared", async () => {
    renderPage();
    const posting = screen.getByRole("textbox", { name: "Job posting" });
    await userEvent.type(posting, "Go");
    await userEvent.clear(posting);
    expect(posting).toHaveValue("");
    await userEvent.tab();
    expect(posting).toHaveValue("");
    expect(screen.getByRole("alert")).toHaveTextContent("Paste the job posting, or choose a file.");
  });

  it("keeps the posting when a refused start returns to the start view", async () => {
    renderPage();
    await userEvent.type(screen.getByRole("textbox", { name: "Job posting" }), "A posting.");
    await userEvent.click(screen.getByRole("button", { name: "Start tailoring" }));
    act(() => emit({ type: "error", code: "ai_daily_used", detail: "Today's demo AI budget is used up." }));
    expect(screen.getByRole("textbox", { name: "Job posting" })).toHaveValue("A posting.");
  });

  it("leaves the posting empty for an account", () => {
    mocks.demo = { demoMode: false, sample: SAMPLE };
    renderPage();
    expect(screen.getByRole("textbox", { name: "Job posting" })).toHaveValue("");
  });

  it("reads a picked file into the posting and shows its name in the upload control", async () => {
    mocks.extract.mockResolvedValue("Platform Engineer at Northgate Logistics.");
    renderPage();
    const input = screen.getByLabelText("Upload a PDF or DOCX of the posting");
    expect(input).toHaveAttribute("type", "file");
    expect(input.closest("label")).toHaveTextContent("Choose filePDF or DOCX");
    await userEvent.upload(input, new File(["%PDF"], "northgate-posting.pdf", { type: "application/pdf" }));
    expect(await screen.findByRole("textbox", { name: "Job posting" })).toHaveValue("Platform Engineer at Northgate Logistics.");
    expect(input.closest("label")).toHaveTextContent("northgate-posting.pdf");
    expect(input.closest("label")).not.toHaveTextContent("PDF or DOCX");
  });

  it("clears the file's name when the user edits the posting text", async () => {
    mocks.extract.mockResolvedValue("Platform Engineer at Northgate Logistics.");
    renderPage();
    const input = screen.getByLabelText("Upload a PDF or DOCX of the posting");
    await userEvent.upload(input, new File(["%PDF"], "northgate-posting.pdf", { type: "application/pdf" }));
    expect(await screen.findByRole("textbox", { name: "Job posting" })).toHaveValue("Platform Engineer at Northgate Logistics.");
    expect(input.closest("label")).toHaveTextContent("northgate-posting.pdf");
    await userEvent.type(screen.getByRole("textbox", { name: "Job posting" }), " More.");
    expect(input.closest("label")).not.toHaveTextContent("northgate-posting.pdf");
    expect(input.closest("label")).toHaveTextContent("PDF or DOCX");
  });

  it("shows why a file couldn't be read", async () => {
    mocks.extract.mockRejectedValue(new Error("That PDF has no text. It may be a scan."));
    renderPage();
    await userEvent.upload(
      screen.getByLabelText("Upload a PDF or DOCX of the posting"),
      new File(["x"], "scan.pdf", { type: "application/pdf" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("That PDF has no text. It may be a scan.");
  });

  it("counts the posting near its 8,000 limit, and says when it's over", async () => {
    renderPage();
    const posting = screen.getByRole("textbox", { name: "Job posting" });
    await userEvent.click(posting);
    await userEvent.paste("x".repeat(7000));
    expect(screen.queryByText(/\/ 8,000/)).not.toBeInTheDocument();
    await userEvent.paste("x".repeat(1001));
    expect(screen.getByText("8,001 / 8,000")).toBeInTheDocument();
    await userEvent.tab();
    expect(screen.getByRole("alert")).toHaveTextContent("The posting is 8,001 characters. Keep it to 8,000.");
    await userEvent.click(screen.getByRole("button", { name: "Start tailoring" }));
    expect(mocks.stream).not.toHaveBeenCalled();
    expect(posting).toHaveFocus();
  });

  it("asks for a posting before it starts", async () => {
    renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Start tailoring" }));
    expect(mocks.stream).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent("Paste the job posting, or choose a file.");
    expect(screen.getByRole("textbox", { name: "Job posting" })).toHaveFocus();
  });

  it("shows steps as they arrive and announces them politely", async () => {
    await startRun();
    expect(mocks.stream).toHaveBeenCalledWith(
      { kind: "start", resumeId: "res-1", jobDescription: "We need a platform engineer who knows Terraform." },
      expect.any(Function),
      expect.any(AbortSignal),
    );
    expect(screen.getByRole("heading", { level: 1, name: "Working on it" })).toHaveFocus();

    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    expect(within(rail()).getByText("Picked 12 of 22 entries")).toBeInTheDocument();
    expect(liveRegion()).toHaveTextContent("Pick experience done: Picked 12 of 22 entries");

    act(() => emit({ type: "step", step: "find_gaps", summary: "1 gap" }));
    expect(liveRegion()).toHaveTextContent("Find gaps done: 1 gap");
  });

  it("pauses on questions, focuses them, and sends a declined answer", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() => emit({ type: "step", step: "find_gaps", summary: "1 gap" }));
    act(() => emit({ type: "questions", questions: [GAP] }));

    const heading = screen.getByRole("heading", { level: 1, name: "One question before writing" });
    expect(heading).toHaveFocus();
    expect(liveRegion()).not.toHaveTextContent("One question before writing");
    expect(within(rail()).getByText("Waiting for you")).toBeInTheDocument();
    expect(within(rail()).getByText("1 gap")).toBeInTheDocument();
    expect(screen.getByText("Continuing doesn't use another AI credit.")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("radio", { name: "No, I haven't" }));
    await userEvent.click(screen.getByRole("button", { name: "Continue tailoring" }));
    expect(mocks.stream).toHaveBeenLastCalledWith(
      { kind: "answers", runId: "run-1", answers: [{ question_id: "q-gap", has_experience: false }] },
      expect.any(Function),
      expect.any(AbortSignal),
    );
  });

  it("shows the result and opens the tailored resume", async () => {
    await startRun();
    act(() => emit({ type: "result", result: RESULT, resultResumeId: "res-2" }));
    expect(screen.getByRole("heading", { level: 1, name: "Your tailored resume" })).toHaveFocus();
    expect(liveRegion()).not.toHaveTextContent("ready");
    expect(within(rail()).getByRole("progressbar")).toHaveAccessibleName("Match with the posting 82 of 100: Strong");
    expect(screen.getByText('Saved as "Tailored: Platform Engineer".')).toBeInTheDocument();

    await userEvent.click(screen.getByRole("link", { name: "Open tailored resume" }));
    expect(screen.getByText("Editor page")).toBeInTheDocument();
  });

  it("offers Continue after a reload of a run that was still going", async () => {
    sessionStorage.setItem(runKey("res-1"), "run-1");
    renderPage();
    expect(await screen.findByText(/It dropped while finding gaps\./)).toBeInTheDocument();
    expect(within(rail()).getByText("Platform Engineer")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(mocks.stream).toHaveBeenCalledWith(
      { kind: "continue", runId: "run-1" },
      expect.any(Function),
      expect.any(AbortSignal),
    );
  });

  it("waits for a run a stream still holds, without Continue or Start over", async () => {
    sessionStorage.setItem(runKey("res-1"), "run-1");
    mocks.retrieve.mockResolvedValue(storedRun({ live: true }));
    renderPage();
    expect(await screen.findByRole("heading", { level: 1, name: "Still working on it" })).toBeInTheDocument();
    expect(
      screen.getByText("The last step is still running on our side. This page updates when it finishes."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continue" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start over" })).not.toBeInTheDocument();
    // The rail: the finished step, and the one still running.
    expect(within(rail()).getByText("Picked 12 of 22 entries")).toBeInTheDocument();
    expect(within(rail()).getByText("Comparing the posting with your bank")).toBeInTheDocument();
  });

  it("offers Continue when the stream drops", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() => emit({ type: "dropped" }));
    expect(screen.getByRole("heading", { level: 1, name: "The connection dropped" })).toHaveFocus();
    expect(within(rail()).getByText("Interrupted")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(mocks.stream).toHaveBeenLastCalledWith(
      { kind: "continue", runId: "run-1" },
      expect.any(Function),
      expect.any(AbortSignal),
    );
  });

  it("words a drop by the last finished step when the next one can't be known", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() => emit({ type: "step", step: "find_gaps", summary: "1 gap, 1 missing number" }));
    act(() => emit({ type: "dropped" }));
    expect(screen.getByText("It dropped after finding gaps.")).toBeInTheDocument();
    expect(within(rail()).queryByText("Interrupted")).not.toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Progress" })).getByText("Stopped after Find gaps")).toBeInTheDocument();
    expect(liveRegion()).not.toHaveTextContent("dropped");
  });

  it("says neutrally that a run paused mid-way stopped, and offers Continue", async () => {
    sessionStorage.setItem(runKey("res-1"), "run-1");
    mocks.retrieve.mockResolvedValue(storedRun({ status: "paused", pending_questions: [] }));
    renderPage();
    expect(
      await screen.findByText(
        "This run stopped before it finished. Continue picks up where it left off; it doesn't use another AI credit.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/connection dropped/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Continue" })).toBeInTheDocument();
  });

  it("offers Continue after a server error once the run exists", async () => {
    await startRun();
    act(() => emit({ type: "error", code: "http_502", detail: "Something went wrong with the AI." }));
    await userEvent.click(within(screen.getByRole("main")).getByRole("button", { name: "Continue" }));
    expect(mocks.stream).toHaveBeenLastCalledWith(
      { kind: "continue", runId: "run-1" },
      expect.any(Function),
      expect.any(AbortSignal),
    );
  });

  it("offers Continue, Start over, and the editor after a budget refusal mid-run, with the server's copy", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() =>
      emit({
        type: "error",
        code: "ai_daily_used",
        detail: "Today's demo AI budget is used up. Your answers are already saved in your experience bank.",
      }),
    );
    expect(screen.getByRole("heading", { level: 1, name: "This run stopped" })).toHaveFocus();
    expect(screen.getByRole("alert")).toHaveTextContent("Today's demo AI budget is used up.");
    const main = within(screen.getByRole("main"));
    expect(main.getByRole("link", { name: "Back to the editor" })).toHaveAttribute("href", "/resumes/res-1");
    expect(main.getByRole("button", { name: "Start over" })).toBeInTheDocument();
    await userEvent.click(main.getByRole("button", { name: "Continue" }));
    expect(mocks.stream).toHaveBeenLastCalledWith(
      { kind: "continue", runId: "run-1" },
      expect.any(Function),
      expect.any(AbortSignal),
    );
  });

  it("keeps a budget refusal at the start on the start view", async () => {
    renderPage();
    await userEvent.type(screen.getByRole("textbox", { name: "Job posting" }), "A posting.");
    await userEvent.click(screen.getByRole("button", { name: "Start tailoring" }));
    act(() => emit({ type: "error", code: "ai_daily_used", detail: "Today's demo AI budget is used up." }));
    expect(screen.getByRole("alert")).toHaveTextContent("Today's demo AI budget is used up.");
    expect(screen.getByRole("button", { name: "Start tailoring" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continue" })).not.toBeInTheDocument();
  });

  it("shows the server's copy on the start view when a run is too large for what's left of the allowance", async () => {
    const detail =
      "This run is larger than what's left of your demo's live AI allowance. A shorter job posting or a smaller " +
      "experience bank may fit.";
    renderPage();
    await userEvent.type(screen.getByRole("textbox", { name: "Job posting" }), "A posting.");
    await userEvent.click(screen.getByRole("button", { name: "Start tailoring" }));
    act(() => emit({ type: "error", code: "ai_run_too_large", detail }));
    expect(screen.getByRole("alert")).toHaveTextContent(detail);
    expect(screen.getByRole("textbox", { name: "Job posting" })).toHaveValue("A posting.");
    expect(screen.getByRole("button", { name: "Start tailoring" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continue" })).not.toBeInTheDocument();
  });

  it("doesn't offer Continue when the answers are refused as too large for what's left", async () => {
    const detail = "This run is larger than what's left of your demo's live AI allowance.";
    await startRun();
    act(() => emit({ type: "questions", questions: [GAP] }));
    await userEvent.click(screen.getByRole("radio", { name: "No, I haven't" }));
    await userEvent.click(screen.getByRole("button", { name: "Continue tailoring" }));
    act(() => emit({ type: "error", code: "ai_run_too_large", detail }));
    expect(screen.getByRole("heading", { level: 1, name: "This run stopped" })).toHaveFocus();
    expect(screen.getByRole("alert")).toHaveTextContent(detail);
    const main = within(screen.getByRole("main"));
    expect(main.queryByRole("button", { name: /Continue/ })).not.toBeInTheDocument();
    expect(main.getByRole("link", { name: "Back to the editor" })).toHaveClass("bg-accent");
  });

  it.each([
    ["questions_changed", "These answers don't match the questions this run is asking. Reload the run to see them."],
    ["run_not_paused", "This run isn't waiting for answers."],
    // A field error on the answers (`stream.ts`): Continue resumes with the answers already saved, or shows the
    // run's questions again.
    ["invalid_answers", "You already answered these questions, and those answers are in your experience bank. Continue picks up with them."],
  ])("offers Continue when the run refuses the answers (%s), with the server's copy", async (code, detail) => {
    await startRun();
    act(() => emit({ type: "questions", questions: [GAP] }));
    await userEvent.click(screen.getByRole("radio", { name: "No, I haven't" }));
    await userEvent.click(screen.getByRole("button", { name: "Continue tailoring" }));
    act(() => emit({ type: "error", code, detail }));
    expect(screen.getByRole("alert")).toHaveTextContent(detail);
    await userEvent.click(within(screen.getByRole("main")).getByRole("button", { name: "Continue" }));
    expect(mocks.stream).toHaveBeenLastCalledWith(
      { kind: "continue", runId: "run-1" },
      expect.any(Function),
      expect.any(AbortSignal),
    );
  });

  it("names a question's entry once a refreshed bank has it (filled when the run started)", async () => {
    mocks.bank = [];
    renderPage();
    await userEvent.type(screen.getByRole("textbox", { name: "Job posting" }), "A posting.");
    await userEvent.click(screen.getByRole("button", { name: "Start tailoring" }));
    mocks.bank = [bankEntry({})]; // the server filled the empty bank from this resume
    act(() => emit({ type: "run", runId: "run-1" }));
    act(() =>
      emit({
        type: "questions",
        questions: [{ id: "q-n", kind: "number", topic: "Speed", entry_id: "role-1", text: "How much faster?", suggested_answer: null }],
      }),
    );
    expect(await screen.findByText("From: Senior Software Engineer, Brightwell Commerce")).toBeInTheDocument();
  });

  it("says the tailored resume was deleted, and doesn't offer to open it", async () => {
    mocks.savedStatus = 404;
    await startRun();
    act(() => emit({ type: "result", result: RESULT, resultResumeId: "res-2" }));
    expect(screen.getByText("The tailored resume was deleted.")).toBeInTheDocument();
    expect(screen.queryByText(/Saved as/)).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open tailored resume" })).not.toBeInTheDocument();
  });

  it("still offers the tailored resume when reading it fails for another reason", async () => {
    mocks.savedStatus = 500;
    await startRun();
    act(() => emit({ type: "result", result: RESULT, resultResumeId: "res-2" }));
    expect(screen.getByText("Saved as a new resume.")).toBeInTheDocument();
    expect(screen.queryByText("The tailored resume was deleted.")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open tailored resume" })).toHaveAttribute("href", "/resumes/res-2");
  });

  it("offers Continue when a guest's resume cap stops the save at the end of a run", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "score", summary: "Match score 82 of 100, good enough" }));
    act(() => emit({ type: "step", step: "finish", summary: "Finished after 1 rewrite" }));
    act(() =>
      emit({ type: "error", code: "demo_limit", detail: "This demo can hold up to 3 resumes. Delete one to make room." }),
    );
    expect(screen.getByRole("alert")).toHaveTextContent("This demo can hold up to 3 resumes.");
    // Worded for both caps (resumes and storage): the server's line above says which.
    expect(screen.getByText(/Make room \(delete a resume, for example\), then press Continue to save it\./)).toBeInTheDocument();
    await userEvent.click(within(screen.getByRole("main")).getByRole("button", { name: "Continue" }));
    expect(mocks.stream).toHaveBeenLastCalledWith(
      { kind: "continue", runId: "run-1" },
      expect.any(Function),
      expect.any(AbortSignal),
    );
    // Still no room: the same refusal, and Continue stays.
    act(() => emit({ type: "error", code: "demo_limit", detail: "This demo can hold up to 3 resumes. Delete one to make room." }));
    expect(within(screen.getByRole("main")).getByRole("button", { name: "Continue" })).toBeInTheDocument();
  });

  it("doesn't offer Continue for a demo cap before the run finished", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() => emit({ type: "error", code: "demo_limit", detail: "This demo has reached its storage limit." }));
    expect(screen.getByRole("alert")).toHaveTextContent("This demo has reached its storage limit.");
    expect(screen.queryByText(/press Continue/)).not.toBeInTheDocument();
    expect(within(screen.getByRole("main")).queryByRole("button", { name: "Continue" })).not.toBeInTheDocument();
  });

  it("shows the server's copy for a terminal error, with a way back to the editor", async () => {
    await startRun();
    act(() =>
      emit({
        type: "error",
        code: "run_failed",
        detail: "This run has failed too many times to continue. Please start a new run.",
      }),
    );
    expect(screen.getByRole("alert")).toHaveTextContent("This run has failed too many times");
    expect(within(screen.getByRole("main")).getByRole("link", { name: "Back to the editor" })).toHaveAttribute(
      "href",
      "/resumes/res-1",
    );
    expect(screen.queryByRole("button", { name: "Continue" })).not.toBeInTheDocument();
  });

  it("says when to try again if the server is busy and didn't say", async () => {
    renderPage();
    await userEvent.type(screen.getByRole("textbox", { name: "Job posting" }), "A posting.");
    await userEvent.click(screen.getByRole("button", { name: "Start tailoring" }));
    act(() => emit({ type: "error", code: "tailor_busy", detail: "Tailoring is busy right now.", retryAfter: 60 }));
    expect(screen.getByRole("alert")).toHaveTextContent("Tailoring is busy right now. Try again in a minute.");
    // A refusal before the run began keeps the start view, posting and all.
    expect(screen.getByRole("textbox", { name: "Job posting" })).toHaveValue("A posting.");
  });

  it("offers to start fresh from this resume when the bank has nothing from it, after a confirm", async () => {
    mocks.bank = [bankEntry({ source_resume: "res-0" }), bankEntry({ id: "skill-1", kind: "skill", source_resume: null })];
    renderPage();
    expect(
      screen.getByText(
        "Your experience bank has nothing from this resume yet, so tailoring would only use your other entries.",
      ),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start fresh from this resume" }));
    const dialog = screen.getByRole("dialog", { name: "Start fresh from a resume?" });
    expect(within(dialog).getByRole("radio", { name: "Sample resume: Riley Chen" })).toBeChecked();
    expect(mocks.replace).not.toHaveBeenCalled();
    mocks.replace.mockImplementation(async () => {
      mocks.bank = [bankEntry({})];
      return [];
    });
    await userEvent.click(within(dialog).getByRole("button", { name: "Replace 2 entries" }));
    expect(mocks.replace).toHaveBeenCalledWith({ data: { resume_id: "res-1" } });
    // The notice (and the button that opened the dialog) is gone: focus lands on the posting, not the page.
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Job posting" })).toHaveFocus());
  });

  it("doesn't offer to start fresh when the bank has this resume, or is empty", () => {
    renderPage();
    expect(screen.queryByRole("button", { name: "Start fresh from this resume" })).not.toBeInTheDocument();
    mocks.bank = [];
    renderPage();
    expect(screen.queryByRole("button", { name: "Start fresh from this resume" })).not.toBeInTheDocument();
  });

  it("starts over after a confirm: deletes the run, clears the session, keeps the posting", async () => {
    sessionStorage.setItem(runKey("res-1"), "run-1");
    sessionStorage.setItem(answersKey("run-1"), "{}");
    mocks.retrieve.mockResolvedValue(
      storedRun({
        status: "paused",
        steps: [
          { step: "select", summary: "Picked 12 of 22 entries", at: "" },
          { step: "find_gaps", summary: "1 gap", at: "" },
        ],
        pending_questions: [GAP],
      }),
    );
    renderPage();
    await screen.findByRole("heading", { level: 1, name: "One question before writing" });

    await userEvent.click(screen.getByRole("button", { name: "Start over" }));
    const confirm = screen.getByRole("dialog", { name: "Start over?" });
    expect(confirm).toHaveTextContent("Answers you already gave stay in your experience bank.");
    expect(mocks.destroy).not.toHaveBeenCalled();
    await userEvent.click(within(confirm).getByRole("button", { name: "Start over" }));

    await waitFor(() => expect(mocks.destroy).toHaveBeenCalledWith("run-1"));
    expect(await screen.findByRole("textbox", { name: "Job posting" })).toHaveValue(SAMPLE);
    expect(sessionStorage.getItem(runKey("res-1"))).toBeNull();
    expect(sessionStorage.getItem(answersKey("run-1"))).toBeNull();
  });

  it("shows the steps on a tablet behind an All steps disclosure", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    const progress = screen.getByRole("region", { name: "Progress" });
    expect(within(progress).getByText("Step 2 of 6: Find gaps")).toBeInTheDocument();
    const toggle = within(progress).getByRole("button", { name: "All steps" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(within(progress).queryByText("Pick experience")).not.toBeInTheDocument();
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(within(progress).getByText("Pick experience")).toBeInTheDocument();
  });

  it("reads the top bar title as one phrase, with a pause before the resume's name", () => {
    renderPage();
    const banner = screen.getByRole("banner");
    expect(within(banner).getByText("Tailor to job description, Sample resume: Riley Chen")).toHaveClass("sr-only");
    // The visible line ("Tailor to job description · Sample resume: Riley Chen") is hidden from screen readers.
    expect(within(banner).getByText("Sample resume: Riley Chen").closest("[aria-hidden]")).not.toBeNull();
  });

  it("keeps the page from scrolling when the visually hidden file input takes focus", () => {
    renderPage();
    expect(screen.getByLabelText("Upload a PDF or DOCX of the posting").closest("label")).toHaveClass("relative");
  });

  it.each(["ai_visitor_used", "ai_run_too_large", "ai_off"])(
    "doesn't offer Continue when a refusal (%s) can't pass for this visitor: the editor is the primary way on",
    async (code) => {
      await startRun();
      act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
      act(() => emit({ type: "error", code, detail: "You've used this demo's live AI allowance." }));
      expect(screen.getByRole("heading", { level: 1, name: "This run stopped" })).toHaveFocus();
      expect(screen.getByRole("alert")).toHaveTextContent("You've used this demo's live AI allowance.");
      expect(
        screen.getByText("This run stopped before it finished. Answers you already gave are saved in your experience bank."),
      ).toBeInTheDocument();
      const main = within(screen.getByRole("main"));
      expect(main.queryByRole("button", { name: /Continue/ })).not.toBeInTheDocument();
      expect(main.getByRole("link", { name: "Back to the editor" })).toHaveClass("bg-accent");
      expect(main.getByRole("button", { name: "Start over" })).not.toHaveClass("bg-accent");
    },
  );

  it.each(["ai_daily_used", "ai_busy"])(
    "keeps Continue as the primary action after a refusal (%s) that passes",
    async (code) => {
      await startRun();
      act(() => emit({ type: "error", code, detail: "Today's live AI budget for the demo is used up." }));
      const main = within(screen.getByRole("main"));
      expect(main.getByRole("button", { name: "Continue" })).toHaveClass("bg-accent");
      expect(main.getByRole("link", { name: "Back to the editor" })).not.toHaveClass("bg-accent");
    },
  );

  it("shows the provider limit as a failed stop: detail, Continue, and an Interrupted rail", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() => emit({ type: "error", code: "ai_provider_limit", detail: "The AI service is at its limit." }));
    const main = within(screen.getByRole("main"));
    expect(main.getByRole("alert")).toHaveTextContent("The AI service is at its limit.");
    expect(main.getByText(/^It stopped/)).toBeInTheDocument();
    expect(main.getByRole("button", { name: "Continue" })).toBeInTheDocument();
    expect(within(rail()).getByText("Interrupted")).toBeInTheDocument();
  });

  it("keeps Continue for a restored pause, whose refusal isn't known", async () => {
    sessionStorage.setItem(runKey("res-1"), "run-1");
    mocks.retrieve.mockResolvedValue(storedRun({ status: "paused", pending_questions: [] }));
    renderPage();
    const main = within(await screen.findByRole("main"));
    expect(await main.findByRole("button", { name: "Continue" })).toHaveClass("bg-accent");
    expect(main.getByRole("link", { name: "Back to the editor" })).not.toHaveClass("bg-accent");
  });

  it("doesn't mark a step interrupted when a refusal paused the run", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() => emit({ type: "step", step: "find_gaps", summary: "No gaps found" }));
    act(() => emit({ type: "step", step: "rewrite", summary: "Wrote draft 1: 1 role, 4 bullets, 4 skills" }));
    act(() => emit({ type: "error", code: "ai_daily_used", detail: "Today's live AI budget for the demo is used up." }));
    expect(within(rail()).queryByText("Interrupted")).not.toBeInTheDocument();
    const factCheck = within(rail()).getAllByRole("listitem")[4]!;
    expect(factCheck).toHaveTextContent("Fact-check");
    expect(factCheck).toHaveTextContent("Paused");
    const progress = screen.getByRole("region", { name: "Progress" });
    expect(progress).toHaveTextContent("Step 5 of 6: Fact-check · Paused");
  });

  it("pairs the tablet bar's step with its own status after a drop, not the last step's summary", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() => emit({ type: "step", step: "find_gaps", summary: "No gaps found" }));
    act(() => emit({ type: "step", step: "rewrite", summary: "Wrote draft 1: 1 role, 4 bullets, 4 skills" }));
    act(() => emit({ type: "dropped" }));
    const progress = screen.getByRole("region", { name: "Progress" });
    expect(progress).toHaveTextContent("Step 5 of 6: Fact-check · Interrupted");
    expect(progress).not.toHaveTextContent("Wrote draft");
  });

  it("shows the same Find gaps line live and after a reload", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() => emit({ type: "step", step: "find_gaps", summary: "1 gap" }));
    act(() => emit({ type: "questions", questions: [GAP] }));
    const liveGaps = within(within(rail()).getAllByRole("listitem")[1]!);
    expect(liveGaps.getByText("Find gaps, done")).toHaveClass("sr-only");
    expect(liveGaps.getByText("1 gap")).toBeInTheDocument();

    // The same run, read back after a reload once the answers were in.
    sessionStorage.setItem(runKey("res-1"), "run-1");
    mocks.retrieve.mockResolvedValue(
      storedRun({
        steps: [
          { step: "select", summary: "Picked 12 of 22 entries", at: "" },
          { step: "find_gaps", summary: "1 gap", at: "" },
          { step: "ask", summary: "Got answers to 1 of 1 question", at: "" },
        ],
      }),
    );
    cleanup();
    renderPage();
    await screen.findByRole("heading", { level: 1, name: "The connection dropped" });
    const restoredGaps = within(within(rail()).getAllByRole("listitem")[1]!);
    expect(restoredGaps.getByText("Find gaps, done")).toHaveClass("sr-only");
    expect(restoredGaps.getByText("1 gap")).toBeInTheDocument();
  });

  it("names the posting by its first line until the run reports its title", async () => {
    mocks.retrieve.mockReturnValue(new Promise(() => {})); // the run's detail hasn't come back yet
    await startRun("\n   \n  Platform Engineer, Northgate Logistics  \nWe need Terraform.");
    expect(within(rail()).getByText("Platform Engineer, Northgate Logistics")).toBeInTheDocument();
    expect(within(rail()).getByRole("button", { name: "View the job posting" })).toBeInTheDocument();
  });

  it("cuts a long first line of the posting to fit the rail", async () => {
    mocks.retrieve.mockReturnValue(new Promise(() => {}));
    await startRun(`${"Senior platform engineer ".repeat(6)}\nMore.`);
    const line = within(rail()).getByText(/^Senior platform engineer/);
    expect(line.textContent!.length).toBeLessThanOrEqual(80);
    expect(line.textContent).toMatch(/…$/);
  });

  it("doesn't read a step's state twice when its line already says it", async () => {
    await startRun();
    act(() => emit({ type: "step", step: "select", summary: "Picked 12 of 22 entries" }));
    act(() => emit({ type: "step", step: "find_gaps", summary: "1 gap" }));
    act(() => emit({ type: "questions", questions: [GAP] }));
    const [picked, , answers, write] = within(rail()).getAllByRole("listitem");
    // The line says "Waiting for you": no hidden ", waiting for you" before it, and the label is read as is.
    expect(within(answers!).getByText("Waiting for you")).toBeInTheDocument();
    expect(within(answers!).getByText("Your answers")).not.toHaveClass("sr-only");
    expect(within(answers!).queryByText(/, waiting for you/)).not.toBeInTheDocument();
    expect(answers!.querySelector(".sr-only")).toBeNull();
    // A line that doesn't say the state gets it as one hidden phrase, no space before the comma.
    expect(within(picked!).getByText("Pick experience, done")).toHaveClass("sr-only");
    expect(within(write!).getByText("Write, not started")).toHaveClass("sr-only");
  });

  it("says nothing about where the result was saved until the saved resume has loaded", async () => {
    mocks.savedLoading = true;
    await startRun();
    act(() => emit({ type: "result", result: RESULT, resultResumeId: "res-2" }));
    expect(screen.getByRole("heading", { level: 1, name: "Your tailored resume" })).toBeInTheDocument();
    expect(screen.queryByText("Saved as a new resume.")).not.toBeInTheDocument();
    expect(screen.queryByText("The tailored resume was deleted.")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open tailored resume" })).not.toBeInTheDocument();
  });
});
