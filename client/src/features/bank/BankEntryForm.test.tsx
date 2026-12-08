import { render, screen, within } from "@testing-library/react";
import { useLayoutEffect } from "react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { BankEntry } from "@/api/generated/model";

import { BankEntryForm } from "./BankEntryForm";

const ROLE: BankEntry = {
  id: "role-1",
  kind: "role",
  title: "Software Engineer",
  organization: "Larkspur Analytics",
  location: "",
  start_date: "2018-06",
  end_date: "2021-02",
  bullets: ["Built a reporting service."],
  tags: [],
  detail: "",
  parent: null,
  source: "resume",
  source_note: 'Copied from "My resume"',
  source_resume: "r1",
  seed_key: "",
  created_at: "2026-12-06T12:00:00",
  updated_at: "2026-12-06T12:00:00",
};

function renderForm(props: Partial<Parameters<typeof BankEntryForm>[0]> = {}) {
  const onSubmit = vi.fn().mockResolvedValue(undefined);
  const onOpenChange = vi.fn();
  render(
    <BankEntryForm
      open
      onOpenChange={onOpenChange}
      entry={ROLE}
      parents={[ROLE]}
      onSubmit={onSubmit}
      onDelete={vi.fn()}
      {...props}
    />,
  );
  return { onSubmit, onOpenChange, dialog: screen.getByRole("dialog") };
}

describe("BankEntryForm", () => {
  it("checks a required field on blur, with the error tied to the field", async () => {
    const { dialog } = renderForm();
    const title = within(dialog).getByLabelText("Title");
    await userEvent.clear(title);
    await userEvent.tab();
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Enter a job title.");
    expect(title).toHaveAttribute("aria-invalid", "true");
  });

  it("refuses a month that isn't YYYY-MM and focuses the first invalid field on save", async () => {
    const { dialog, onSubmit } = renderForm();
    const start = within(dialog).getByLabelText("Start");
    await userEvent.clear(start);
    await userEvent.type(start, "June 2018");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(await within(dialog).findByText("Use YYYY-MM, like 2021-03.")).toBeInTheDocument();
    expect(start).toHaveFocus();
  });

  it("drops blank bullets and trims text when saving", async () => {
    const { dialog, onSubmit } = renderForm();
    await userEvent.click(within(dialog).getByRole("button", { name: "Add bullet" }));
    const org = within(dialog).getByLabelText("Organization");
    await userEvent.type(org, "  ");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).toHaveBeenCalledWith({
      kind: "role",
      title: "Software Engineer",
      organization: "Larkspur Analytics",
      location: "",
      start_date: "2018-06",
      end_date: "2021-02",
      bullets: ["Built a reporting service."],
    });
  });

  it("asks before Cancel throws away changes", async () => {
    const { dialog, onOpenChange } = renderForm();
    await userEvent.type(within(dialog).getByLabelText("Location"), "Remote");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    const confirm = await screen.findByRole("dialog", { name: "Discard your changes?" });
    expect(onOpenChange).not.toHaveBeenCalled();
    await userEvent.click(within(confirm).getByRole("button", { name: "Discard" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("closes on Cancel straight away when nothing changed", async () => {
    const { dialog, onOpenChange } = renderForm();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("adds a fact with a label made from its text when none is given, attached to the chosen entry", async () => {
    const { dialog, onSubmit } = renderForm({ entry: null });
    expect(within(dialog).queryByRole("button", { name: "Delete entry" })).not.toBeInTheDocument();
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "fact");
    await userEvent.type(within(dialog).getByLabelText("Fact"), "Cut release time from 40 minutes to 6.");
    await userEvent.selectOptions(within(dialog).getByLabelText("Attached to"), "role-1");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).toHaveBeenCalledWith({
      kind: "fact",
      title: "Cut release time from 40 minutes to 6.",
      detail: "Cut release time from 40 minutes to 6.",
      parent: "role-1",
    });
  });

  it("requires the text of a fact", async () => {
    const { dialog, onSubmit } = renderForm({ entry: null });
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "fact");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(await within(dialog).findByText("Write the fact.")).toBeInTheDocument();
  });

  it("maps the server's field errors onto the fields", async () => {
    const onSubmit = vi.fn().mockRejectedValue({
      isAxiosError: true,
      response: { status: 400, data: { title: ["Ensure this field has no more than 120 characters."] } },
    });
    const { dialog } = renderForm({ onSubmit });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByText("Ensure this field has no more than 120 characters.")).toBeInTheDocument();
  });

  it("labels the Technologies input with its visible label", async () => {
    const project: BankEntry = { ...ROLE, id: "p1", kind: "project", title: "Release Radar", bullets: [], tags: ["React"] };
    const { dialog, onSubmit } = renderForm({ entry: project });
    const input = within(dialog).getByRole("textbox", { name: "Technologies" });
    await userEvent.type(input, "Vite{Enter}");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).toHaveBeenCalledWith({ kind: "project", title: "Release Radar", detail: "", tags: ["React", "Vite"] });
  });

  it("validates only the fields the chosen kind shows, so a hidden bad value can't block Save", async () => {
    const { dialog, onSubmit } = renderForm({ entry: null });
    await userEvent.type(within(dialog).getByLabelText("Start"), "2021");
    await userEvent.tab();
    expect(await within(dialog).findByText("Use YYYY-MM, like 2021-03.")).toBeInTheDocument();
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "project");
    await userEvent.type(within(dialog).getByLabelText("Name"), "Release Radar");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).toHaveBeenCalledWith({ kind: "project", title: "Release Radar", detail: "", tags: [] });
  });

  it("focuses the bullet that's too long when Save finds it", async () => {
    const { dialog, onSubmit } = renderForm({ entry: { ...ROLE, bullets: ["Fine.", "x".repeat(501)] } });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(await within(dialog).findByText("Keep each bullet to 500 characters or fewer.")).toBeInTheDocument();
    expect(within(dialog).getByRole("textbox", { name: "Bullet 2" })).toHaveFocus();
  });

  it("focuses the Technologies input when a technology is too long", async () => {
    const project: BankEntry = { ...ROLE, id: "p1", kind: "project", title: "Radar", bullets: [], tags: ["x".repeat(51)] };
    const { dialog, onSubmit } = renderForm({ entry: project });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(await within(dialog).findByText("Keep each technology to 50 characters or fewer.")).toBeInTheDocument();
    expect(within(dialog).getByRole("textbox", { name: "Technologies" })).toHaveFocus();
  });

  it("shows the opened entry from its very first frame, not the one before", () => {
    const OTHER: BankEntry = { ...ROLE, id: "role-2", title: "Staff Engineer" };
    const props = { onOpenChange: vi.fn(), parents: [], onSubmit: vi.fn(), onDelete: vi.fn() };
    // Reads the title input in the same commit the form renders in (layout effects run before the browser paints).
    const seen: string[] = [];
    function Probe() {
      useLayoutEffect(() => {
        const input = document.querySelector<HTMLInputElement>('[role="dialog"] input[id$="-title"]');
        if (input) seen.push(input.value);
      });
      return null;
    }
    const view = (open: boolean, entry: BankEntry) => (
      <>
        <BankEntryForm open={open} entry={entry} {...props} />
        <Probe />
      </>
    );
    const { rerender } = render(view(true, ROLE));

    // Another entry opened in the same dialog: no frame may show the previous entry's values. (Radix's Portal mounts
    // a fresh dialog a commit later, before paint, out of the probe's reach; the probe catches a dialog left in
    // place with stale values.)
    seen.length = 0;
    rerender(view(true, OTHER));
    expect(seen.filter((v) => v !== "Staff Engineer")).toEqual([]);
    expect(screen.getByLabelText("Title")).toHaveValue("Staff Engineer");

    // Closed, then the first entry opened again.
    rerender(view(false, OTHER));
    seen.length = 0;
    rerender(view(true, ROLE));
    expect(screen.getByLabelText("Title")).toHaveValue("Software Engineer");
  });

  it("focuses the first invalid field in on-screen order for the kind shown, not the order fields were made", async () => {
    const { dialog, onSubmit } = renderForm({ entry: null });
    // Role first (its Title registers before Fact's fields exist), then Fact.
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "fact");
    await userEvent.click(within(dialog).getByLabelText("Short label"));
    await userEvent.paste("x".repeat(121));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(await within(dialog).findByText("Write the fact.")).toBeInTheDocument();
    expect(within(dialog).getByText("Keep it to 120 characters or fewer.")).toBeInTheDocument();
    // Fact sits above Short label on screen.
    expect(within(dialog).getByLabelText("Fact")).toHaveFocus();
  });

  it("re-derives a fact's label from its new text when the label was derived", async () => {
    const FACT: BankEntry = {
      ...ROLE,
      id: "f1",
      kind: "fact",
      title: "Cut release time from 40 minutes to 6.",
      detail: "Cut release time from 40 minutes to 6.",
      bullets: [],
      parent: null,
    };
    const { dialog, onSubmit } = renderForm({ entry: FACT });
    expect(within(dialog).getByLabelText("Short label")).toHaveValue("");
    const text = within(dialog).getByLabelText("Fact");
    await userEvent.clear(text);
    await userEvent.type(text, "Cut release time from 40 minutes to 5.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).toHaveBeenCalledWith({
      kind: "fact",
      title: "Cut release time from 40 minutes to 5.",
      detail: "Cut release time from 40 minutes to 5.",
      parent: null,
    });
  });

  it("keeps a fact's typed label when its text changes", async () => {
    const FACT: BankEntry = {
      ...ROLE,
      id: "f2",
      kind: "fact",
      title: "On-call rotation",
      detail: "One week in six.",
      bullets: [],
      parent: null,
    };
    const { dialog, onSubmit } = renderForm({ entry: FACT });
    expect(within(dialog).getByLabelText("Short label")).toHaveValue("On-call rotation");
    const text = within(dialog).getByLabelText("Fact");
    await userEvent.clear(text);
    await userEvent.type(text, "One week in five.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ title: "On-call rotation", detail: "One week in five." }));
  });

  it("drops the previous kind's errors when the kind changes", async () => {
    const { dialog } = renderForm({ entry: null });
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByText("Enter a job title.")).toBeInTheDocument();
    await userEvent.selectOptions(within(dialog).getByLabelText("Kind"), "fact");
    const label = within(dialog).getByLabelText("Short label");
    expect(label).not.toHaveAttribute("aria-invalid");
    expect(within(dialog).queryByText("Enter a job title.")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();
  });
});
