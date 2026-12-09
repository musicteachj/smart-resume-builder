import type { BankEntry } from "@/api/generated/model";

/** Where an entry came from, in words, for its card and its edit dialog. */
export interface Provenance {
  text: string;
  /** Picks the icon: the entry's source. */
  kind: BankEntry["source"];
  /** The person's own answer while tailoring, edited since or not (the source turns "edited" on any save). */
  fromAnswer: boolean;
  /** For an answer, the question it answered (shown in the edit dialog). */
  question?: string;
}

type Dated = Pick<BankEntry, "source" | "source_note" | "created_at" | "updated_at">;

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function dayLabel(year: number, month: number, day: number, now: Date): string {
  const label = `${MONTHS[month]} ${day}`;
  return year === now.getFullYear() ? label : `${label}, ${year}`;
}

/** "Dec 6" this year, "Mar 14, 2025" otherwise, in the visitor's time zone. */
export function shortDate(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return dayLabel(d.getFullYear(), d.getMonth(), d.getDate(), now);
}

// The note an answer saves: `Answered 2026-12-06 for "<job title>": <question asked>` (apps/ai/tailor/runs.py).
const ANSWER_NOTE = /^Answered \d{4}-\d{2}-\d{2} for "(.*?)"(?:: ([\s\S]*))?$/;

/** The origin of an entry, from its stored note. */
function origin(entry: Dated, now: Date): { text: string; question?: string } | null {
  const note = entry.source_note.trim();
  const created = shortDate(entry.created_at, now);
  if (note.startsWith("Answered ")) {
    const m = ANSWER_NOTE.exec(note);
    if (!m) return { text: `Your answer: ${note}` };
    // The day comes from created_at (the answer was saved then), in the visitor's time zone like every other date
    // here; the note's own date is the server's.
    return { text: `Your answer, ${created}, while tailoring for "${m[1]}"`, question: m[2]?.trim() || undefined };
  }
  if (entry.source === "answer" && note) return { text: `Your answer: ${note}` };
  if (entry.source === "seed" || note === "Demo seed") return { text: "Sample entry from the demo" };
  if (note) return { text: `${note} on ${created}` };
  if (entry.source === "resume") return { text: `Copied from a resume on ${created}` };
  if (entry.source === "import") return { text: `Imported on ${created}` };
  if (entry.source === "answer") return { text: `Your answer, ${created}` };
  return null;
}

export function provenance(entry: Dated, now: Date = new Date()): Provenance {
  const from = origin(entry, now);
  const fromAnswer = entry.source === "answer" || entry.source_note.trim().startsWith("Answered ");
  if (entry.source === "edited") {
    if (!from) return { text: `Added by you on ${shortDate(entry.created_at, now)}`, kind: "edited", fromAnswer };
    return {
      text: `${from.text}, edited by you on ${shortDate(entry.updated_at, now)}`,
      kind: "edited",
      fromAnswer,
      question: from.question,
    };
  }
  return { text: from?.text ?? "", kind: entry.source, fromAnswer, question: from?.question };
}
