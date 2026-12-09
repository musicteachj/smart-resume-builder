import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { BankEntry, Resume, TailorResult as Result } from "@/api/generated/model";

import { ResultSummary, TailorResult } from "./TailorResult";

const entry = (over: Partial<BankEntry>): BankEntry =>
  ({
    organization: "",
    location: "",
    start_date: "",
    end_date: "",
    detail: "",
    source: "resume",
    source_note: "",
    source_resume: "res-1",
    seed_key: "",
    created_at: "2026-12-06T12:00:00Z",
    updated_at: "2026-12-06T12:00:00Z",
    parent: null,
    ...over,
  }) as BankEntry;

const ENTRIES = [
  entry({
    id: "role-1",
    kind: "role",
    title: "Senior Software Engineer",
    organization: "Brightwell Commerce",
    start_date: "2021-03",
  }),
  entry({
    id: "fact-1",
    kind: "fact",
    title: "Release time",
    detail: "Release time went from about 40 minutes to 6.",
    parent: "role-1",
    source: "answer",
    source_note: 'Answered 2026-12-06 for "Platform Engineer"',
  }),
  entry({ id: "skill-1", kind: "skill", title: "AWS" }),
];

const RESULT: Result = {
  draft: {
    summary: "Platform engineer who ships.",
    roles: [
      {
        entry_id: "role-1",
        bullets: [
          { text: "Cut release time from about 40 minutes to 6.", entry_ids: ["role-1", "fact-1"] },
          { text: "Led a team of five engineers.", entry_ids: ["gone-1"] },
        ],
      },
    ],
    skills: [{ text: "AWS", entry_ids: ["skill-1"] }],
  },
  removed: ["Owned on-call for 30 production services."],
  match_score: 82,
  // The last fact-check's findings: the conflict asked about earlier is no longer among them.
  findings: [
    {
      claim: "Owned on-call for 30 production services.",
      problem: "untraceable",
      entry_id: null,
      question: null,
      question_id: null,
      topic: null,
    },
  ],
  fixed: [
    {
      claim: "Led a team of eight engineers.",
      question: "Which is right?",
      question_id: "c1-1",
      topic: "led a team of eight engineers.",
    },
  ],
};

const SAVED = {
  id: "res-2",
  title: "Tailored: Platform Engineer",
  template: "classic",
  section_order: [],
  content: {
    personalInfo: { name: "Riley Chen", headline: "Platform Engineer", email: "riley@example.com", location: "Portland, OR" },
    summary: "",
    workExperience: [],
    education: [{ id: "e1", school: "University of Washington", degree: "B.S.", field: "Computer Science", graduationDate: "2016-06" }],
    skills: [],
    projects: [],
  },
} as unknown as Resume;

function renderResult(result: Result = RESULT) {
  render(
    <MemoryRouter>
      <TailorResult result={result} savedResume={SAVED} entries={ENTRIES} headingRef={createRef()} />
    </MemoryRouter>,
  );
}

describe("TailorResult", () => {
  it("says where the resume was saved and previews it with the draft", () => {
    renderResult();
    expect(screen.getByText('Saved as "Tailored: Platform Engineer".')).toBeInTheDocument();
    const preview = screen.getByRole("region", { name: "Tailored resume preview" });
    expect(within(preview).getByText("Riley Chen")).toBeInTheDocument();
    expect(within(preview).getByText("Platform engineer who ships.")).toBeInTheDocument();
    expect(within(preview).getByText("Senior Software Engineer")).toBeInTheDocument();
    expect(within(preview).getByText("University of Washington")).toBeInTheDocument();
  });

  it("says nothing about where it was saved while the saved resume loads, then says it", () => {
    const view = (props: { savedResume?: Resume; savedLoading?: boolean; saved?: boolean }) => (
      <MemoryRouter>
        <TailorResult result={RESULT} savedResume={undefined} entries={ENTRIES} headingRef={createRef()} {...props} />
      </MemoryRouter>
    );
    const { rerender } = render(view({ savedLoading: true }));
    expect(screen.queryByText(/Saved as/)).not.toBeInTheDocument();
    expect(screen.queryByText("The tailored resume was deleted.")).not.toBeInTheDocument();
    // The read answered 404: it was deleted, and "Saved as a new resume." never showed.
    rerender(view({ savedLoading: false, saved: false }));
    expect(screen.getByText("The tailored resume was deleted.")).toBeInTheDocument();
    rerender(view({ savedLoading: false, savedResume: SAVED }));
    expect(screen.getByText('Saved as "Tailored: Platform Engineer".')).toBeInTheDocument();
  });

  it("numbers each source and shows it on hover", async () => {
    renderResult();
    const marker = screen.getAllByRole("button", { name: "Source 2: Release time went from about 40 minutes to 6." })[0];
    await userEvent.hover(marker);
    const pop = await screen.findByRole("dialog");
    expect(within(pop).getByText("Source 2")).toBeInTheDocument();
    expect(within(pop).getByText(/Your answer, Dec 6/)).toBeInTheDocument();
    expect(within(pop).getByRole("link", { name: "Open in experience bank" })).toHaveAttribute("href", "/bank");
    await userEvent.unhover(marker);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("keeps a hovered source open while the pointer moves onto it (WCAG 1.4.13)", async () => {
    renderResult();
    const marker = screen.getAllByRole("button", { name: /^Source 1: Senior Software Engineer/ })[0];
    await userEvent.hover(marker);
    const pop = await screen.findByRole("dialog");
    await userEvent.unhover(marker);
    await userEvent.hover(pop);
    await new Promise((r) => setTimeout(r, 250));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await userEvent.unhover(pop);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("closes a pinned source on Tab and returns focus to its marker", async () => {
    renderResult();
    const marker = screen.getAllByRole("button", { name: /^Source 1: Senior Software Engineer/ })[0];
    await userEvent.click(marker);
    const link = within(await screen.findByRole("dialog")).getByRole("link", { name: "Open in experience bank" });
    await waitFor(() => expect(link).toHaveFocus());
    await userEvent.tab();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(marker).toHaveFocus();
  });

  it("sets the preview in the resume's document font", () => {
    render(
      <MemoryRouter>
        <TailorResult
          result={RESULT}
          savedResume={{ ...SAVED, document_font: "garamond" } as Resume}
          entries={ENTRIES}
          headingRef={createRef()}
        />
      </MemoryRouter>,
    );
    const article = screen.getByRole("region", { name: "Tailored resume preview" }).querySelector("article")!;
    expect(article.style.fontFamily).toContain("Garamond");
  });

  it("shows a source on keyboard focus, and Esc closes it and returns focus to the marker", async () => {
    renderResult();
    const marker = screen.getAllByRole("button", { name: /^Source 1: Senior Software Engineer/ })[0];
    act(() => marker.focus());
    expect(await screen.findByRole("dialog")).toHaveTextContent("Senior Software Engineer");

    await userEvent.keyboard("{Enter}");
    const link = within(screen.getByRole("dialog")).getByRole("link", { name: "Open in experience bank" });
    expect(link).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(marker).toHaveFocus();
  });

  it("names a source's popover by its Source line", async () => {
    renderResult();
    await userEvent.hover(screen.getAllByRole("button", { name: /^Source 1: Senior Software Engineer/ })[0]);
    expect(await screen.findByRole("dialog", { name: "Source 1" })).toBeInTheDocument();
  });

  it("keeps a peek out of the Tab order: Tab from the last marker leaves the preview", async () => {
    renderResult();
    const markers = screen.getAllByRole("button", { name: /^Source / });
    // Reach the last marker by Tab from the one before, as a keyboard user does.
    act(() => markers[markers.length - 2].focus());
    await userEvent.tab();
    const last = markers[markers.length - 1];
    expect(last).toHaveFocus();
    // Only the focused marker's peek is open: the one it left closed at once.
    expect(await screen.findAllByRole("dialog")).toHaveLength(1);

    await userEvent.tab();
    const focused = document.activeElement!;
    expect(focused.closest("[role=dialog]")).toBeNull();
    expect(markers).not.toContain(focused);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("keeps each marker on the line of its claim's last word", () => {
    renderResult();
    const bullet = screen.getAllByRole("button", { name: /^Source 1: Senior Software Engineer/ })[0];
    const bulletEnd = bullet.parentElement!;
    expect(bulletEnd).toHaveClass("whitespace-nowrap");
    expect(bulletEnd.firstChild!.textContent).toBe("6.");
    expect(bulletEnd.closest("li")).toHaveTextContent(/^Cut release time from about 40 minutes to 6\.12$/);

    const skill = screen.getByRole("button", { name: /^Source 4: AWS/ });
    expect(skill.parentElement).toHaveClass("whitespace-nowrap");
    expect(skill.parentElement!.firstChild!.textContent).toBe("AWS");
  });

  it("lets a very long last word wrap instead of forcing it, and its markers, onto one line", () => {
    const long = "PostgreSQL/MySQL/SQLite/DynamoDB/Redis";
    const result = {
      ...RESULT,
      draft: { ...RESULT.draft, skills: [{ text: `Databases: ${long}`, entry_ids: ["skill-1"] }] },
    };
    renderResult(result);
    const marker = screen.getByRole("button", { name: /^Source \d+: AWS/ });
    expect(marker.parentElement!.querySelector(".whitespace-nowrap")).toBeNull();
    expect(marker.closest("li, p, span:not([class*=nowrap])")).toHaveTextContent(long);
  });

  it("shows one marker for an entry a claim cites twice", () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const twice: Result = {
      ...RESULT,
      draft: { ...RESULT.draft, roles: [], skills: [{ text: "AWS", entry_ids: ["skill-1", "skill-1"] }] },
    };
    renderResult(twice);
    expect(screen.getAllByRole("button", { name: /^Source 1: AWS/ })).toHaveLength(1);
    expect(errors).not.toHaveBeenCalled();
  });

  it("says when a cited entry is no longer in the bank", async () => {
    renderResult();
    const marker = screen.getByRole("button", { name: "Source 3: no longer in your bank" });
    await userEvent.hover(marker);
    expect(await screen.findByRole("dialog")).toHaveTextContent("This entry is no longer in your bank.");
  });

  it("hides the markers when Show sources is turned off", async () => {
    renderResult();
    const toggle = screen.getByRole("button", { name: "Show sources" });
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("button", { name: /^Source / })).not.toBeInTheDocument();
  });
});

describe("ResultSummary", () => {
  it("shows the match score with the posting caption", () => {
    render(
      <MemoryRouter>
        <ResultSummary result={RESULT} />
      </MemoryRouter>,
    );
    expect(screen.getByText("82")).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAccessibleName("Match with the posting 82 of 100: Strong");
    expect(
      screen.getByText("Match with the posting: under 50 needs work · 50 to 74 good · 75+ strong."),
    ).toBeInTheDocument();
  });

  it("says when the run has no match score", () => {
    render(
      <MemoryRouter>
        <ResultSummary result={{ ...RESULT, match_score: null }} />
      </MemoryRouter>,
    );
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    expect(screen.getByText("No match score for this run.")).toBeInTheDocument();
  });

  it("lists claims fixed with an answer and claims removed, with a way to add them", () => {
    render(
      <MemoryRouter>
        <ResultSummary result={RESULT} />
      </MemoryRouter>,
    );
    const fixed = screen.getByText("Fixed with your answer:").closest("li")!;
    expect(fixed).toHaveTextContent('"Led a team of eight engineers."');
    const removed = screen.getByText("Removed, couldn't verify:").closest("li")!;
    expect(removed).toHaveTextContent('"Owned on-call for 30 production services."');
    expect(within(removed).getByRole("link", { name: "Add it to your experience bank" })).toHaveAttribute("href", "/bank");
  });

  it("lists only what the server says an answer fixed (a declined question is never in `fixed`)", () => {
    // A run saved before `fixed` existed: a finding that names a question is not a fix by itself.
    const legacy: Result = {
      ...RESULT,
      removed: [],
      fixed: undefined,
      findings: [
        {
          claim: "Led a team of eight engineers.",
          problem: "conflict",
          entry_id: "fact-1",
          question: "Which is right?",
          question_id: "q-1",
          topic: "Team size",
          declined: false,
        },
      ],
    };
    render(
      <MemoryRouter>
        <ResultSummary result={legacy} />
      </MemoryRouter>,
    );
    expect(screen.queryByText("Fixed with your answer:")).not.toBeInTheDocument();
    expect(screen.getByText("Every claim traces to your bank.")).toBeInTheDocument();
  });

  it("doesn't call a claim fixed when the last check removed it after all", () => {
    const undone = { ...RESULT, removed: ["Led a team of eight engineers."] };
    render(
      <MemoryRouter>
        <ResultSummary result={undone} />
      </MemoryRouter>,
    );
    expect(screen.queryByText("Fixed with your answer:")).not.toBeInTheDocument();
    expect(screen.getByText("Removed, couldn't verify:").closest("li")).toHaveTextContent(
      '"Led a team of eight engineers."',
    );
  });
});
