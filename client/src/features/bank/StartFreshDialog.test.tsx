import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  fill: vi.fn(),
  replace: vi.fn(),
  resumes: [] as { id: string; title: string }[],
  resumesError: false,
  refetch: vi.fn(),
}));

vi.mock("@/api/generated/bank/bank", () => ({
  getBankEntriesListQueryKey: () => ["/api/bank/entries"],
  useBankFillFromResume: () => ({ mutateAsync: mocks.fill, isPending: false }),
  useBankReplaceFromResume: () => ({ mutateAsync: mocks.replace, isPending: false }),
}));
vi.mock("@/api/generated/resumes/resumes", () => ({
  useListResumes: () => ({
    data: mocks.resumesError ? undefined : mocks.resumes,
    isLoading: false,
    isError: mocks.resumesError,
    refetch: mocks.refetch,
  }),
}));

import { StartFreshDialog } from "./StartFreshDialog";

let invalidate: ReturnType<typeof vi.spyOn>;

function renderDialog(mode: "fill" | "replace", onOpenChange = vi.fn(), defaultResumeId?: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  invalidate = vi.spyOn(client, "invalidateQueries");
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <StartFreshDialog
          open
          mode={mode}
          entryCount={mode === "fill" ? 0 : 12}
          onOpenChange={onOpenChange}
          defaultResumeId={defaultResumeId}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { dialog: screen.getByRole("dialog"), onOpenChange };
}

describe("StartFreshDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.resumesError = false;
    mocks.resumes = [
      { id: "r1", title: "Backend Engineer" },
      { id: "r2", title: "Staff Engineer" },
    ];
  });

  it("needs a resume chosen before it replaces anything", async () => {
    const { dialog } = renderDialog("replace");
    const replace = within(dialog).getByRole("button", { name: "Replace 12 entries" });
    expect(within(dialog).getByRole("radio", { name: "Backend Engineer" })).not.toBeChecked();
    await userEvent.click(replace);
    expect(mocks.replace).not.toHaveBeenCalled();
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Choose a resume.");

    await userEvent.click(within(dialog).getByRole("radio", { name: "Staff Engineer" }));
    await userEvent.click(replace);
    expect(mocks.replace).toHaveBeenCalledWith({ data: { resume_id: "r2" } });
  });

  it("preselects the resume it was opened for, and still waits for the confirm", async () => {
    const { dialog } = renderDialog("replace", vi.fn(), "r2");
    expect(within(dialog).getByRole("radio", { name: "Staff Engineer" })).toBeChecked();
    expect(mocks.replace).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Replace 12 entries" }));
    expect(mocks.replace).toHaveBeenCalledWith({ data: { resume_id: "r2" } });
  });

  it("ignores a preselected resume that isn't in the list", () => {
    const { dialog } = renderDialog("replace", vi.fn(), "gone");
    expect(within(dialog).getByRole("radio", { name: "Backend Engineer" })).not.toBeChecked();
    expect(within(dialog).getByRole("radio", { name: "Staff Engineer" })).not.toBeChecked();
  });

  it("closes once the bank is replaced", async () => {
    mocks.replace.mockResolvedValue([]);
    const { dialog, onOpenChange } = renderDialog("replace");
    await userEvent.click(within(dialog).getByRole("radio", { name: "Backend Engineer" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Replace 12 entries" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("keeps the dialog open with the server's reason when it is refused", async () => {
    const LIMIT = "This demo has reached its storage limit.";
    mocks.fill.mockRejectedValue({ isAxiosError: true, response: { status: 400, data: { code: "demo_limit", detail: LIMIT } } });
    const { dialog, onOpenChange } = renderDialog("fill");
    await userEvent.click(within(dialog).getByRole("radio", { name: "Backend Engineer" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Copy into my bank" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(LIMIT);
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
  });

  it("points to the Resumes page when there is no resume to copy", () => {
    mocks.resumes = [];
    const { dialog } = renderDialog("fill");
    expect(dialog).toHaveTextContent("You don't have a resume yet.");
    expect(within(dialog).getByRole("link", { name: "Go to your resumes" })).toHaveAttribute("href", "/dashboard");
    expect(within(dialog).queryByRole("button", { name: "Copy into my bank" })).not.toBeInTheDocument();
  });

  it("says the resumes didn't load, rather than that there are none, and offers a retry", async () => {
    mocks.resumesError = true;
    const { dialog } = renderDialog("replace");
    expect(within(dialog).getByRole("alert")).toHaveTextContent("We couldn't load your resumes.");
    expect(dialog).not.toHaveTextContent("You don't have a resume yet.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
    expect(mocks.refetch).toHaveBeenCalled();
  });

  it("keeps its own copy for a 404, not the entry copy or Django's text", async () => {
    mocks.replace.mockRejectedValue({ isAxiosError: true, response: { status: 404, data: { detail: "Not found." } } });
    const { dialog } = renderDialog("replace");
    await userEvent.click(within(dialog).getByRole("radio", { name: "Backend Engineer" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Replace 12 entries" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("We couldn't copy that resume. Please try again.");
    expect(dialog).not.toHaveTextContent("This entry was deleted");
    expect(dialog).not.toHaveTextContent("Not found.");
  });

  it("refreshes the bank after a refused fill, and keeps the dialog open with the reason", async () => {
    const LIMIT = "This demo has reached its storage limit.";
    mocks.fill.mockRejectedValue({ isAxiosError: true, response: { status: 400, data: { code: "demo_limit", detail: LIMIT } } });
    const { dialog, onOpenChange } = renderDialog("fill");
    await userEvent.click(within(dialog).getByRole("radio", { name: "Backend Engineer" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Copy into my bank" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(LIMIT);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/bank/entries"] });
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
  });

  it("refreshes the bank after a failed replace too", async () => {
    mocks.replace.mockRejectedValue(new Error("network"));
    const { dialog } = renderDialog("replace");
    await userEvent.click(within(dialog).getByRole("radio", { name: "Backend Engineer" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Replace 12 entries" }));
    expect(await within(dialog).findByRole("alert")).toBeInTheDocument();
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/bank/entries"] });
  });

  it("closes on bank_not_empty once the bank is refreshed, so the page shows the entries", async () => {
    mocks.fill.mockRejectedValue({
      isAxiosError: true,
      response: { status: 409, data: { code: "bank_not_empty", detail: "Your bank already has entries. Replace it instead." } },
    });
    const { dialog, onOpenChange } = renderDialog("fill");
    await userEvent.click(within(dialog).getByRole("radio", { name: "Backend Engineer" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Copy into my bank" }));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/bank/entries"] });
  });
});
