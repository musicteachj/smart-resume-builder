import { BookOpen, FileText, Info, MessageSquare, MoreVertical, Pencil, Trash2, Upload, type LucideIcon } from "lucide-react";

import type { BankEntry } from "@/api/generated/model";
import { Card } from "@/components/ui/Card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/DropdownMenu";
import { dateRange, formatMonth, joinTruthy } from "@/features/templates/documentFormat";
import { cn } from "@/lib/utils";

import { factText } from "./kinds";
import { provenance } from "./provenance";

const SOURCE_ICONS: Record<BankEntry["source"], LucideIcon> = {
  resume: FileText,
  import: Upload,
  answer: MessageSquare,
  edited: Pencil,
  seed: BookOpen,
};

/** Where an entry came from. An answer reads in ink (it's the person's own words); the rest is muted. */
export function ProvenanceLine({ entry, className }: { entry: BankEntry; className?: string }) {
  const { text, kind, fromAnswer } = provenance(entry);
  if (!text) return null;
  // An edited answer keeps the answer's icon and ink: it's still the person's own words.
  const Icon = fromAnswer ? MessageSquare : SOURCE_ICONS[kind];
  return (
    <p
      className={cn(
        "flex items-start gap-1.5 text-[13px] leading-snug",
        fromAnswer ? "text-foreground" : "text-muted-foreground",
        className,
      )}
    >
      <Icon className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
      <span>{text}</span>
    </p>
  );
}

interface EntryActions {
  onEdit: (entry: BankEntry) => void;
  onDelete: (entry: BankEntry) => void;
}

function EntryMenu({ entry, label, small = false, onEdit, onDelete }: EntryActions & { entry: BankEntry; label: string; small?: boolean }) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label={label}
        className={cn(
          "flex shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-surface-variant hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          small ? "h-7 w-7" : "h-8 w-8",
        )}
      >
        <MoreVertical className={small ? "h-3.5 w-3.5" : "h-4 w-4"} aria-hidden />
      </DropdownMenuTrigger>
      <DropdownMenuContent>
        <DropdownMenuItem onSelect={() => onEdit(entry)}>
          <Pencil className="h-4 w-4" aria-hidden /> Edit
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem destructive onSelect={() => onDelete(entry)}>
          <Trash2 className="h-4 w-4" aria-hidden /> Delete
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function Chips({ tags }: { tags: string[] }) {
  return (
    <ul className="mt-3 flex flex-wrap gap-1.5" aria-label="Technologies">
      {tags.map((t, i) => (
        <li key={`${t}-${i}`} className="rounded-sm bg-surface-variant px-2 py-0.5 text-xs text-foreground">
          {t}
        </li>
      ))}
    </ul>
  );
}

function metaLine(entry: BankEntry): string {
  if (entry.kind === "role") {
    return joinTruthy([entry.organization, entry.location, dateRange(entry.start_date, entry.end_date)], " · ");
  }
  if (entry.kind === "education") return joinTruthy([entry.organization, formatMonth(entry.end_date)], " · ");
  return "";
}

/** True when two entries show the same provenance line (source, note, and date), so the second needn't repeat it. */
function sameSource(a: BankEntry, b: BankEntry): boolean {
  const pa = provenance(a);
  const pb = provenance(b);
  return pa.text === pb.text && pa.fromAnswer === pb.fromAnswer;
}

/** A fact shown inside the card of the entry it's attached to. */
function NestedFact({ fact, showProvenance, ...actions }: EntryActions & { fact: BankEntry; showProvenance: boolean }) {
  return (
    <div className="mt-3 rounded-md bg-surface-variant px-3 py-2.5">
      <div className="flex items-start justify-between gap-3">
        <p className="min-w-0 text-sm text-foreground">
          <span className="mr-2 text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">Fact</span>
          {factText(fact)}
        </p>
        <EntryMenu entry={fact} label={`Options for fact: ${fact.title}`} small {...actions} />
      </div>
      {showProvenance && <ProvenanceLine entry={fact} className="mt-1" />}
    </div>
  );
}

interface BankEntryCardProps extends EntryActions {
  entry: BankEntry;
  /** Facts attached to this entry, shown inside its card. */
  facts?: BankEntry[];
  /** For a fact: the title of the entry it's about. */
  about?: string;
}

/** One role, project, education entry, or standalone fact. Not a link, so no hover lift (like the Account cards). */
export function BankEntryCard({ entry, facts = [], about, onEdit, onDelete }: BankEntryCardProps) {
  const titleId = `bank-entry-${entry.id}-title`;
  const isFact = entry.kind === "fact";
  const meta = isFact ? (about ? `About ${about}` : "") : metaLine(entry);
  const detail = entry.detail?.trim();
  const bullets = entry.bullets ?? [];
  const tags = entry.tags ?? [];
  return (
    <Card role="article" aria-labelledby={titleId} className="p-5">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <h3 id={titleId} className="font-display text-lg font-semibold text-foreground">
            {entry.title}
          </h3>
          {meta && <p className="mt-0.5 text-sm text-muted-foreground">{meta}</p>}
        </div>
        <EntryMenu entry={entry} label={`Options for ${entry.title}`} onEdit={onEdit} onDelete={onDelete} />
      </div>
      {detail && <p className="mt-2 whitespace-pre-line text-sm leading-relaxed text-foreground">{detail}</p>}
      {bullets.length > 0 && (
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm leading-relaxed text-foreground">
          {bullets.map((b, i) => (
            <li key={i}>{b}</li>
          ))}
        </ul>
      )}
      {tags.length > 0 && <Chips tags={tags} />}
      {facts.map((fact) => (
        <NestedFact key={fact.id} fact={fact} showProvenance={!sameSource(fact, entry)} onEdit={onEdit} onDelete={onDelete} />
      ))}
      <div className="my-3.5 h-px bg-border" />
      <ProvenanceLine entry={entry} />
    </Card>
  );
}

/** Every skill in one card, as chips; selecting one opens its edit dialog (where it came from, edit, delete). */
export function SkillsCard({ skills, onEdit }: { skills: BankEntry[]; onEdit: (entry: BankEntry) => void }) {
  const anyAnswer = skills.some((s) => provenance(s).fromAnswer);
  const Hint = anyAnswer ? MessageSquare : Info;
  return (
    <Card className="px-5 py-4">
      <ul className="flex flex-wrap gap-1.5" aria-label="Skills">
        {skills.map((s) => {
          const fromAnswer = provenance(s).fromAnswer;
          return (
            <li key={s.id}>
              <button
                type="button"
                onClick={() => onEdit(s)}
                className={cn(
                  "inline-flex items-center gap-1 rounded-sm px-2 py-1 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  fromAnswer
                    ? "bg-surface ring-1 ring-inset ring-input-border hover:bg-surface-variant"
                    : "bg-surface-variant hover:bg-border",
                )}
              >
                {fromAnswer && <MessageSquare className="h-3 w-3" aria-hidden />}
                {s.title}
                {/* The space is its own text node (a flex container doesn't draw it), so the name reads
                    "Terraform (from your answer)". */}
                {fromAnswer && (
                  <>
                    {" "}
                    <span className="sr-only">(from your answer)</span>
                  </>
                )}
              </button>
            </li>
          );
        })}
      </ul>
      <p className="mt-3 flex items-start gap-1.5 text-[13px] leading-snug text-muted-foreground">
        <Hint className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
        <span>
          {anyAnswer ? "Skills with a speech bubble came from your answers. " : ""}Select a skill to see or edit where it
          came from.
        </span>
      </p>
    </Card>
  );
}
