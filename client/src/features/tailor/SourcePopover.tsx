import * as P from "@radix-ui/react-popover";
import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";

import type { BankEntry } from "@/api/generated/model";
import { ProvenanceLine } from "@/features/bank/BankEntryCard";
import { factText, kindLabel } from "@/features/bank/kinds";

/** How a source reads in its marker's name and its popover: a fact by what it says, the rest by title. */
function sourceName(entry: BankEntry): string {
  if (entry.kind === "fact") return factText(entry);
  return entry.organization ? `${entry.title}, ${entry.organization}` : entry.title;
}

const capitalized = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** How long a hover peek waits after the pointer leaves, so it can cross the gap onto the popover (WCAG 1.4.13). */
const CLOSE_DELAY_MS = 120;

/**
 * A numbered source marker in the result preview. Hovering or focusing it shows the bank entry it cites (a peek
 * that leaves focus where it is, stays open while the pointer is over it, and puts nothing in the Tab order); a click
 * or Enter pins it open and moves focus in, so the link can be reached; Esc or Tab closes it and returns focus to the
 * marker. Markers live only in this preview, never in the saved resume.
 */
export function SourcePopover({ n, entry }: { n: number; entry: BankEntry | undefined }) {
  const [mode, setMode] = useState<"peek" | "pinned" | null>(null);
  const marker = useRef<HTMLButtonElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const link = useRef<HTMLAnchorElement>(null);
  const titleId = useId();
  // The pointer is over the marker or the peek, which keeps a peek open after the marker loses focus.
  const hovered = useRef(false);
  // Esc returns focus to the marker; that focus must not open a peek again.
  const escaped = useRef(false);
  const returning = useRef(false);
  const closeTimer = useRef<number | undefined>(undefined);

  useEffect(() => {
    if (mode === "pinned") (link.current ?? content.current)?.focus();
    // A closed popover's content is gone, and may have taken the pointer's leave event with it.
    if (mode === null) hovered.current = false;
  }, [mode]);
  useEffect(() => () => window.clearTimeout(closeTimer.current), []);

  const cancelClose = () => window.clearTimeout(closeTimer.current);
  const peek = () => {
    cancelClose();
    setMode((m) => m ?? "peek");
  };
  const unpeek = () => setMode((m) => (m === "peek" ? null : m));
  const unpeekSoon = () => {
    cancelClose();
    closeTimer.current = window.setTimeout(unpeek, CLOSE_DELAY_MS);
  };
  const pointerIn = () => {
    hovered.current = true;
    peek();
  };
  const pointerOut = () => {
    hovered.current = false;
    unpeekSoon();
  };
  /** Close and put focus back on the marker (without opening a peek again). */
  const closeToMarker = () => {
    returning.current = true;
    marker.current?.focus();
    setMode(null);
  };

  return (
    <P.Root open={mode !== null} onOpenChange={(open) => !open && setMode(null)}>
      <P.Anchor asChild>
        <button
          ref={marker}
          type="button"
          aria-label={`Source ${n}: ${entry ? sourceName(entry) : "no longer in your bank"}`}
          aria-haspopup="dialog"
          aria-expanded={mode !== null}
          onPointerEnter={pointerIn}
          onPointerLeave={pointerOut}
          onFocus={() => {
            if (returning.current) returning.current = false;
            else peek();
          }}
          // Focus leaving for the next stop (Tab, or a click elsewhere) closes a peek at once, unless it moves into
          // the popover (a pin, or a click on the peek) or the pointer still holds the peek open.
          onBlur={(e) => {
            if (content.current?.contains(e.relatedTarget as Node | null) || hovered.current) return;
            cancelClose();
            unpeek();
          }}
          onClick={() => setMode((m) => (m === "pinned" ? null : "pinned"))}
          className="ml-1 inline-flex h-[15px] min-w-[15px] items-center justify-center rounded-[3px] border border-input-border px-[3px] align-[1px] text-[9.5px] leading-none text-foreground hover:bg-surface-variant focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {n}
        </button>
      </P.Anchor>
      <P.Portal>
        <P.Content
          ref={content}
          tabIndex={-1}
          aria-labelledby={titleId}
          side="top"
          align="start"
          sideOffset={6}
          collisionPadding={12}
          // A peek leaves focus on the marker; a pin moves it in (the effect above).
          onOpenAutoFocus={(e) => e.preventDefault()}
          onPointerEnter={() => {
            hovered.current = true;
            cancelClose();
          }}
          onPointerLeave={pointerOut}
          // The content is portalled to the end of the page, so Tab would leave the page's order: go back instead.
          onKeyDown={(e) => {
            if (e.key !== "Tab") return;
            e.preventDefault();
            closeToMarker();
          }}
          onEscapeKeyDown={() => {
            escaped.current = true;
          }}
          // The marker is outside the content: pressing it again toggles, rather than closing and reopening.
          onInteractOutside={(e) => {
            if (marker.current?.contains(e.target as Node)) e.preventDefault();
          }}
          onCloseAutoFocus={(e) => {
            e.preventDefault();
            if (!escaped.current) return;
            escaped.current = false;
            if (document.activeElement !== marker.current) {
              returning.current = true;
              marker.current?.focus();
            }
          }}
          className="z-dropdown w-72 rounded-lg border border-border bg-surface p-3 text-foreground shadow-medium focus:outline-none motion-safe:data-[state=open]:animate-fade-in-up-fast"
        >
          <p id={titleId} className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">
            Source {n}
          </p>
          {entry ? (
            <>
              <p className="mt-1.5 text-sm font-semibold">{capitalized(kindLabel(entry.kind))}</p>
              <p className="mt-0.5 text-sm">{entry.kind === "fact" ? `"${sourceName(entry)}"` : sourceName(entry)}</p>
              <ProvenanceLine entry={entry} className="mt-1.5" />
              <Link
                ref={link}
                to="/bank"
                // A peek is only a preview: its link joins the Tab order once the popover is pinned.
                tabIndex={mode === "pinned" ? undefined : -1}
                className="mt-2 inline-block rounded-sm text-[13px] font-medium underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                Open in experience bank
              </Link>
            </>
          ) : (
            <p className="mt-1.5 text-sm">This entry is no longer in your bank.</p>
          )}
        </P.Content>
      </P.Portal>
    </P.Root>
  );
}
