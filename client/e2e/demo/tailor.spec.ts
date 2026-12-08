import type { Locator, Page } from "@playwright/test";

import type { DemoStatus, TailorAnswer } from "../../src/api/generated/model";
import {
  FIXED_CLAIM,
  GAP_QUESTION_ID,
  NUMBER_QUESTION_ID,
  REMOVED_CLAIM,
  SAMPLE_ANSWER,
  TAILORED_TITLE,
  tailorMock,
} from "../support/aiMocks";
import { expect, expectAccessible, startDemo, test } from "../support/fixtures";

/**
 * The tailoring page (/resumes/:id/tailor) as a demo guest: the guest's seeded bank is real, the sample posting is
 * prefilled, and every /api/ai/ route is mocked (the run is a server-sent event stream; see support/aiMocks.ts).
 * This file lives in demo/ because a guest is what gets the sample posting and a seeded bank.
 */
const QUESTIONS = "Two questions before writing";

async function openTailor(page: Page): Promise<string> {
  const id = await startDemo(page);
  await page.getByRole("button", { name: "AI", exact: true }).click();
  await page.getByRole("menuitem", { name: "Tailor to job description" }).click();
  await expect(page).toHaveURL(new RegExp(`/resumes/${id}/tailor$`));
  await expect(page.getByRole("heading", { level: 1, name: "Tailor to job description" })).toBeVisible();
  return id;
}

async function startRun(page: Page) {
  await page.getByRole("button", { name: "Start tailoring" }).click();
  await expect(page.getByRole("heading", { level: 1, name: QUESTIONS })).toBeVisible();
}

/** A question's card (a labeled region): its radio choices are labels around visually hidden inputs. */
const card = (page: Page, text: RegExp): Locator => page.getByRole("region", { name: text });
const GAP = /Have you used it/;
const NUMBER = /How much faster/;

async function choose(page: Page, question: RegExp, label: string) {
  await card(page, question).locator("label", { hasText: label }).click();
}

async function reachResult(page: Page) {
  await startRun(page);
  await card(page, NUMBER).locator("label", { hasText: "I know the number" }).click();
  await card(page, NUMBER).getByRole("textbox", { name: "The number" }).fill("Cut deploys from 18 to 6 minutes.");
  await page.getByRole("button", { name: "Continue tailoring" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Your tailored resume" })).toBeVisible();
}

test.describe("tailoring page (mocked AI)", () => {
  test("guided demo: steps, a prefilled sample answer, a cited result, the saved resume", async ({ page }) => {
    const resumeId = await openTailor(page);

    // The guest starts from the sample posting, exactly as the server sends it, and that is what the start sends.
    const status = (await (await page.request.get("/api/demo/status")).json()) as DemoStatus;
    const posting = page.getByRole("textbox", { name: "Job posting" });
    await expect(posting).toHaveValue(status.sample_job_posting);
    await expect(posting).toHaveValue(/Senior Platform Engineer/);
    await expectAccessible(page);

    await startRun(page);
    expect(tailorMock(page).starts).toEqual([{ resume_id: resumeId, job_description: status.sample_job_posting }]);
    const rail = page.getByRole("complementary", { name: "Tailoring steps" });
    await expect(rail.getByRole("listitem").filter({ hasText: "Pick experience" })).toContainText("Picked 9 of 14 entries");
    await expect(rail.getByRole("listitem").filter({ hasText: "Find gaps" })).toContainText("1 gap, 1 missing number");
    await expect(rail.getByRole("listitem").filter({ hasText: "Your answers" })).toContainText("Waiting for you");

    // The gap question arrives with a sample answer already in the box.
    const gap = card(page, GAP);
    await expect(gap.getByText("Sample answer", { exact: true })).toBeVisible();
    await expect(gap.getByRole("textbox", { name: "Where and how" })).toHaveValue(SAMPLE_ANSWER);
    // Choosing marks the chip (tint and check) without moving or resizing either chip.
    const chips = [
      card(page, NUMBER).locator("label", { hasText: "I know the number" }),
      card(page, NUMBER).locator("label", { hasText: "I don't know it" }),
    ];
    const before = await Promise.all(chips.map((c) => c.boundingBox()));
    await chips[1]!.click();
    const after = await Promise.all(chips.map((c) => c.boundingBox()));
    expect(after).toEqual(before);
    await expectAccessible(page);

    const mock = tailorMock(page);
    await page.getByRole("button", { name: "Continue tailoring" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Your tailored resume" })).toBeVisible();
    expect(mock.answers).toEqual([
      [
        { question_id: GAP_QUESTION_ID, has_experience: true, text: SAMPLE_ANSWER },
        { question_id: NUMBER_QUESTION_ID, has_experience: false },
      ] satisfies TailorAnswer[],
    ]);
    await expect(page.getByText(`Saved as "${TAILORED_TITLE}".`)).toBeVisible();
    await expect(rail.getByRole("listitem").filter({ hasText: "Score" })).toContainText("Match score 82 of 100, strong");
    await expect(rail.getByText(`"${FIXED_CLAIM}"`)).toBeVisible();
    await expect(rail.getByText(`"${REMOVED_CLAIM}"`)).toBeVisible();

    // A citation, by keyboard: Enter pins its popover, Esc closes it and puts focus back on the marker.
    // The role backs all four bullets, so its marker appears on each: take the first.
    const marker = page.getByRole("button", { name: "Source 1: Senior Software Engineer, Brightwell Commerce" }).first();
    await marker.focus();
    await page.keyboard.press("Enter");
    const popover = page.getByRole("dialog").filter({ hasText: "Source 1" });
    await expect(popover).toContainText("Senior Software Engineer, Brightwell Commerce");
    await expect(popover.getByRole("link", { name: "Open in experience bank" })).toBeFocused();
    await expectAccessible(page);
    await page.keyboard.press("Escape");
    await expect(popover).toBeHidden();
    await expect(marker).toBeFocused();
    await expectAccessible(page);

    // The run saved a tailored resume; the top bar opens it in the editor.
    await page.getByRole("link", { name: "Open tailored resume" }).click();
    await expect(page).toHaveURL(/\/resumes\/[0-9a-f-]+$/);
    await expect(page.getByRole("textbox", { name: "Resume title" })).toHaveValue(TAILORED_TITLE);
  });

  test('"No, I haven\'t" is sent as has_experience false', async ({ page }) => {
    await openTailor(page);
    await startRun(page);
    await choose(page, GAP, "No, I haven't");
    await choose(page, NUMBER, "I don't know it");
    await page.getByRole("button", { name: "Continue tailoring" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Your tailored resume" })).toBeVisible();
    expect(tailorMock(page).answers).toEqual([
      [
        { question_id: GAP_QUESTION_ID, has_experience: false },
        { question_id: NUMBER_QUESTION_ID, has_experience: false },
      ] satisfies TailorAnswer[],
    ]);
  });

  test("a reload while paused restores the questions; a dropped stream can continue", async ({ page }) => {
    await openTailor(page);
    await startRun(page);
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: QUESTIONS })).toBeVisible();
    await expect(card(page, GAP).getByRole("textbox", { name: "Where and how" })).toHaveValue(SAMPLE_ANSWER);

    // The answers stream ends after Write, with no result and no error.
    const mock = tailorMock(page);
    mock.dropAfterAnswers = true;
    await choose(page, NUMBER, "I don't know it");
    await page.getByRole("button", { name: "Continue tailoring" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "The connection dropped" })).toBeVisible();
    expect(mock.continues).toBe(0);
    await expectAccessible(page);

    await page.getByRole("button", { name: "Continue", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Your tailored resume" })).toBeVisible();
    expect(mock.continues).toBe(1);
  });

  test("a reload while a stream still holds the run waits, then shows the questions", async ({ page }) => {
    await openTailor(page);
    await startRun(page);
    const mock = tailorMock(page);
    mock.holdLive = true; // the visitor left mid-step and came back while the server is still on it

    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: "Still working on it" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Continue", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Start over" })).toHaveCount(0);
    await expectAccessible(page);

    mock.holdLive = false; // the step finished and the run paused on its questions; the page's next read sees it
    await expect(page.getByRole("heading", { level: 1, name: QUESTIONS })).toBeVisible();
    await expect(card(page, GAP).getByRole("textbox", { name: "Where and how" })).toHaveValue(SAMPLE_ANSWER);
    expect(mock.continues).toBe(0);
  });

  test("Start over asks first, deletes the run, and returns to the start view", async ({ page }) => {
    await openTailor(page);
    await startRun(page);
    const mock = tailorMock(page);
    const runId = mock.runId;
    expect(runId).toBeTruthy();

    await page.getByRole("button", { name: "Start over" }).click();
    const confirm = page.getByRole("dialog", { name: "Start over?" });
    await expect(confirm).toContainText("Answers you already gave stay in your experience bank.");
    expect(mock.deleted).toEqual([]);
    await confirm.getByRole("button", { name: "Start over" }).click();

    await expect(page.getByRole("heading", { level: 1, name: "Tailor to job description" })).toBeVisible();
    expect(mock.deleted).toEqual([runId]);
    await expect(page.getByRole("textbox", { name: "Job posting" })).toHaveValue(/Senior Platform Engineer/);
    // The run is forgotten: a reload stays on the start view.
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: "Tailor to job description" })).toBeVisible();
    expect(mock.deleted).toEqual([runId]);
  });

  test("a refused start shows the server's copy in an alert", async ({ page }) => {
    await openTailor(page);
    const detail =
      "Today's live AI budget for the demo is used up. You can still edit, switch templates, and export your resume as a PDF or Word file.";
    tailorMock(page).refuseStart = { status: 429, body: { code: "ai_daily_used", detail } };
    await page.getByRole("button", { name: "Start tailoring" }).click();
    await expect(page.getByRole("alert").filter({ hasText: detail })).toBeVisible();
    // Nothing started: still the start view, with the posting kept.
    await expect(page.getByRole("textbox", { name: "Job posting" })).toHaveValue(/Senior Platform Engineer/);
    await expectAccessible(page);
  });

  test("at tablet width it is one column with Step N of 6 and an All steps list", async ({ page }) => {
    await page.setViewportSize({ width: 820, height: 1180 });
    await openTailor(page);
    await startRun(page);

    await expect(page.getByRole("complementary", { name: "Tailoring steps" })).toBeHidden();
    const progress = page.getByRole("region", { name: "Progress" });
    await expect(progress).toContainText("Step 3 of 6: Your answers");
    const allSteps = progress.getByRole("button", { name: "All steps" });
    await expect(allSteps).toHaveAttribute("aria-expanded", "false");
    await expect(progress.getByRole("listitem")).toHaveCount(0);

    await allSteps.click();
    await expect(allSteps).toHaveAttribute("aria-expanded", "true");
    await expect(progress.getByRole("listitem")).toHaveCount(6);
    await expect(progress.getByRole("listitem").filter({ hasText: "Find gaps" })).toContainText("1 gap, 1 missing number");
    await expectAccessible(page);
    await allSteps.click();
    await expect(allSteps).toHaveAttribute("aria-expanded", "false");
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, "page scrolls sideways").toBeLessThanOrEqual(0);

    await choose(page, NUMBER, "I don't know it");
    await page.getByRole("button", { name: "Continue tailoring" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Your tailored resume" })).toBeVisible();
    await expect(progress).toContainText("All steps done");
    await expectAccessible(page);
  });

  test("the done view is accessible with sources hidden and shown", async ({ page }) => {
    await openTailor(page);
    await reachResult(page);
    const toggle = page.getByRole("button", { name: "Show sources" });
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    await expect(page.getByRole("button", { name: /^Source 1:/ })).toHaveCount(0);
    await expectAccessible(page);
  });
});
