import type { Page } from "@playwright/test";

import type { BankEntry, ResumeContent } from "../src/api/generated/model";
import {
  createResumeViaApi,
  expect,
  expectAccessible,
  expectVisibleFocus,
  SAMPLE_CONTENT,
  test,
  type SignedInUser,
} from "./support/fixtures";

/** Copy a resume into the user's (empty) bank through the API, as the tailoring start does. */
async function fillBankViaApi(page: Page, user: SignedInUser, resumeId: string): Promise<BankEntry[]> {
  const res = await page.request.post("/api/bank/fill-from-resume", {
    headers: { Authorization: `Bearer ${user.access}` },
    data: { resume_id: resumeId },
  });
  expect(res.status(), await res.text()).toBe(201);
  return (await res.json()) as BankEntry[];
}

async function addEntryViaApi(page: Page, user: SignedInUser, data: Record<string, unknown>): Promise<BankEntry> {
  const res = await page.request.post("/api/bank/entries", {
    headers: { Authorization: `Bearer ${user.access}` },
    data,
  });
  expect(res.status(), await res.text()).toBe(201);
  return (await res.json()) as BankEntry;
}

const card = (page: Page, name: string) => page.getByRole("article", { name, exact: true });

test.describe("experience bank", () => {
  test("edit and delete entries, with each dialog accessible", async ({ page, user }) => {
    const resume = await createResumeViaApi(page, user, "Software Engineer");
    const entries = await fillBankViaApi(page, user, resume.id);
    const acme = entries.find((e) => e.organization === "Acme Corp")!;
    await addEntryViaApi(page, user, {
      kind: "fact",
      title: "Billing volume",
      detail: "The billing service handled 40,000 invoices a month.",
      parent: acme.id,
    });

    await page.goto("/bank");
    await expect(page.getByRole("heading", { level: 1, name: "Experience bank" })).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Experience bank" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    const role = card(page, "Software Engineer");
    await expect(role).toContainText("Acme Corp · Remote · Mar 2021 – Present");
    await expect(role).toContainText('Copied from "Software Engineer"');
    await expect(role).toContainText("The billing service handled 40,000 invoices a month.");
    await expectAccessible(page);

    // Filter to skills, then back to everything.
    await page.getByRole("button", { name: "Skills 3" }).click();
    await expect(page.getByRole("button", { name: "Skills 3" })).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("heading", { level: 2, name: "Roles" })).toBeHidden();
    await page.getByRole("button", { name: /^All / }).click();

    // Edit a role: the dialog says where it came from, and saving marks it edited.
    await role.getByRole("button", { name: "Options for Software Engineer" }).click();
    await page.getByRole("menuitem", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog", { name: "Edit role" });
    await expect(dialog).toContainText("Saving marks it as edited by you.");
    await expect(dialog.getByRole("button", { name: /improve/i })).toHaveCount(0);
    await expectAccessible(page);
    await dialog.getByLabel("Title", { exact: true }).fill("Senior Software Engineer");
    const patched = page.waitForResponse((r) => r.request().method() === "PATCH" && r.url().includes("/api/bank/entries/"));
    await dialog.getByRole("button", { name: "Save" }).click();
    expect((await patched).status()).toBe(200);
    await expect(dialog).toBeHidden();
    const edited = card(page, "Senior Software Engineer");
    await expect(edited).toContainText("edited by you");

    // An invalid month is caught on blur, next to the field.
    await edited.getByRole("button", { name: "Options for Senior Software Engineer" }).click();
    await page.getByRole("menuitem", { name: "Edit" }).click();
    const start = dialog.getByLabel("Start", { exact: true });
    await start.fill("March 2021");
    await start.blur();
    await expect(dialog.getByRole("alert")).toHaveText("Use YYYY-MM, like 2021-03.");
    await expectAccessible(page);
    // Cancel with a change asks first.
    await dialog.getByRole("button", { name: "Cancel" }).click();
    const discard = page.getByRole("dialog", { name: "Discard your changes?" });
    await expect(discard).toBeVisible();
    await discard.getByRole("button", { name: "Discard" }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);

    // Delete a role through the confirm dialog: Cancel keeps it, Delete removes it.
    const globex = card(page, "Junior Developer");
    await globex.getByRole("button", { name: "Options for Junior Developer" }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    const confirm = page.getByRole("dialog", { name: "Delete entry?" });
    await expect(confirm).toContainText('"Junior Developer" will be permanently deleted.');
    await expectAccessible(page);
    await confirm.getByRole("button", { name: "Cancel" }).click();
    await expect(globex).toBeVisible();

    await globex.getByRole("button", { name: "Options for Junior Developer" }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    const deleted = page.waitForResponse((r) => r.request().method() === "DELETE" && r.url().includes("/api/bank/entries/"));
    await confirm.getByRole("button", { name: "Delete" }).click();
    expect((await deleted).status()).toBe(204);
    await expect(globex).toBeHidden();

    // A skill opens from its chip; delete it from the edit dialog.
    await page.getByRole("button", { name: "PostgreSQL", exact: true }).click();
    const skill = page.getByRole("dialog", { name: "Edit skill" });
    await skill.getByRole("button", { name: "Delete entry" }).click();
    await page.getByRole("dialog", { name: "Delete entry?" }).getByRole("button", { name: "Delete" }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "PostgreSQL", exact: true })).toBeHidden();
    await expect(page.getByRole("button", { name: "Skills 2" })).toBeVisible();
  });

  test("add a fact by hand", async ({ page, user }) => {
    const resume = await createResumeViaApi(page, user, "Software Engineer");
    await fillBankViaApi(page, user, resume.id);
    await page.goto("/bank");
    await page.getByRole("button", { name: "Add entry" }).click();
    const dialog = page.getByRole("dialog", { name: "Add entry" });
    await dialog.getByLabel("Kind").selectOption("fact");
    await dialog.getByLabel("Fact", { exact: true }).fill("Mentored three engineers to promotion.");
    await dialog.getByLabel("Attached to").selectOption({ label: "Software Engineer (role)" });
    await expectAccessible(page);
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(dialog).toBeHidden();
    await expect(card(page, "Software Engineer")).toContainText("Mentored three engineers to promotion.");
    await expect(card(page, "Software Engineer")).toContainText("Added by you on");
  });

  test("start fresh replaces the bank only after confirmation", async ({ page, user }) => {
    const first = await createResumeViaApi(page, user, "Software Engineer");
    const dataContent: ResumeContent = {
      ...SAMPLE_CONTENT,
      workExperience: [{ ...SAMPLE_CONTENT.workExperience[0]!, company: "Initech", position: "Data Engineer" }],
      skills: ["Spark", "Airflow"],
    };
    await createResumeViaApi(page, user, "Data Engineer", dataContent);
    await fillBankViaApi(page, user, first.id);
    await addEntryViaApi(page, user, { kind: "skill", title: "Go" });

    await page.goto("/bank");
    await expect(page.getByText(/^7 entries\./)).toBeVisible();
    await page.getByRole("button", { name: "Start fresh from a resume" }).click();
    const dialog = page.getByRole("dialog", { name: "Start fresh from a resume?" });
    await expect(dialog).toContainText("This deletes all 7 entries in your bank");
    await expectAccessible(page);

    // Nothing is replaced without a chosen resume.
    await dialog.getByRole("button", { name: "Replace 7 entries" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("Choose a resume.");
    // (Behind the open dialog, so hidden from the accessibility tree.)
    await expect(page.getByRole("button", { name: "Go", exact: true, includeHidden: true })).toBeAttached();

    await dialog.getByRole("radio", { name: "Data Engineer" }).check();
    const replaced = page.waitForResponse((r) => r.url().includes("/api/bank/replace-from-resume"));
    await dialog.getByRole("button", { name: "Replace 7 entries" }).click();
    expect((await replaced).status()).toBe(201);
    await expect(dialog).toBeHidden();
    await expect(card(page, "Data Engineer")).toContainText('Copied from "Data Engineer"');
    await expect(page.getByRole("button", { name: "Go", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Spark", exact: true })).toBeVisible();
  });

  test("an empty bank copies a resume in", async ({ page, user }) => {
    await createResumeViaApi(page, user, "Software Engineer");
    await page.goto("/bank");
    await expect(page.getByRole("heading", { level: 2, name: "Fill your experience bank" })).toBeVisible();
    await expectAccessible(page);
    await page.getByRole("button", { name: "Copy from a resume" }).click();
    const dialog = page.getByRole("dialog", { name: "Copy from a resume" });
    await expect(dialog.getByRole("radio", { name: "Software Engineer" })).toBeChecked();
    await expectAccessible(page);
    await dialog.getByRole("button", { name: "Copy into my bank" }).click();
    await expect(dialog).toBeHidden();
    await expect(card(page, "Software Engineer")).toBeVisible();
    await expect(page.getByText(/^6 entries\./)).toBeVisible();
  });

  test("works from the keyboard, and focus lands somewhere sensible after a delete", async ({ page, user, browserName }) => {
    // WebKit follows Safari's default of Tab skipping buttons (Option+Tab reaches them), as in keyboard.spec.ts.
    const tab = browserName === "webkit" ? "Alt+Tab" : "Tab";
    const resume = await createResumeViaApi(page, user, "Software Engineer");
    await fillBankViaApi(page, user, resume.id);
    await addEntryViaApi(page, user, {
      kind: "project",
      title: "Release Radar",
      detail: "Internal dashboard of each day's deploys.",
      tags: ["TypeScript", "React"],
    });
    await page.goto("/bank");
    await expect(card(page, "Release Radar")).toBeVisible();

    // The filter toggles: Tab to one, Space presses it, focus stays visible.
    await page.getByRole("button", { name: "Add entry" }).focus();
    await page.keyboard.press(tab);
    await expect(page.getByRole("button", { name: "All 7" })).toBeFocused();
    await page.keyboard.press(tab);
    const roles = page.getByRole("button", { name: "Roles 2" });
    await expect(roles).toBeFocused();
    await expectVisibleFocus(page);
    await page.keyboard.press("Space");
    await expect(roles).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("heading", { level: 2, name: "Projects" })).toBeHidden();
    await page.keyboard.press(`Shift+${tab}`);
    await page.keyboard.press("Space");
    await expect(page.getByRole("button", { name: "All 7" })).toHaveAttribute("aria-pressed", "true");

    // A project's edit dialog, opened from its card's menu with Enter: accessible, and Esc returns focus.
    const projectMenu = card(page, "Release Radar").getByRole("button", { name: "Options for Release Radar" });
    await projectMenu.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("menuitem", { name: "Edit" })).toBeFocused();
    await page.keyboard.press("Enter");
    const project = page.getByRole("dialog", { name: "Edit project" });
    await expect(project.getByRole("textbox", { name: "Technologies" })).toBeVisible();
    await expectAccessible(page);
    await page.keyboard.press("Escape");
    await expect(project).toBeHidden();
    await expect(projectMenu).toBeFocused();

    // Delete from a card's menu: the card is gone, so focus goes to the page's main landmark.
    const juniorMenu = card(page, "Junior Developer").getByRole("button", { name: "Options for Junior Developer" });
    await juniorMenu.focus();
    await page.keyboard.press("Enter");
    await page.keyboard.press("ArrowDown");
    await expect(page.getByRole("menuitem", { name: "Delete" })).toBeFocused();
    await page.keyboard.press("Enter");
    const confirm = page.getByRole("dialog", { name: "Delete entry?" });
    await confirm.getByRole("button", { name: "Delete" }).focus();
    await page.keyboard.press("Enter");
    await expect(confirm).toBeHidden();
    await expect(card(page, "Junior Developer")).toHaveCount(0);
    await expect(page.locator("#main")).toBeFocused();

    // Delete from inside the edit dialog: both dialogs close, and focus again goes to main, not to <body>.
    const eduMenu = card(page, "B.S. Computer Science").getByRole("button", { name: "Options for B.S. Computer Science" });
    await eduMenu.focus();
    await page.keyboard.press("Enter");
    await page.keyboard.press("Enter");
    const edu = page.getByRole("dialog", { name: "Edit education" });
    await edu.getByRole("button", { name: "Delete entry" }).focus();
    await page.keyboard.press("Enter");
    await confirm.getByRole("button", { name: "Delete" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(card(page, "B.S. Computer Science")).toHaveCount(0);
    await expect(page.locator("#main")).toBeFocused();
  });
});
