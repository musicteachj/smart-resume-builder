import { describe, expect, it } from "vitest";

import { provenance, shortDate } from "./provenance";

const NOW = new Date("2026-12-07T12:00:00");

const entry = (source: string, source_note: string, created = "2026-12-06T12:00:00", updated = created) => ({
  source: source as never,
  source_note,
  created_at: created,
  updated_at: updated,
});

describe("shortDate", () => {
  it("leaves out the year this year and keeps it otherwise", () => {
    expect(shortDate("2026-12-06T12:00:00", NOW)).toBe("Dec 6");
    expect(shortDate("2025-03-14T12:00:00", NOW)).toBe("Mar 14, 2025");
  });
});

describe("provenance", () => {
  it("names the resume an entry was copied from, with the day", () => {
    const p = provenance(entry("resume", 'Copied from "Sample resume: Riley Chen"'), NOW);
    expect(p.text).toBe('Copied from "Sample resume: Riley Chen" on Dec 6');
    expect(p.kind).toBe("resume");
  });

  it("says when and for which job an answer was given, and keeps the question", () => {
    // The day is the visitor's (created_at), not the server's date written in the note.
    const p = provenance(
      entry("answer", 'Answered 2026-12-07 for "Platform Engineer, Northgate": How long did deploys take?'),
      NOW,
    );
    expect(p.text).toBe('Your answer, Dec 6, while tailoring for "Platform Engineer, Northgate"');
    expect(p.question).toBe("How long did deploys take?");
    expect(p.kind).toBe("answer");
  });

  it("falls back to the stored note for an answer it can't read", () => {
    expect(provenance(entry("answer", "Something else"), NOW).text).toBe("Your answer: Something else");
  });

  it("marks demo seed entries as the demo's sample", () => {
    expect(provenance(entry("seed", "Demo seed"), NOW).text).toBe("Sample entry from the demo");
  });

  it("says an entry added by hand was added by you", () => {
    expect(provenance(entry("edited", ""), NOW).text).toBe("Added by you on Dec 6");
  });

  it("keeps where an edited entry came from and when it was edited", () => {
    const copied = entry("edited", 'Copied from "My resume"', "2026-12-01T12:00:00", "2026-12-06T12:00:00");
    expect(provenance(copied, NOW).text).toBe('Copied from "My resume" on Dec 1, edited by you on Dec 6');
    const answered = entry("edited", 'Answered 2026-12-02 for "SRE"', "2026-12-02T12:00:00", "2026-12-06T12:00:00");
    expect(provenance(answered, NOW).text).toBe('Your answer, Dec 2, while tailoring for "SRE", edited by you on Dec 6');
    expect(provenance(answered, NOW).kind).toBe("edited");
  });

  it("says an imported entry was imported", () => {
    expect(provenance(entry("import", ""), NOW).text).toBe("Imported on Dec 6");
  });

  it("flags an answer as one, even after it was edited", () => {
    expect(provenance(entry("answer", 'Answered 2026-12-06 for "SRE"'), NOW).fromAnswer).toBe(true);
    expect(provenance(entry("edited", 'Answered 2026-12-06 for "SRE"'), NOW).fromAnswer).toBe(true);
    expect(provenance(entry("edited", 'Copied from "My resume"'), NOW).fromAnswer).toBe(false);
    expect(provenance(entry("resume", 'Copied from "My resume"'), NOW).fromAnswer).toBe(false);
  });
});
