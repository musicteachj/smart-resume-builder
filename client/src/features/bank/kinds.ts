import type { BankEntry, BankEntryKindEnum } from "@/api/generated/model";

/** Kinds in the order the page lists them (and the filter shows them). */
export const KINDS: { id: BankEntryKindEnum; label: string; plural: string }[] = [
  { id: "role", label: "role", plural: "Roles" },
  { id: "project", label: "project", plural: "Projects" },
  { id: "skill", label: "skill", plural: "Skills" },
  { id: "education", label: "education", plural: "Education" },
  { id: "fact", label: "fact", plural: "Facts" },
];

export const kindLabel = (kind: BankEntryKindEnum) => KINDS.find((k) => k.id === kind)?.label ?? kind;

/** A fact's display text: what it says, or its label when it has no text. */
export const factText = (entry: BankEntry) => entry.detail?.trim() || entry.title;
