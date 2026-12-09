import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { BankEntry, TailorQuestion } from "@/api/generated/model";

import { QuestionForm } from "./QuestionForm";
import { answersKey } from "./useTailorRun";

const GAP: TailorQuestion = {
  id: "q-gap",
  kind: "gap",
  topic: "Terraform",
  entry_id: null,
  text: "This role asks for Terraform. Have you used it? Where, and for what?",
  suggested_answer: "At Brightwell I wrote the Terraform modules for our read replicas.",
};
const NUMBER: TailorQuestion = {
  id: "q-number",
  kind: "number",
  topic: "Release time",
  entry_id: "role-1",
  text: "\"Moved deploys to containers, which made releases much faster.\" How much faster?",
  suggested_answer: null,
};
const CONFLICT: TailorQuestion = {
  id: "q-conflict",
  kind: "conflict",
  topic: "Team size",
  entry_id: "fact-1",
  text: "The draft says a team of eight; your bank says five. Which is right?",
  suggested_answer: null,
};

const entry = (over: Partial<BankEntry>): BankEntry =>
  ({
    organization: "",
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
  entry({ id: "role-1", kind: "role", title: "Senior Software Engineer", organization: "Brightwell Commerce" }),
  entry({ id: "fact-1", kind: "fact", title: "Team size", detail: "Led a team of five.", parent: "role-1" }),
];

function renderForm(questions: TailorQuestion[], onSubmit = vi.fn()) {
  render(
    <QuestionForm
      runId="run-1"
      questions={questions}
      entries={ENTRIES}
      headingRef={createRef()}
      onSubmit={onSubmit}
    />,
  );
  return onSubmit;
}

const card = (n: number, total: number) => screen.getByText(`${n} of ${total}`).closest("section")!;

describe("QuestionForm", () => {
  beforeEach(() => sessionStorage.clear());

  it("titles the pause by its number of questions", () => {
    renderForm([GAP, NUMBER]);
    expect(screen.getByRole("heading", { level: 1, name: "Two questions before writing" })).toBeInTheDocument();
  });

  it("shows a sample answer, labeled and editable", async () => {
    const onSubmit = renderForm([GAP]);
    const box = screen.getByRole("textbox", { name: /Where and how/ });
    expect(box).toHaveValue(GAP.suggested_answer);
    expect(screen.getByText("Sample answer")).toBeInTheDocument();
    expect(screen.getByText("A sample answer for the demo. Edit it, or replace it with your own.")).toBeInTheDocument();

    await userEvent.clear(box);
    await userEvent.type(box, "I wrote modules for staging.");
    await userEvent.click(screen.getByRole("button", { name: "Continue tailoring" }));
    expect(onSubmit).toHaveBeenCalledWith([
      { question_id: "q-gap", has_experience: true, text: "I wrote modules for staging." },
    ]);
  });

  it("labels the sample only while the answer is still the sample", async () => {
    renderForm([GAP]);
    const box = screen.getByRole("textbox", { name: /Where and how/ });
    const hint = "A sample answer for the demo. Edit it, or replace it with your own.";
    expect(box).toHaveAccessibleDescription(hint);

    await userEvent.clear(box);
    expect(screen.queryByText("Sample answer")).not.toBeInTheDocument();
    expect(screen.queryByText(hint)).not.toBeInTheDocument();
    expect(box).not.toHaveAccessibleDescription();

    await userEvent.type(box, "I wrote modules for staging.");
    expect(screen.queryByText("Sample answer")).not.toBeInTheDocument();

    // Back to the sample's exact words: it is the sample again.
    await userEvent.clear(box);
    await userEvent.type(box, GAP.suggested_answer!);
    expect(screen.getByText("Sample answer")).toBeInTheDocument();
    expect(screen.getByText(hint)).toBeInTheDocument();
  });

  it("marks the chosen answer with a fill and a check, not color alone, without changing the chips' size", async () => {
    renderForm([NUMBER]);
    const yes = screen.getByRole("radio", { name: "I know the number" }).closest("label")!;
    const no = screen.getByRole("radio", { name: "I don't know it" }).closest("label")!;
    expect(yes.querySelector("svg")).toBeNull();
    await userEvent.click(within(no).getByRole("radio"));
    expect(no).toHaveClass("bg-surface-variant", "border-accent");
    expect(no.querySelector("svg")).not.toBeNull();
    expect(yes).not.toHaveClass("bg-surface-variant");
    expect(yes.querySelector("svg")).toBeNull();
    // Both chips keep the check's slot and the same weight, so a choice doesn't move its neighbor.
    for (const chip of [yes, no]) {
      expect(chip.querySelector("span.h-4.w-4")).not.toBeNull();
      expect(chip).not.toHaveClass("font-semibold");
    }
  });

  it("sends has_experience false for \"No, I haven't\"", async () => {
    const onSubmit = renderForm([GAP]);
    await userEvent.click(screen.getByRole("radio", { name: "No, I haven't" }));
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Continue tailoring" }));
    expect(onSubmit).toHaveBeenCalledWith([{ question_id: "q-gap", has_experience: false }]);
  });

  it("labels each kind's choices and answer, with the entry the question is about", () => {
    renderForm([GAP, NUMBER, CONFLICT]);
    const gap = card(1, 3);
    expect(within(gap).getByText("Gap · Terraform")).toBeInTheDocument();
    expect(within(gap).getByRole("radio", { name: "Yes, I have" })).toBeInTheDocument();

    const number = card(2, 3);
    expect(within(number).getByText("Missing number")).toBeInTheDocument();
    expect(within(number).getByText("From: Senior Software Engineer, Brightwell Commerce")).toBeInTheDocument();
    expect(within(number).getByRole("radio", { name: "I know the number" })).toBeInTheDocument();
    expect(within(number).getByRole("radio", { name: "I don't know it" })).toBeInTheDocument();

    const conflict = card(3, 3);
    expect(within(conflict).getByText("Doesn't match your bank")).toBeInTheDocument();
    // A fact's source line names the role it belongs to.
    expect(within(conflict).getByText("From: Senior Software Engineer, Brightwell Commerce")).toBeInTheDocument();
    expect(within(conflict).getByRole("radio", { name: "Correct it" })).toBeInTheDocument();
    expect(within(conflict).getByRole("radio", { name: "Keep what the bank says" })).toBeInTheDocument();
  });

  it("asks for a choice and an answer, and focuses the first problem", async () => {
    const onSubmit = renderForm([NUMBER, CONFLICT]);
    await userEvent.click(screen.getByRole("button", { name: "Continue tailoring" }));
    expect(onSubmit).not.toHaveBeenCalled();
    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(2);
    expect(alerts[0]).toHaveTextContent("Choose one.");
    expect(within(card(1, 2)).getByRole("radio", { name: "I know the number" })).toHaveFocus();

    await userEvent.click(within(card(1, 2)).getByRole("radio", { name: "I know the number" }));
    await userEvent.click(within(card(2, 2)).getByRole("radio", { name: "Keep what the bank says" }));
    await userEvent.click(screen.getByRole("button", { name: "Continue tailoring" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox", { name: "The number" })).toHaveFocus();
    expect(screen.getByRole("alert")).toHaveTextContent("Write the number");
  });

  it("doesn't flag an empty answer the moment its choice is made", async () => {
    renderForm([NUMBER]);
    await userEvent.click(screen.getByRole("radio", { name: "I know the number" }));
    await act(() => new Promise((r) => setTimeout(r))); // let any validation finish
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "The number" })).not.toHaveAttribute("aria-invalid");
  });

  it("drops the answer's message when the answer becomes \"I don't know it\"", async () => {
    renderForm([NUMBER]);
    await userEvent.click(screen.getByRole("radio", { name: "I know the number" }));
    await userEvent.click(screen.getByRole("button", { name: "Continue tailoring" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Write the number");
    await userEvent.click(screen.getByRole("radio", { name: "I don't know it" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole("radio", { name: "I know the number" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("asks for a choice on submit, not when focus passes through the choices", async () => {
    renderForm([NUMBER]);
    await userEvent.tab(); // the first choice
    expect(screen.getByRole("radio", { name: "I know the number" })).toHaveFocus();
    await userEvent.tab(); // on past the group
    await act(() => new Promise((r) => setTimeout(r))); // let any validation finish
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("checks an answer when the field loses focus", async () => {
    renderForm([NUMBER]);
    await userEvent.click(screen.getByRole("radio", { name: "I know the number" }));
    const box = screen.getByRole("textbox", { name: "The number" });
    await userEvent.click(box);
    await userEvent.tab();
    expect(screen.getByRole("alert")).toHaveTextContent("Write the number");
    expect(box).toHaveAttribute("aria-invalid", "true");
  });

  it("keeps typed answers in the session for this run", async () => {
    renderForm([NUMBER]);
    await userEvent.click(screen.getByRole("radio", { name: "I know the number" }));
    await userEvent.type(screen.getByRole("textbox", { name: "The number" }), "40 minutes to 6");
    expect(JSON.parse(sessionStorage.getItem(answersKey("run-1"))!)).toEqual({
      "q-number": { choice: "yes", text: "40 minutes to 6" },
    });
  });

  it("restores the drafts kept in the session", () => {
    sessionStorage.setItem(answersKey("run-1"), JSON.stringify({ "q-gap": { choice: "no", text: "" } }));
    renderForm([GAP]);
    expect(screen.getByRole("radio", { name: "No, I haven't" })).toBeChecked();
  });
});
