import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AxiosError } from "axios";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useAuthStore } from "@/stores/auth";

import { ImportResumeModal } from "./ImportResumeModal";

const navigate = vi.fn();
vi.mock("react-router-dom", () => ({ useNavigate: () => navigate }));

const parseMutate = vi.fn();
const createMutate = vi.fn();
vi.mock("@/api/generated/ai/ai", () => ({
  useParseResume: () => ({ mutateAsync: parseMutate, isPending: false }),
}));
vi.mock("@/api/generated/resumes/resumes", () => ({
  useCreateResume: () => ({ mutateAsync: createMutate, isPending: false }),
}));

const parsed = {
  personalInfo: { name: "Maya Chen" },
  summary: "",
  workExperience: [],
  education: [],
  skills: [],
  projects: [],
};

describe("ImportResumeModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.setState({ user: null, accessToken: null, status: "loading" });
  });

  it("asks a guest not to upload a real resume", () => {
    useAuthStore.setState({ status: "authenticated", user: { name: "Demo guest", is_guest: true } as never });
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    expect(screen.getByRole("status")).toHaveTextContent("Please don't upload a real resume.");
  });

  it("doesn't show the guest notice to an account", () => {
    useAuthStore.setState({ status: "authenticated", user: { name: "Maya Chen", is_guest: false } as never });
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    expect(screen.queryByText("Please don't upload a real resume.")).not.toBeInTheDocument();
  });

  it("labels the paste box visibly and uses the shared file control", () => {
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    expect(screen.getByText("Paste resume text").tagName).toBe("LABEL");
    expect(screen.getByLabelText("Paste resume text").tagName).toBe("TEXTAREA");
    expect(screen.getByLabelText("Upload resume file").closest("label")).toHaveTextContent("Choose file");
  });

  it("parses pasted text, shows the review, and creates on confirm", async () => {
    parseMutate.mockResolvedValue({ content: parsed, ai_usage: { calls_today: 1, daily_limit: 10 } });
    createMutate.mockResolvedValue({ id: "new-id" });
    render(<ImportResumeModal open onOpenChange={() => {}} />);

    fireEvent.change(screen.getByLabelText(/paste/i), { target: { value: "Maya Chen\nSenior Product Designer" } });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));

    await screen.findByRole("button", { name: /open in editor/i });
    fireEvent.click(screen.getByRole("button", { name: /open in editor/i }));
    await waitFor(() => expect(createMutate).toHaveBeenCalled());
    expect(navigate).toHaveBeenCalledWith("/resumes/new-id");
  });

  it("shows the server's reason when creating the imported resume fails (a guest at a cap)", async () => {
    parseMutate.mockResolvedValue({ content: parsed, ai_usage: { calls_today: 1, daily_limit: 10 } });
    const capped = new AxiosError("Request failed with status code 403", "ERR_BAD_REQUEST");
    capped.response = { status: 403, data: { detail: "This demo holds up to 20 resumes." } } as AxiosError["response"];
    createMutate.mockRejectedValue(capped);
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    fireEvent.change(screen.getByLabelText(/paste/i), { target: { value: "Maya Chen\nSenior Product Designer" } });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));
    fireEvent.click(await screen.findByRole("button", { name: /open in editor/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This demo holds up to 20 resumes.");
    expect(navigate).not.toHaveBeenCalled();
    // The parsed resume stays, so the visitor can try again.
    expect(screen.getByRole("button", { name: /open in editor/i })).toBeInTheDocument();
  });

  it("falls back to a retry hint when creating fails without a reason", async () => {
    parseMutate.mockResolvedValue({ content: parsed, ai_usage: { calls_today: 1, daily_limit: 10 } });
    createMutate.mockRejectedValue(new AxiosError("Network Error", "ERR_NETWORK"));
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    fireEvent.change(screen.getByLabelText(/paste/i), { target: { value: "Maya Chen\nSenior Product Designer" } });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));
    fireEvent.click(await screen.findByRole("button", { name: /open in editor/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent("We couldn't create the resume. Please try again.");
  });

  it("shows an error and stays on input when parsing fails", async () => {
    parseMutate.mockRejectedValue({ response: { status: 502, data: { detail: "AI down" } } });
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    fireEvent.change(screen.getByLabelText(/paste/i), {
      target: { value: "some resume text long enough to clear the minimum length" },
    });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /open in editor/i })).not.toBeInTheDocument();
  });

  it("shows why a file couldn't be read instead of the generic AI error", async () => {
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    const notes = new File(["Maya Chen, Senior Product Designer"], "notes.txt", { type: "text/plain" });
    fireEvent.change(screen.getByLabelText("Upload resume file"), { target: { files: [notes] } });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/unsupported file type/i);
    expect(parseMutate).not.toHaveBeenCalled();
  });

  it("drops a chosen file once the visitor types or pastes, and parses the text instead", async () => {
    parseMutate.mockResolvedValue({ content: parsed, ai_usage: { calls_today: 1, daily_limit: 10 } });
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    const notes = new File(["Maya Chen, Senior Product Designer"], "notes.txt", { type: "text/plain" });
    fireEvent.change(screen.getByLabelText("Upload resume file"), { target: { files: [notes] } });
    expect(screen.getByLabelText("Upload resume file").closest("label")).toHaveTextContent("notes.txt");
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/unsupported file type/i);

    // A few characters: the file is gone, so the button waits for enough text, and the file's error goes with it.
    fireEvent.change(screen.getByLabelText(/paste/i), { target: { value: "Maya" } });
    expect(screen.getByLabelText("Upload resume file").closest("label")).not.toHaveTextContent("notes.txt");
    expect(screen.getByLabelText("Upload resume file").closest("label")).toHaveTextContent("PDF or DOCX");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /parse/i })).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/paste/i), { target: { value: "Maya Chen\nSenior Product Designer" } });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));
    await screen.findByRole("button", { name: /open in editor/i });
    expect(parseMutate).toHaveBeenCalledWith({ data: { text: "Maya Chen\nSenior Product Designer" } });
  });

  it("locks the paste box while a parse is in flight, so the file it is reading stays chosen", async () => {
    let finish: (v: unknown) => void = () => {};
    parseMutate.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    fireEvent.change(screen.getByLabelText(/paste/i), { target: { value: "Maya Chen\nSenior Product Designer" } });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));
    await screen.findByText(/parsing with ai/i);
    expect(screen.getByLabelText(/paste/i)).toBeDisabled();

    finish({ content: parsed, ai_usage: { calls_today: 1, daily_limit: 10 } });
    await screen.findByRole("button", { name: /open in editor/i });
  });

  it("still shows the server's message when the AI call itself fails", async () => {
    const aiDown = new AxiosError("Request failed with status code 502", "ERR_BAD_RESPONSE");
    aiDown.response = { status: 502, data: { detail: "AI down" } } as AxiosError["response"];
    parseMutate.mockRejectedValue(aiDown);
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    fireEvent.change(screen.getByLabelText(/paste/i), {
      target: { value: "some resume text long enough to clear the minimum length" },
    });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent("AI down");
  });

  it("asks before Start over discards the parsed resume", async () => {
    parseMutate.mockResolvedValue({ content: parsed, ai_usage: { calls_today: 1, daily_limit: 10 } });
    render(<ImportResumeModal open onOpenChange={() => {}} />);
    fireEvent.change(screen.getByLabelText(/paste/i), { target: { value: "Maya Chen\nSenior Product Designer" } });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));
    await screen.findByRole("button", { name: /open in editor/i });

    fireEvent.click(screen.getByRole("button", { name: /start over/i }));
    expect(await screen.findByText(/discard imported resume/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /open in editor/i })).not.toBeInTheDocument(),
    );
  });

  it("ignores a parse that finishes after the user discarded it", async () => {
    let finish: (v: unknown) => void = () => {};
    parseMutate.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    const onOpenChange = vi.fn();
    render(<ImportResumeModal open onOpenChange={onOpenChange} />);
    fireEvent.change(screen.getByLabelText(/paste/i), { target: { value: "Maya Chen\nSenior Product Designer" } });
    fireEvent.click(screen.getByRole("button", { name: /parse/i }));
    await screen.findByText(/parsing with ai/i);

    // Closing mid-parse asks first; discarding resets the modal.
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(await screen.findByRole("button", { name: "Discard" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);

    finish({ content: parsed, ai_usage: { calls_today: 1, daily_limit: 10 } });
    await waitFor(() => expect(screen.queryByText(/parsing with ai/i)).not.toBeInTheDocument());
    expect(screen.queryByRole("button", { name: /open in editor/i })).not.toBeInTheDocument();
  });
});
