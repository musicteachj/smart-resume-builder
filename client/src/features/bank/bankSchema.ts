import { AxiosError } from "axios";
import { z } from "zod";

import { fieldErrors } from "@/lib/apiError";

import type { BankEntry, BankEntryKindEnum } from "@/api/generated/model";

const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;
const MONTH_MESSAGE = "Use YYYY-MM, like 2021-03.";
const TOO_LONG = "Keep it to 120 characters or fewer.";

const TITLE_REQUIRED: Record<Exclude<BankEntryKindEnum, "fact">, string> = {
  role: "Enter a job title.",
  project: "Enter a project name.",
  skill: "Enter a skill.",
  education: "Enter a degree or certificate.",
};

type Field = "title" | "organization" | "location" | "start_date" | "end_date" | "bullets" | "tags" | "detail" | "parent";

/** The fields each kind's form shows (and `toPayload` sends). Only these are checked: a bad value left in a field the
 * kind hides (say, after switching Role to Project) must not block Save with no visible message. */
const SHOWN: Record<BankEntryKindEnum, ReadonlySet<Field>> = {
  role: new Set(["title", "organization", "location", "start_date", "end_date", "bullets"]),
  project: new Set(["title", "detail", "tags"]),
  skill: new Set(["title"]),
  education: new Set(["title", "organization", "end_date", "detail"]),
  fact: new Set(["title", "detail", "parent"]),
};

/** The edit form. Limits mirror the server's (`apps/bank/serializers.py`), checked per kind. */
export const bankEntrySchema = z
  .object({
    kind: z.enum(["role", "project", "skill", "education", "fact"]),
    title: z.string(),
    organization: z.string(),
    location: z.string(),
    start_date: z.string(),
    end_date: z.string(),
    bullets: z.array(z.string()),
    tags: z.array(z.string()),
    detail: z.string(),
    parent: z.string(),
  })
  .superRefine((v, ctx) => {
    const shown = SHOWN[v.kind];
    const issue = (path: (string | number)[], message: string) => ctx.addIssue({ code: "custom", path, message });
    const max = (field: "title" | "organization" | "location", n: number) => {
      if (shown.has(field) && v[field].length > n) issue([field], TOO_LONG);
    };

    if (v.kind === "fact") {
      if (!v.detail.trim()) issue(["detail"], "Write the fact.");
    } else if (!v.title.trim()) {
      issue(["title"], TITLE_REQUIRED[v.kind]);
    }
    max("title", 120);
    max("organization", 120);
    max("location", 120);
    for (const field of ["start_date", "end_date"] as const) {
      const value = v[field].trim();
      if (shown.has(field) && value && !MONTH.test(value)) issue([field], MONTH_MESSAGE);
    }
    if (shown.has("detail") && v.detail.length > 1000) issue(["detail"], "Keep it to 1,000 characters or fewer.");

    if (shown.has("bullets")) {
      v.bullets.forEach((b, i) => {
        if (b.length > 500) issue(["bullets", i], "Keep each bullet to 500 characters or fewer.");
      });
      // The cap counts only the bullets a save keeps (blank rows are dropped).
      if (v.bullets.filter((b) => b.trim()).length > 12) issue(["bullets"], "A role can have up to 12 bullets.");
    }
    if (shown.has("tags")) {
      v.tags.forEach((t, i) => {
        if (t.length > 50) issue(["tags", i], "Keep each technology to 50 characters or fewer.");
      });
      if (v.tags.length > 20) issue(["tags"], "Add up to 20 technologies.");
    }

    const start = v.start_date.trim();
    const end = v.end_date.trim();
    if (v.kind === "role" && MONTH.test(start) && MONTH.test(end) && end < start) {
      issue(["end_date"], "The end can't be before the start.");
    }
  });

export type BankEntryValues = z.infer<typeof bankEntrySchema>;

/** What a save sends: only the fields the entry's kind uses. */
export interface BankEntryPayload {
  kind: BankEntryKindEnum;
  title: string;
  organization?: string;
  location?: string;
  start_date?: string;
  end_date?: string;
  bullets?: string[];
  tags?: string[];
  detail?: string;
  parent?: string | null;
}

export function defaultValues(entry: BankEntry | null, kind: BankEntryKindEnum = "role"): BankEntryValues {
  return {
    kind: entry?.kind ?? kind,
    // A fact's label that was derived from its text opens blank, so a save derives it again from the new text. A
    // label the person typed differs from the derived one and is kept.
    title: entry?.kind === "fact" && entry.title === labelFrom(entry.detail ?? "") ? "" : (entry?.title ?? ""),
    organization: entry?.organization ?? "",
    location: entry?.location ?? "",
    start_date: entry?.start_date ?? "",
    end_date: entry?.end_date ?? "",
    bullets: entry?.bullets ?? [],
    tags: entry?.tags ?? [],
    detail: entry?.detail ?? "",
    parent: entry?.parent ?? "",
  };
}

const LABEL_MAX = 80;

/** A fact's label when none is given: the start of the fact, cut at a word. */
export function labelFrom(text: string): string {
  const clean = text.replace(/\s+/g, " ").trim();
  if (clean.length <= LABEL_MAX) return clean;
  const cut = clean.slice(0, LABEL_MAX);
  const space = cut.lastIndexOf(" ");
  return `${(space > 40 ? cut.slice(0, space) : cut).trimEnd()}…`;
}

export function toPayload(v: BankEntryValues): BankEntryPayload {
  const t = (s: string) => s.trim();
  switch (v.kind) {
    case "role":
      return {
        kind: v.kind,
        title: t(v.title),
        organization: t(v.organization),
        location: t(v.location),
        start_date: t(v.start_date),
        end_date: t(v.end_date),
        bullets: v.bullets.map(t).filter(Boolean),
      };
    case "project":
      return { kind: v.kind, title: t(v.title), detail: t(v.detail), tags: v.tags.map(t).filter(Boolean) };
    case "skill":
      return { kind: v.kind, title: t(v.title) };
    case "education":
      return {
        kind: v.kind,
        title: t(v.title),
        organization: t(v.organization),
        end_date: t(v.end_date),
        detail: t(v.detail),
      };
    case "fact":
      return { kind: v.kind, title: t(v.title) || labelFrom(v.detail), detail: t(v.detail), parent: v.parent || null };
  }
}

const BANK_FULL = "Your experience bank is full. Delete an entry to make room.";
/** Under "Attached to" when the chosen parent no longer exists (DRF says `Invalid pk "..." - object does not exist.`). */
export const PARENT_GONE = "That entry was deleted. Choose another, or save it as a standalone fact.";

/** For an entry's own save or delete when the server says it's gone (other callers keep their own copy). */
export const ENTRY_GONE = "This entry was deleted, maybe in another tab.";

/**
 * The server's reason a bank write was refused: field messages by field, plus one message for the form. `gone` flags a
 * 404, which carries no message: Django's text ("No BankEntry matches...") is never shown, and each caller picks its
 * own copy (an entry's save says ENTRY_GONE; a delete counts as done; Start fresh keeps its generic copy).
 */
export function serverErrors(err: unknown): {
  fields: Record<string, string>;
  form?: string;
  gone?: true;
  parentGone?: true;
} {
  if ((err as AxiosError)?.response?.status === 404) return { fields: {}, gone: true };
  const raw = (err as AxiosError<Record<string, unknown>>)?.response?.data;
  const flat = fieldErrors(err);
  const fields: Record<string, string> = {};
  let form: string | undefined;
  for (const [key, message] of Object.entries(flat)) {
    if (key === "code") continue;
    // A nested error (one bullet of a list) flattens to "[object Object]"; say something readable instead.
    const readable = message.startsWith("[object ") ? undefined : message;
    // DRF's own message is a plain string `detail`; a list under `detail` is the entry's Detail field failing.
    const topLevel = key === "non_field_errors" || (key === "detail" && typeof raw?.detail === "string");
    if (topLevel) form = readable ?? form;
    else fields[key] = readable ?? "Check this field.";
  }
  // bank_full (and demo_limit) carry friendly copy in `detail`; keep a fallback for bank_full.
  if (!form && flat.code === "bank_full") form = BANK_FULL;
  // The parent was deleted (or never was the user's): friendly copy, never DRF's pk text.
  if (fields.parent && /invalid pk|does not exist/i.test(fields.parent)) {
    fields.parent = PARENT_GONE;
    return { fields, form, parentGone: true };
  }
  return { fields, form };
}
