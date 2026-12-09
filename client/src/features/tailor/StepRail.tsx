import { AlertTriangle, Check, ChevronDown, CircleDot, Minus, Pause } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { Spinner } from "@/components/ui/Spinner";
import { shortDate } from "@/features/bank/provenance";
import { cn } from "@/lib/utils";

import type { ItemState, Rail, RailItem } from "./railState";
import type { Job } from "./useTailorRun";

/** Read after the label, so the state isn't carried by the icon alone (unless the visible line already says it). */
const STATE_WORDS: Record<ItemState, string> = {
  waiting: "not started",
  running: "in progress",
  paused: "waiting for you",
  held: "paused",
  done: "done",
  skipped: "skipped",
  interrupted: "interrupted",
};

function StepIcon({ state }: { state: ItemState }) {
  const circle = "flex h-5 w-5 shrink-0 items-center justify-center rounded-full";
  switch (state) {
    case "done":
      return (
        <span className={cn(circle, "bg-success/10")}>
          <Check className="h-3 w-3 text-success" aria-hidden />
        </span>
      );
    case "running":
      return <Spinner className="h-5 w-5 shrink-0 p-0.5 text-foreground" />;
    case "paused":
      return <CircleDot className="h-5 w-5 shrink-0 text-foreground" aria-hidden />;
    case "held":
      return (
        <span className={cn(circle, "border border-input-border")}>
          <Pause className="h-3 w-3 text-muted-foreground" aria-hidden />
        </span>
      );
    case "interrupted":
      return <AlertTriangle className="h-5 w-5 shrink-0 p-0.5 text-warning" aria-hidden />;
    case "skipped":
      return (
        <span className={cn(circle, "border border-input-border")}>
          <Minus className="h-3 w-3 text-muted-foreground" aria-hidden />
        </span>
      );
    default:
      return <span className={cn(circle, "border border-dashed border-input-border")} aria-hidden />;
  }
}

/** The six steps with their state and latest line. */
export function StepList({ items }: { items: RailItem[] }) {
  return (
    <ol className="space-y-1">
      {items.map((item) => {
        const active =
          item.state === "running" || item.state === "paused" || item.state === "held" || item.state === "interrupted";
        // "Waiting for you", "Interrupted", "Paused": the line below already says the state, so it isn't said twice.
        const status = STATE_WORDS[item.state];
        const said = item.summary.toLowerCase() === status;
        return (
          <li
            key={item.key}
            aria-current={active ? "step" : undefined}
            className={cn("flex gap-3 rounded-md px-2 py-2", active && "bg-surface-variant")}
          >
            <span className="mt-px">
              <StepIcon state={item.state} />
            </span>
            <span className="min-w-0">
              <span
                className={cn(
                  "block text-sm",
                  item.state === "waiting" ? "text-muted-foreground" : "font-semibold text-foreground",
                )}
              >
                {said ? (
                  item.label
                ) : (
                  // One text for screen readers ("Find gaps, done"), so no stray space comes before the comma.
                  <>
                    <span className="sr-only">{`${item.label}, ${status}`}</span>
                    <span aria-hidden>{item.label}</span>
                  </>
                )}
              </span>
              {item.summary && <span className="block text-[13px] leading-snug text-muted-foreground">{item.summary}</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

/** The rail before a run: what the six steps are. */
export function HowItWorks({ items }: { items: RailItem[] }) {
  return (
    <div>
      <h2 className="font-display text-lg font-semibold text-foreground">How it works</h2>
      <p className="mb-4 mt-1 text-[13px] leading-relaxed text-muted-foreground">
        Six steps. It stops to ask you instead of guessing.
      </p>
      <StepList items={items} />
    </div>
  );
}

/** The posting's first line with text, trimmed and cut to a length that fits the rail. */
function firstLine(text: string, max = 80): string {
  const line = text.split("\n").find((l) => l.trim())?.trim() ?? "";
  return line.length > max ? `${line.slice(0, max - 1).trimEnd()}…` : line;
}

/** The posting the run tailors to, with a read-only view of its text. Until the run reports the posting's title (the
 * first step of a fresh run), its first line stands in. */
export function PostingHeader({ job }: { job: Job | null }) {
  const [open, setOpen] = useState(false);
  if (!job) return null;
  const pasted = job.createdAt ? shortDate(job.createdAt) : "";
  const title = job.title || firstLine(job.description);
  return (
    <div className="mb-4 px-2">
      <h2 className="font-sans text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">
        Job posting
      </h2>
      {title && (
        <p className={cn("mt-1 text-sm font-semibold text-foreground", !job.title && "truncate")}>{title}</p>
      )}
      <p className="mt-0.5 text-xs text-muted-foreground">
        {pasted && <>Pasted {pasted} · </>}
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label="View the job posting"
          className="rounded-sm underline underline-offset-2 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          View
        </button>
      </p>
      <Modal open={open} onOpenChange={setOpen} size="lg" title="Job posting" description={job.title || undefined}>
        <p className="whitespace-pre-wrap text-sm leading-relaxed text-foreground">{job.description}</p>
      </Modal>
    </div>
  );
}

/** Below 1024px there is no rail: "Step N of 6" with that step's line, a six-part bar, and the full list on demand. */
export function CompactProgress({ rail }: { rail: Rail }) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const { headline, detail } = rail.progress;

  return (
    <section aria-label="Progress" className="border-b border-border px-6 py-4 lg:hidden">
      <div className="flex items-start justify-between gap-4">
        <p className="min-w-0 text-[13px] text-muted-foreground">
          <span className="font-semibold text-foreground">{headline}</span>
          {detail && <> · {detail}</>}
        </p>
        <Button
          variant="ghost"
          size="sm"
          aria-expanded={open}
          aria-controls={listId}
          onClick={() => setOpen((o) => !o)}
          className="shrink-0"
        >
          All steps
          <ChevronDown
            className={cn("h-4 w-4 transition-transform duration-200 motion-reduce:transition-none", open && "rotate-180")}
            aria-hidden
          />
        </Button>
      </div>
      <div className="mt-3 grid grid-cols-6 gap-1.5" aria-hidden>
        {rail.items.map((item, i) => (
          <span
            key={item.key}
            className={cn(
              "h-1 rounded-full",
              item.state === "done" || item.state === "skipped"
                ? "bg-foreground"
                : i === rail.current
                  ? "bg-muted-foreground"
                  : "bg-border",
            )}
          />
        ))}
      </div>
      <div id={listId} hidden={!open} className="mt-3">
        {open && <StepList items={rail.items} />}
      </div>
    </section>
  );
}
