import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeAll, describe, expect, it, vi } from "vitest";

import { CONTACT_EMAIL, LEGAL_LAST_UPDATED } from "@/lib/site";

import { PrivacyPage } from "./PrivacyPage";
import { TermsPage } from "./TermsPage";

beforeAll(() => {
  vi.spyOn(window, "scrollTo").mockImplementation(() => {}); // not implemented in jsdom
});

describe.each([
  ["Privacy Policy", PrivacyPage],
  ["Terms of Use", TermsPage],
])("%s page", (title, Page) => {
  it("has one h1, a last-updated date, sections, and the contact email", () => {
    render(
      <MemoryRouter>
        <Page />
      </MemoryRouter>,
    );
    const h1s = screen.getAllByRole("heading", { level: 1 });
    expect(h1s).toHaveLength(1);
    expect(h1s[0]).toHaveTextContent(title);
    expect(screen.getByText(`Last updated: ${LEGAL_LAST_UPDATED}`)).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 2 }).length).toBeGreaterThan(3);
    expect(screen.getByRole("link", { name: CONTACT_EMAIL })).toHaveAttribute("href", `mailto:${CONTACT_EMAIL}`);
    expect(screen.getByRole("link", { name: "ResumeIQ home" })).toHaveAttribute("href", "/");
  });
});

describe("public demo copy", () => {
  it("privacy states the retention and names every processor", () => {
    const { container } = render(
      <MemoryRouter>
        <PrivacyPage />
      </MemoryRouter>,
    );
    for (const text of [
      "removed from the app after 24 hours",
      "up to 7 days",
      "(including IP addresses) are kept for 14 days",
      "Anthropic",
      "Cloudflare",
      "Amazon Web Services",
      "Please don't upload a real resume.",
    ]) {
      expect(container.textContent).toContain(text);
    }
  });

  it("privacy covers what tailoring sends, stores, and deletes", () => {
    const { container } = render(
      <MemoryRouter>
        <PrivacyPage />
      </MemoryRouter>,
    );
    const text = container.textContent ?? "";
    // What the tailoring workflow sends to Anthropic: the posting, the bank, and the answers (saved to the bank).
    expect(text).toMatch(/Tailor to a job:.*job description you paste.*experience bank.*answers to its questions/);
    expect(text).toContain("which are saved to your experience bank");
    // What is stored: the bank, the runs, and the workflow's saved progress, and when that progress goes.
    for (const stored of ["Experience bank:", "Tailoring runs:", "saves its progress"]) expect(text).toContain(stored);
    expect(text).toMatch(/deleted once the run saves its tailored resume, or when the run is deleted/);
    // A deleted resume leaves the bank and the runs. Start over deletes only the run on screen; ending the demo or the
    // 24-hour removal deletes every run and the bank.
    expect(text).toContain("but not your experience bank or your tailoring runs");
    expect(text).toContain("Start over deletes the run on screen (the tailored resume it saved stays)");
    expect(text).toMatch(/Ending your demo, or the automatic removal after 24 hours, deletes all your tailoring runs/);
  });

  it.each([
    ["Privacy", PrivacyPage],
    ["Terms", TermsPage],
  ])("%s has no account language and no em dashes", (_name, Page) => {
    const { container } = render(
      <MemoryRouter>
        <Page />
      </MemoryRouter>,
    );
    expect(container.textContent).not.toMatch(/\baccount\b|sign[- ]in\b|password reset/i);
    expect(container.textContent).not.toContain(String.fromCharCode(0x2014));
  });
});
