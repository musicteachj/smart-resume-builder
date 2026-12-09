import type { Page } from "@playwright/test";

import { GENERATED_SUMMARY, TAILORABLE_CONTENT, tailorMock } from "./support/aiMocks";
import { createResumeViaApi, expect, expectAccessible, test } from "./support/fixtures";

/** The live preview is the resume document (light in both themes); see editor.spec.ts. */
const PREVIEW = '[aria-label="Resume preview"]';
const JD = "Platform engineer: Kubernetes, GraphQL, observability, and on-call ownership of payments.";

async function openAiItem(page: Page, item: string) {
  await page.getByRole("button", { name: "AI", exact: true }).click();
  await page.getByRole("menuitem", { name: item }).click();
}

test.describe("AI tools (mocked)", () => {
  // Each score band gets a contrast pass in both themes: the band color is the label's text color. The band is the
  // match score the tailoring page shows on a finished run.
  for (const [score, label] of [
    [42, "Needs work"],
    [68, "Good"],
    [91, "Strong"],
  ] as const) {
    test(`score meter, ${label.toLowerCase()} band (${score})`, async ({ page, user }) => {
      tailorMock(page).score = score;
      // A resume whose bank holds the entries the mocked result cites.
      const resume = await createResumeViaApi(page, user, "Software Engineer", TAILORABLE_CONTENT);
      // The real start copies the resume into an empty bank first; the mock stream leaves that to the test.
      const fill = await page.request.post("/api/bank/fill-from-resume", {
        headers: { Authorization: `Bearer ${user.access}` },
        data: { resume_id: resume.id },
      });
      expect(fill.status(), await fill.text()).toBe(201);

      await page.goto(`/resumes/${resume.id}/tailor`);
      await page.getByRole("textbox", { name: "Job posting" }).fill(JD);
      await page.getByRole("button", { name: "Start tailoring" }).click();
      await expect(page.getByRole("heading", { level: 1, name: "Two questions before writing" })).toBeVisible();
      await page.getByRole("region", { name: /Have you used it/ }).locator("label", { hasText: "No, I haven't" }).click();
      await page.getByRole("region", { name: /How much faster/ }).locator("label", { hasText: "I don't know it" }).click();
      await page.getByRole("button", { name: "Continue tailoring" }).click();
      await expect(page.getByRole("heading", { level: 1, name: "Your tailored resume" })).toBeVisible();

      // Never color alone: the band is also a word, and the meter says it to screen readers.
      const rail = page.getByRole("complementary", { name: "Tailoring steps" });
      await expect(rail.getByText(label, { exact: true })).toBeVisible();
      await expect(rail.getByRole("progressbar")).toHaveAccessibleName(`Match with the posting ${score} of 100: ${label}`);
      await expectAccessible(page);
    });
  }

  test("generate a summary and use it", async ({ page, user }) => {
    const resume = await createResumeViaApi(page, user);
    await page.goto(`/resumes/${resume.id}`);
    await openAiItem(page, "Generate summary");
    const dialog = page.getByRole("dialog", { name: "Generate summary" });
    await expect(dialog.getByText(GENERATED_SUMMARY)).toBeVisible();
    await expectAccessible(page, { exclude: [PREVIEW] });
    await dialog.getByRole("button", { name: "Use this summary" }).click();
    await expect(dialog).toBeHidden();
    await expect(page.locator(PREVIEW)).toContainText(GENERATED_SUMMARY);
  });

  test("ATS health check", async ({ page, user }) => {
    const resume = await createResumeViaApi(page, user);
    await page.goto(`/resumes/${resume.id}`);
    await openAiItem(page, "ATS health check");
    const dialog = page.getByRole("dialog", { name: "ATS health check" });
    await expect(dialog.getByText("Two bullets start with the same verb.")).toBeVisible();
    await expectAccessible(page, { exclude: [PREVIEW] });
  });

  test("cover letters: generate, save, list, delete", async ({ page, user }) => {
    const resume = await createResumeViaApi(page, user);
    await page.goto(`/resumes/${resume.id}`);
    await openAiItem(page, "Cover letters");
    const dialog = page.getByRole("dialog", { name: "Cover letters" });
    await expect(dialog.getByText("No saved cover letters yet.", { exact: false })).toBeVisible();
    await expectAccessible(page, { exclude: [PREVIEW] });

    await dialog.getByRole("button", { name: "New cover letter" }).click();
    await dialog.getByRole("textbox", { name: "Job description" }).fill(JD);
    await expectAccessible(page, { exclude: [PREVIEW] });
    await dialog.getByRole("button", { name: "Generate" }).click();
    await expect(dialog.getByRole("textbox", { name: "Cover letter" })).toHaveValue(/I am excited to apply/);
    await expectAccessible(page, { exclude: [PREVIEW] });
    await dialog.getByRole("textbox", { name: "Title" }).fill("Platform role");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog.getByRole("button", { name: "Delete Platform role" })).toBeVisible();
    await expectAccessible(page, { exclude: [PREVIEW] });

    // Delete by keyboard. The row's Delete button is gone afterward, so focus returns into
    // the Cover letters dialog (not <body>, not behind the dialog).
    await dialog.getByRole("button", { name: "Delete Platform role" }).focus();
    await page.keyboard.press("Enter");
    const confirm = page.getByRole("dialog", { name: "Delete cover letter?" });
    await confirm.getByRole("button", { name: "Delete" }).focus();
    await page.keyboard.press("Enter");
    await expect(confirm).toBeHidden();
    await expect(dialog.getByText("No saved cover letters yet.", { exact: false })).toBeVisible();
    await expect.poll(() => dialog.evaluate((d) => d.contains(document.activeElement))).toBe(true);
  });
});
