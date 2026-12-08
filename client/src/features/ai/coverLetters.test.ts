import { describe, expect, it } from "vitest";

import { defaultCoverLetterTitle } from "./coverLetters";

describe("defaultCoverLetterTitle", () => {
  it("derives from the resume title", () => {
    expect(defaultCoverLetterTitle("PM resume")).toBe("PM resume cover letter");
  });

  it("falls back when the resume title is blank", () => {
    expect(defaultCoverLetterTitle("  ")).toBe("Untitled cover letter");
  });
});
