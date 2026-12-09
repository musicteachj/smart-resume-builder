import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { BankEntry } from "@/api/generated/model";

const mocks = vi.hoisted(() => ({
  list: { data: [] as unknown[], isLoading: false, isError: false },
  create: vi.fn(),
  patch: vi.fn(),
  destroy: vi.fn(),
  fill: vi.fn(),
  replace: vi.fn(),
  resumes: [] as { id: string; title: string }[],
}));

vi.mock("@/api/generated/bank/bank", () => ({
  getBankEntriesListQueryKey: () => ["/api/bank/entries"],
  useBankEntriesList: () => mocks.list,
  useBankEntriesCreate: () => ({ mutateAsync: mocks.create, isPending: false }),
  useBankEntriesPartialUpdate: () => ({ mutateAsync: mocks.patch, isPending: false }),
  useBankEntriesDestroy: () => ({ mutateAsync: mocks.destroy, isPending: false }),
  useBankFillFromResume: () => ({ mutateAsync: mocks.fill, isPending: false }),
  useBankReplaceFromResume: () => ({ mutateAsync: mocks.replace, isPending: false }),
}));
vi.mock("@/api/generated/resumes/resumes", () => ({
  useListResumes: () => ({ data: mocks.resumes, isLoading: false, isError: false }),
}));

import { BankPage } from "./BankPage";

const RILEY = { id: "r1", title: "Sample resume: Riley Chen" };
const COPIED = 'Copied from "Sample resume: Riley Chen"';
const base: Omit<BankEntry, "id" | "kind" | "title"> = {
  organization: "",
  location: "",
  start_date: "",
  end_date: "",
  bullets: [],
  tags: [],
  detail: "",
  parent: null,
  source: "resume",
  source_note: COPIED,
  source_resume: "r1",
  seed_key: "",
  created_at: "2026-12-06T12:00:00",
  updated_at: "2026-12-06T12:00:00",
};

const ENTRIES: BankEntry[] = [
  {
    ...base,
    id: "role-1",
    kind: "role",
    title: "Senior Software Engineer",
    organization: "Brightwell Commerce",
    location: "Portland, OR",
    start_date: "2021-03",
    bullets: ["Cut p95 API latency from 840 ms to 390 ms."],
  },
  { ...base, id: "proj-1", kind: "project", title: "Release Radar", detail: "Internal dashboard.", tags: ["React"] },
  { ...base, id: "skill-1", kind: "skill", title: "Python" },
  { ...base, id: "skill-2", kind: "skill", title: "Terraform", source: "answer", source_note: 'Answered 2026-12-06 for "Platform Engineer"' },
  {
    ...base,
    id: "edu-1",
    kind: "education",
    title: "B.S. Computer Science",
    organization: "University of Washington",
    end_date: "2016-06",
  },
  {
    ...base,
    id: "fact-1",
    kind: "fact",
    title: "Release time",
    detail: "Container move took release time from about 40 minutes to 6.",
    parent: "role-1",
    source: "answer",
    source_note: 'Answered 2026-12-06 for "Platform Engineer": How much faster were releases?',
  },
  {
    ...base,
    id: "fact-2",
    kind: "fact",
    title: "Terraform modules",
    detail: "Wrote Terraform modules for staging.",
    source: "answer",
    source_note: 'Answered 2026-12-06 for "Platform Engineer"',
  },
];

const bankFull = {
  isAxiosError: true,
  response: { status: 400, data: { code: "bank_full", detail: "Your bank is full (200 entries). Delete some to add more." } },
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  invalidate = vi.spyOn(client, "invalidateQueries");
  const tree = () => (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <BankPage />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const result = render(tree());
  // Render again with whatever `mocks.list` now holds (as a refetch would).
  return { ...result, rerenderPage: () => result.rerender(tree()) };
}

let invalidate: ReturnType<typeof vi.spyOn>;
const refreshedList = () => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/api/bank/entries"] });

const notFound = {
  isAxiosError: true,
  response: { status: 404, data: { detail: "No BankEntry matches the given query." } },
};
const GONE = "This entry was deleted, maybe in another tab.";

const card = (name: string) => screen.getByRole("article", { name });

async function openMenuItem(options: string, item: string) {
  await userEvent.click(screen.getByRole("button", { name: options }));
  await userEvent.click(await screen.findByRole("menuitem", { name: item }));
}

describe("BankPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.list = { data: ENTRIES, isLoading: false, isError: false };
    mocks.resumes = [RILEY];
  });

  it("renders entries grouped by kind, with where each came from", () => {
    renderPage();
    expect(screen.getByRole("heading", { level: 1, name: "Experience bank" })).toBeInTheDocument();
    expect(screen.getByText(/7 entries\. Tailoring builds each resume from these and cites them\./)).toBeInTheDocument();
    const groups = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(groups).toEqual(["Roles", "Projects", "Skills", "Education", "Facts"]);
    // Eyebrow labels are Inter (the base layer gives every h2 the display serif).
    for (const h of screen.getAllByRole("heading", { level: 2 })) expect(h).toHaveClass("font-sans");

    const role = card("Senior Software Engineer");
    expect(within(role).getByText("Brightwell Commerce · Portland, OR · Mar 2021 – Present")).toBeInTheDocument();
    expect(within(role).getByText("Cut p95 API latency from 840 ms to 390 ms.")).toBeInTheDocument();
    expect(within(role).getByText(`${COPIED} on Dec 6`)).toBeInTheDocument();
    // The attached fact sits inside its role, with its own source.
    expect(within(role).getByText("Container move took release time from about 40 minutes to 6.")).toBeInTheDocument();
    expect(within(role).getByText('Your answer, Dec 6, while tailoring for "Platform Engineer"')).toBeInTheDocument();

    // A standalone fact gets its own card in Facts; the attached one is not repeated there.
    expect(card("Terraform modules")).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "Release time" })).not.toBeInTheDocument();

    // A skill from an answer says so in its accessible name.
    expect(screen.getByRole("button", { name: "Terraform (from your answer)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Python" })).toBeInTheDocument();
  });

  it("does not repeat a fact's provenance when it matches its parent's, and shows it when it differs", () => {
    const same = { source: "resume" as const, source_note: COPIED };
    mocks.list = {
      data: [
        ENTRIES[0],
        { ...ENTRIES[5], id: "fact-same", title: "Same source", detail: "Same source fact.", ...same },
      ],
      isLoading: false,
      isError: false,
    };
    const { unmount } = renderPage();
    // The role's line shows once; the identical fact's does not repeat it.
    expect(within(card("Senior Software Engineer")).getAllByText(`${COPIED} on Dec 6`)).toHaveLength(1);
    unmount();

    mocks.list = { data: [ENTRIES[0], ENTRIES[5]], isLoading: false, isError: false };
    renderPage();
    const role = card("Senior Software Engineer");
    expect(within(role).getByText(`${COPIED} on Dec 6`)).toBeInTheDocument();
    expect(within(role).getByText('Your answer, Dec 6, while tailoring for "Platform Engineer"')).toBeInTheDocument();
  });

  it("shows a fact's line when it has the same source as its parent but a different date", () => {
    const same = { source: "resume" as const, source_note: COPIED };
    mocks.list = {
      data: [
        ENTRIES[0],
        { ...ENTRIES[5], id: "fact-later", title: "Later", detail: "Added later.", ...same, created_at: "2026-12-09T12:00:00Z" },
      ],
      isLoading: false,
      isError: false,
    };
    renderPage();
    expect(within(card("Senior Software Engineer")).getAllByText(new RegExp(`^${COPIED} on `))).toHaveLength(2);
  });

  it("says the bank is full at 200 entries and disables Add entry", () => {
    mocks.list = {
      data: Array.from({ length: 200 }, (_, i) => ({ ...base, id: `s${i}`, kind: "skill" as const, title: `Skill ${i}` })),
      isLoading: false,
      isError: false,
    };
    renderPage();
    const note = screen.getByText("Your bank is full (200 entries). Delete some to add more.");
    const add = screen.getByRole("button", { name: "Add entry" });
    expect(add).toHaveAttribute("aria-disabled", "true");
    expect(add).toHaveAccessibleDescription("Your bank is full (200 entries). Delete some to add more.");
    expect(note).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start fresh from a resume" })).toBeEnabled();
  });

  it("keeps a full bank's Add entry focusable and inert on click", async () => {
    mocks.list = {
      data: Array.from({ length: 200 }, (_, i) => ({ ...base, id: `s${i}`, kind: "skill" as const, title: `Skill ${i}` })),
      isLoading: false,
      isError: false,
    };
    renderPage();
    const add = screen.getByRole("button", { name: "Add entry" });
    add.focus();
    expect(add).toHaveFocus();
    await userEvent.click(add);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("shows no full note below 200 entries", () => {
    renderPage();
    expect(screen.queryByText(/Your bank is full/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add entry" })).toBeEnabled();
  });

  it("asks for the true count when a new entry is refused as full", async () => {
    mocks.create.mockRejectedValue(bankFull);
    renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Add entry" }));
    const dialog = await screen.findByRole("dialog", { name: "Add entry" });
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "skill");
    await userEvent.type(within(dialog).getByLabelText("Skill"), "Go");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await within(dialog).findByRole("alert");
    // The page doesn't guess from the refusal: it refetches, and says "full" only once the list reaches the cap.
    refreshedList();
    expect(await within(dialog).findByText("Your bank is full (200 entries). Delete some to add more.")).toBeInTheDocument();
  });

  it("refetches on a bank_full refusal, so a stale count can't leave Add entry off after room opens", async () => {
    mocks.create.mockRejectedValue(bankFull);
    const skill = (i: number) => ({ ...base, id: `s${i}`, kind: "skill" as const, title: `Skill ${i}` });
    const at = (n: number) => ({ data: Array.from({ length: n }, (_, i) => skill(i)), isLoading: false, isError: false });
    mocks.list = at(180); // this tab's cache is behind: another tab filled the bank
    const { rerenderPage } = renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Add entry" }));
    const dialog = await screen.findByRole("dialog", { name: "Add entry" });
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "skill");
    await userEvent.type(within(dialog).getByLabelText("Skill"), "Go");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await within(dialog).findByRole("alert");
    refreshedList(); // the refusal asked for the true count
    mocks.list = at(200);
    rerenderPage();
    expect(screen.getByRole("button", { name: "Add entry", hidden: true })).toHaveAttribute("aria-disabled", "true");
    // A delete (anywhere) brings it to 199: Add entry is on again and no one says the bank is full.
    mocks.list = at(199);
    rerenderPage();
    expect(screen.getByRole("button", { name: "Add entry", hidden: true })).toBeEnabled();
    expect(document.getElementById("bank-full-note")).toBeNull();
  });

  it("filters by kind with pressed toggle buttons", async () => {
    renderPage();
    const all = screen.getByRole("button", { name: "All 7" });
    expect(all).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "Skills 2" }));
    expect(screen.getByRole("button", { name: "Skills 2" })).toHaveAttribute("aria-pressed", "true");
    expect(all).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("heading", { level: 2, name: "Roles" })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "Skills" })).toBeInTheDocument();

    // Facts lists every fact, attached ones included, with what each is about.
    await userEvent.click(screen.getByRole("button", { name: "Facts 2" }));
    expect(within(card("Release time")).getByText("About Senior Software Engineer")).toBeInTheDocument();
  });

  it("saves an edit with PATCH, sending only the role's fields, then refreshes the list", async () => {
    mocks.patch.mockResolvedValue({});
    renderPage();
    await openMenuItem("Options for Senior Software Engineer", "Edit");
    const dialog = await screen.findByRole("dialog", { name: "Edit role" });
    expect(dialog).toHaveTextContent(`${COPIED} on Dec 6. Saving marks it as edited by you.`);
    // The bank holds your own words: no AI rewrite here.
    expect(within(dialog).queryByRole("button", { name: /improve/i })).not.toBeInTheDocument();

    const title = within(dialog).getByLabelText("Title");
    await userEvent.clear(title);
    await userEvent.type(title, "Staff Software Engineer");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(mocks.patch).toHaveBeenCalledTimes(1);
    const { id, data } = mocks.patch.mock.calls[0]![0];
    expect(id).toBe("role-1");
    expect(data).toEqual({
      kind: "role",
      title: "Staff Software Engineer",
      organization: "Brightwell Commerce",
      location: "Portland, OR",
      start_date: "2021-03",
      end_date: "",
      bullets: ["Cut p95 API latency from 840 ms to 390 ms."],
    });
    expect(await screen.findByRole("article", { name: "Senior Software Engineer" })).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    refreshedList();
  });

  it("a save to an entry deleted elsewhere refreshes the list and says so, never in Django's words", async () => {
    mocks.patch.mockRejectedValue(notFound);
    renderPage();
    await openMenuItem("Options for Release Radar", "Edit");
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(GONE);
    expect(dialog).not.toHaveTextContent("No BankEntry matches");
    expect(screen.getByRole("dialog", { name: "Edit project" })).toBeInTheDocument();
    refreshedList();
  });

  it("a 404 save on the last entry of a filtered kind keeps what was typed", async () => {
    // The refresh after the 404 drops the only project, so the Projects filter falls back to All. That must not reset
    // the open form.
    mocks.patch.mockImplementation(async () => {
      mocks.list = { ...mocks.list, data: ENTRIES.filter((e) => e.id !== "proj-1") };
      throw notFound;
    });
    const { rerenderPage } = renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Projects 1" }));
    await openMenuItem("Options for Release Radar", "Edit");
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });
    const description = within(dialog).getByLabelText("Description");
    await userEvent.clear(description);
    await userEvent.type(description, "Typed before the save");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(GONE);

    rerenderPage();
    // (The page is behind the open dialog, so hidden from the accessibility tree.)
    expect(screen.getByRole("button", { name: "All 6", hidden: true })).toHaveAttribute("aria-pressed", "true");
    const open = screen.getByRole("dialog", { name: "Edit project" });
    expect(within(open).getByLabelText("Description")).toHaveValue("Typed before the save");
    expect(within(open).getByRole("alert")).toHaveTextContent(GONE);
  });

  it("deleting an entry that is already gone counts as deleted", async () => {
    mocks.destroy.mockRejectedValue(notFound);
    renderPage();
    await openMenuItem("Options for fact: Release time", "Edit");
    const dialog = await screen.findByRole("dialog", { name: "Edit fact" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete entry" }));
    const confirm = await screen.findByRole("dialog", { name: "Delete entry?" });
    await userEvent.click(within(confirm).getByRole("button", { name: "Delete" }));
    expect(mocks.destroy).toHaveBeenCalledWith({ id: "fact-1" });
    refreshedList();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent("No BankEntry matches");
  });

  it("an edited answer still reads as your answer", () => {
    mocks.list = {
      data: ENTRIES.map((e) => (e.source === "answer" ? { ...e, source: "edited" as const, updated_at: "2026-12-07T12:00:00" } : e)),
      isLoading: false,
      isError: false,
    };
    renderPage();
    expect(screen.getByRole("button", { name: "Terraform (from your answer)" })).toBeInTheDocument();
    expect(screen.getByText(/Skills with a speech bubble came from your answers\./)).toBeInTheDocument();
    const line = within(card("Terraform modules")).getByText(/^Your answer, Dec 6, while tailoring for "Platform Engineer", edited by you/);
    expect(line.closest("p")).toHaveClass("text-foreground");
  });

  it("opens a skill's edit dialog from its chip", async () => {
    renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Terraform (from your answer)" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit skill" });
    expect(dialog).toHaveTextContent('Your answer, Dec 6, while tailoring for "Platform Engineer"');
  });

  it("asks before deleting an entry, and deletes only on confirm", async () => {
    mocks.destroy.mockResolvedValue(undefined);
    renderPage();
    await openMenuItem("Options for Senior Software Engineer", "Delete");
    const confirm = await screen.findByRole("dialog", { name: "Delete entry?" });
    // Its attached fact goes with it, and the dialog says so.
    expect(confirm).toHaveTextContent('"Senior Software Engineer" and its 1 attached fact will be permanently deleted.');
    await userEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
    expect(mocks.destroy).not.toHaveBeenCalled();

    await openMenuItem("Options for Senior Software Engineer", "Delete");
    await userEvent.click(within(await screen.findByRole("dialog", { name: "Delete entry?" })).getByRole("button", { name: "Delete" }));
    expect(mocks.destroy).toHaveBeenCalledWith({ id: "role-1" });
    refreshedList();
  });

  it("deletes from the edit dialog through the same confirmation", async () => {
    mocks.destroy.mockResolvedValue(undefined);
    renderPage();
    await openMenuItem("Options for fact: Release time", "Edit");
    const dialog = await screen.findByRole("dialog", { name: "Edit fact" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete entry" }));
    const confirm = await screen.findByRole("dialog", { name: "Delete entry?" });
    expect(mocks.destroy).not.toHaveBeenCalled();
    await userEvent.click(within(confirm).getByRole("button", { name: "Delete" }));
    expect(mocks.destroy).toHaveBeenCalledWith({ id: "fact-1" });
    refreshedList();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("start fresh asks for confirmation, then replaces the bank from the chosen resume", async () => {
    mocks.replace.mockResolvedValue([]);
    mocks.resumes = [RILEY, { id: "r2", title: "Data Engineer" }];
    renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Start fresh from a resume" }));
    const dialog = await screen.findByRole("dialog", { name: "Start fresh from a resume?" });
    expect(dialog).toHaveTextContent("deletes all 7 entries in your bank");
    expect(mocks.replace).not.toHaveBeenCalled();

    // With two resumes, none is chosen for you: nothing happens until one is.
    await userEvent.click(within(dialog).getByRole("button", { name: "Replace 7 entries" }));
    expect(mocks.replace).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("radio", { name: "Sample resume: Riley Chen" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Replace 7 entries" }));
    expect(mocks.replace).toHaveBeenCalledWith({ data: { resume_id: "r1" } });
    expect(mocks.fill).not.toHaveBeenCalled();
    refreshedList();
  });

  it("shows the friendly bank_full copy when a new entry is refused", async () => {
    mocks.create.mockRejectedValue(bankFull);
    renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Add entry" }));
    const dialog = await screen.findByRole("dialog", { name: "Add entry" });
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "skill");
    await userEvent.type(within(dialog).getByLabelText("Skill"), "Go");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(mocks.create).toHaveBeenCalledWith({ data: expect.objectContaining({ kind: "skill", title: "Go" }) });
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Your bank is full (200 entries). Delete some to add more.",
    );
  });

  it("uses its own bank_full copy when the server sends none", async () => {
    mocks.create.mockRejectedValue({ isAxiosError: true, response: { status: 400, data: { code: "bank_full" } } });
    renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Add entry" }));
    const dialog = await screen.findByRole("dialog", { name: "Add entry" });
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "skill");
    await userEvent.type(within(dialog).getByLabelText("Skill"), "Go");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Your experience bank is full. Delete an entry to make room.",
    );
  });

  it("shows the server's demo-limit copy when an edit is refused", async () => {
    const LIMIT = "This demo has reached its storage limit. Delete a resume to keep editing.";
    mocks.patch.mockRejectedValue({ isAxiosError: true, response: { status: 400, data: { code: "demo_limit", detail: LIMIT } } });
    renderPage();
    await openMenuItem("Options for Release Radar", "Edit");
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(LIMIT);
  });

  it("an empty bank offers to copy a resume in, with fill-from-resume", async () => {
    mocks.list = { data: [], isLoading: false, isError: false };
    mocks.fill.mockResolvedValue([]);
    renderPage();
    expect(screen.getByText("No entries yet")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "Fill your experience bank" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start fresh from a resume" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Copy from a resume" }));
    const dialog = await screen.findByRole("dialog", { name: "Copy from a resume" });
    // The only resume is chosen already.
    expect(within(dialog).getByRole("radio", { name: "Sample resume: Riley Chen" })).toBeChecked();
    await userEvent.click(within(dialog).getByRole("button", { name: "Copy into my bank" }));
    expect(mocks.fill).toHaveBeenCalledWith({ data: { resume_id: "r1" } });
    expect(mocks.replace).not.toHaveBeenCalled();
  });

  it("says so when the bank can't load", () => {
    mocks.list = { data: undefined as never, isLoading: false, isError: true };
    renderPage();
    expect(screen.getByRole("alert")).toHaveTextContent("We couldn't load your experience bank.");
  });

  it("can't be closed while a save is in flight", async () => {
    mocks.patch.mockReturnValue(new Promise(() => {}));
    renderPage();
    await openMenuItem("Options for Release Radar", "Edit");
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });
    await userEvent.type(within(dialog).getByLabelText("Description"), " More.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { name: "Edit project" })).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Discard your changes?" })).not.toBeInTheDocument();
  });

  it("disables Delete entry while a save is in flight, so nothing can close the form mid-save", async () => {
    let finish!: (v: unknown) => void;
    mocks.patch.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    renderPage();
    await openMenuItem("Options for Release Radar", "Edit");
    const dialog = await screen.findByRole("dialog", { name: "Edit project" });
    expect(within(dialog).getByRole("button", { name: "Delete entry" })).toBeEnabled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(within(dialog).getByRole("button", { name: "Delete entry" })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeDisabled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete entry" }));
    expect(screen.queryByRole("dialog", { name: "Delete entry?" })).not.toBeInTheDocument();
    await act(async () => finish({}));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("shows a technology listed twice without React key clashes", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    mocks.list = {
      data: ENTRIES.map((e) => (e.id === "proj-1" ? { ...e, tags: ["React", "React"] } : e)),
      isLoading: false,
      isError: false,
    };
    renderPage();
    expect(within(card("Release Radar")).getAllByText("React")).toHaveLength(2);
    expect(error.mock.calls.flat().join(" ")).not.toMatch(/same key/);
    error.mockRestore();
  });

  it("keeps showing the loaded bank when a background refresh fails, with a retry", async () => {
    const refetch = vi.fn();
    mocks.list = { data: ENTRIES, isLoading: false, isError: true, refetch } as never;
    renderPage();
    expect(card("Senior Software Engineer")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("We couldn't refresh your experience bank.");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(refetch).toHaveBeenCalled();
  });

  // The first save finds the fact's parent (the role) deleted elsewhere; the refresh drops it. Later saves succeed.
  async function saveWithDeletedParent() {
    mocks.patch.mockImplementationOnce(async () => {
      mocks.list = { ...mocks.list, data: ENTRIES.filter((e) => e.id !== "role-1").map((e) => (e.id === "fact-1" ? { ...e, parent: null } : e)) };
      throw { isAxiosError: true, response: { status: 400, data: { parent: ['Invalid pk "role-1" - object does not exist.'] } } };
    });
    mocks.patch.mockResolvedValue({});
    const { rerenderPage } = renderPage();
    await openMenuItem("Options for fact: Release time", "Edit");
    const dialog = await screen.findByRole("dialog", { name: "Edit fact" });
    expect(within(dialog).getByLabelText("Attached to")).toHaveValue("role-1");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    const parent = within(dialog).getByLabelText("Attached to");
    await waitFor(() => expect(parent).toHaveAttribute("aria-invalid", "true"));
    rerenderPage();
    return screen.getByRole("dialog", { name: "Edit fact" });
  }

  it("a fact whose entry was deleted elsewhere says so under Attached to, never in DRF's words", async () => {
    const dialog = await saveWithDeletedParent();
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "That entry was deleted. Choose another, or save it as a standalone fact.",
    );
    expect(dialog).not.toHaveTextContent("Invalid pk");
    refreshedList();
    // The select and the form agree: no entry chosen, which the select shows as a standalone fact.
    const select = within(dialog).getByLabelText<HTMLSelectElement>("Attached to");
    expect(select).toHaveValue("");
    expect(within(select).getByRole<HTMLOptionElement>("option", { name: "Nothing (a standalone fact)" }).selected).toBe(true);
    expect(within(select).queryByRole("option", { name: /Senior Software Engineer/ })).not.toBeInTheDocument();
  });

  it("after a deleted-parent error, saving as is saves a standalone fact", async () => {
    const dialog = await saveWithDeletedParent();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(mocks.patch).toHaveBeenLastCalledWith({ id: "fact-1", data: expect.objectContaining({ parent: null }) });
  });

  it("after a deleted-parent error, choosing another entry saves the fact with it", async () => {
    const dialog = await saveWithDeletedParent();
    await userEvent.selectOptions(within(dialog).getByLabelText("Attached to"), "proj-1");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(mocks.patch).toHaveBeenLastCalledWith({ id: "fact-1", data: expect.objectContaining({ parent: "proj-1" }) });
  });

  it("says nothing was copied when a fill finds the bank already has entries", async () => {
    mocks.list = { data: [], isLoading: false, isError: false };
    mocks.fill.mockImplementation(async () => {
      mocks.list = { ...mocks.list, data: ENTRIES };
      throw { isAxiosError: true, response: { status: 409, data: { code: "bank_not_empty", detail: "Your bank already has entries." } } };
    });
    renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Copy from a resume" }));
    const dialog = await screen.findByRole("dialog", { name: "Copy from a resume" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Copy into my bank" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("status")).toHaveTextContent("Your bank already has entries, so nothing was copied.");
  });

  it("the filter stays on All after its kind's last entry is deleted, even when that kind comes back", () => {
    const oneFact = ENTRIES.filter((e) => e.id !== "fact-1");
    mocks.list = { data: oneFact, isLoading: false, isError: false };
    const { rerenderPage } = renderPage();
    act(() => screen.getByRole("button", { name: "Facts 1" }).click());
    expect(screen.getByRole("button", { name: "Facts 1" })).toHaveAttribute("aria-pressed", "true");

    mocks.list = { data: oneFact.filter((e) => e.id !== "fact-2"), isLoading: false, isError: false };
    rerenderPage();
    expect(screen.getByRole("button", { name: /^All / })).toHaveAttribute("aria-pressed", "true");

    mocks.list = { data: oneFact, isLoading: false, isError: false };
    rerenderPage();
    expect(screen.getByRole("button", { name: /^All / })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Facts 1" })).toHaveAttribute("aria-pressed", "false");
  });
});
