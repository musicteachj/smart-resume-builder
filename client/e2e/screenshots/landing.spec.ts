import path from "node:path";
import { fileURLToPath } from "node:url";

import type { Page } from "@playwright/test";

import { expect, startDemo, test } from "../support/fixtures";

/**
 * Captures the landing page's screenshots (`npm run screenshots`). They show only the fictional
 * sample resume the demo starts with, with the AI mocked, in the light theme, each 1280 x 800.
 */
const OUT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../src/features/marketing/screenshots");

async function settle(page: Page) {
  await page.evaluate(() => document.fonts.ready.then(() => undefined));
  // Freeze transitions so a shot never catches a fade.
  await page.addStyleTag({ content: "*, *::before, *::after { transition: none !important; animation: none !important; }" });
}

async function shoot(page: Page, name: string) {
  await settle(page);
  await page.screenshot({ path: path.join(OUT, `${name}.jpg`), type: "jpeg", quality: 80 });
}

test.describe("landing screenshots", () => {
  test("editor and templates", async ({ page }) => {
    await startDemo(page);
    await expect(page.getByRole("textbox", { name: "Resume title" })).toBeVisible();
    await expect(page.locator('[aria-label="Resume preview"]')).toContainText("Riley Chen");
    await expect(page.getByText("Saved", { exact: true })).toBeVisible();
    await shoot(page, "editor");

    await page.getByRole("button", { name: /Template:/ }).click();
    const gallery = page.getByRole("dialog", { name: "Choose a template" });
    await expect(gallery).toBeVisible();
    await shoot(page, "templates");
    await page.keyboard.press("Escape");
    await expect(gallery).toBeHidden();
  });
});

test.describe("landing screenshots: tailoring", () => {
  // The finished tailoring page is taller than 800 px (the score, six steps, and both fact-check findings): lay it out
  // at 1440 x 900 and render it at 8/9 scale, so the image is still the 1280 x 800 the landing page shows, with the
  // whole rail in frame.
  test.use({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 8 / 9 });

  test("tailoring", async ({ page }) => {
    await startDemo(page);
    // The tailoring page in its finished state, citations on: the match score, the fact-check, and the sourced preview.
    await page.getByRole("button", { name: "AI", exact: true }).click();
    await page.getByRole("menuitem", { name: "Tailor to job description" }).click();
    await page.getByRole("button", { name: "Start tailoring" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Two questions before writing" })).toBeVisible();
    // The gap question carries its sample answer; the number question is answered "I don't know it".
    await page.getByRole("region", { name: /How much faster/ }).locator("label", { hasText: "I don't know it" }).click();
    await page.getByRole("button", { name: "Continue tailoring" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Your tailored resume" })).toBeVisible();
    await expect(page.getByRole("progressbar")).toBeVisible();
    await expect(page.getByRole("button", { name: "Show sources" })).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("button", { name: /^Source 1:/ }).first()).toBeVisible();
    const preview = page.getByRole("region", { name: "Tailored resume preview" });
    await expect(preview).toContainText("Portland, OR");
    await expect(preview).toContainText("University of Washington");
    // Nothing in the rail may be cut off at the bottom of the frame.
    const rail = page.getByRole("complementary", { name: "Tailoring steps" });
    await expect(rail.getByRole("link", { name: "Add it to your experience bank" })).toBeInViewport({ ratio: 1 });
    await shoot(page, "tailor");
  });
});
