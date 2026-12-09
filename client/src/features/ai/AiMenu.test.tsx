import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { EditorSessionProvider, type EditorSession } from "@/features/editor/EditorSession";
import { useAuthStore } from "@/stores/auth";

// The modals open only on demand; the menu itself is under test.
vi.mock("./AtsHealthModal", () => ({ AtsHealthModal: () => null }));
vi.mock("./CoverLettersModal", () => ({ CoverLettersModal: () => null }));
vi.mock("./GenerateSummaryModal", () => ({ GenerateSummaryModal: () => null }));

import { AiMenu } from "./AiMenu";

const usage = { calls_today: 3, daily_limit: 10, calls_this_month: 3, monthly_limit: 50 };

function renderMenu(session: EditorSession | null = null) {
  const wrap = (children: ReactNode) =>
    session ? <EditorSessionProvider value={session}>{children}</EditorSessionProvider> : children;
  render(
    <MemoryRouter initialEntries={["/resumes/res-1"]}>
      <Routes>
        <Route path="/resumes/:id" element={wrap(<AiMenu />)} />
        <Route path="/resumes/:id/tailor" element={<p>Tailoring page</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("AiMenu", () => {
  beforeEach(() => useAuthStore.setState({ user: null, accessToken: null, status: "loading" }));

  it("shows today's usage to an account", async () => {
    useAuthStore.setState({ status: "authenticated", user: { is_guest: false, ai_usage: usage } as never });
    renderMenu();
    await userEvent.click(screen.getByRole("button", { name: "AI" }));
    expect(await screen.findByText("3 / 10 AI calls today")).toBeInTheDocument();
  });

  it("hides the usage line from a guest", async () => {
    useAuthStore.setState({ status: "authenticated", user: { is_guest: true, ai_usage: usage } as never });
    renderMenu();
    await userEvent.click(screen.getByRole("button", { name: "AI" }));
    expect(await screen.findByRole("menuitem", { name: "Generate summary" })).toBeInTheDocument();
    expect(screen.queryByText(/AI calls today/)).not.toBeInTheDocument();
  });

  it("saves pending edits, then opens the tailoring page", async () => {
    let saved: (ok: boolean) => void = () => {};
    const flush = vi.fn(() => new Promise<boolean>((resolve) => (saved = resolve)));
    renderMenu({ resumeId: "res-1", flush, onRestored: vi.fn() });
    await userEvent.click(screen.getByRole("button", { name: "AI" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Tailor to job description" }));

    expect(flush).toHaveBeenCalled();
    expect(screen.queryByText("Tailoring page")).not.toBeInTheDocument();
    saved(true);
    expect(await screen.findByText("Tailoring page")).toBeInTheDocument();
  });

  it("opens the tailoring page outside an editor session too", async () => {
    renderMenu();
    await userEvent.click(screen.getByRole("button", { name: "AI" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Tailor to job description" }));
    await waitFor(() => expect(screen.getByText("Tailoring page")).toBeInTheDocument());
  });

  it("asks before tailoring when some edits couldn't be saved, and goes on when told to", async () => {
    renderMenu({ resumeId: "res-1", flush: vi.fn(async () => false), onRestored: vi.fn() });
    await userEvent.click(screen.getByRole("button", { name: "AI" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Tailor to job description" }));
    const dialog = await screen.findByRole("dialog", { name: "Some edits aren't saved yet" });
    expect(dialog).toHaveTextContent("Fix the highlighted fields to save them. Tailoring uses your last saved version.");
    expect(screen.queryByText("Tailoring page")).not.toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Tailor the saved version" }));
    expect(await screen.findByText("Tailoring page")).toBeInTheDocument();
  });

  it("stays in the editor when the visitor keeps editing", async () => {
    renderMenu({ resumeId: "res-1", flush: vi.fn(async () => false), onRestored: vi.fn() });
    await userEvent.click(screen.getByRole("button", { name: "AI" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Tailor to job description" }));
    const dialog = await screen.findByRole("dialog", { name: "Some edits aren't saved yet" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Keep editing" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.queryByText("Tailoring page")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "AI" })).toBeInTheDocument();
  });
});
