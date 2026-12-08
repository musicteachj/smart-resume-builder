import { expect, expectAccessible, startDemo, test } from "../support/fixtures";

test.describe("demo start", () => {
  test("one click starts a guest on the sample resume", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("button", { name: "Try the live demo" })).toBeEnabled();
    await expectAccessible(page);
    await startDemo(page);
    await expect(page.getByText("Riley Chen").first()).toBeVisible();
    await expectAccessible(page, { exclude: ['[aria-label="Resume preview"]'] });
  });

  test("a guest gets the header nav and the seeded experience bank", async ({ page }) => {
    await startDemo(page);
    await page.goto("/dashboard");
    const nav = page.getByRole("navigation", { name: "Main" });
    await expect(nav.getByRole("link", { name: "Resumes" })).toHaveAttribute("aria-current", "page");
    await nav.getByRole("link", { name: "Experience bank" }).click();
    await expect(page).toHaveURL(/\/bank$/);
    await expect(nav.getByRole("link", { name: "Experience bank" })).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("heading", { level: 1, name: "Experience bank" })).toBeVisible();
    await expect(page.getByText("Sample entry from the demo").first()).toBeVisible();
    await expectAccessible(page);
  });

  test("account pages are closed in demo mode", async ({ page }) => {
    for (const path of ["/login", "/register", "/forgot-password"]) {
      await page.goto(path);
      await expect(page).toHaveURL(/\/$/);
    }
  });
});
