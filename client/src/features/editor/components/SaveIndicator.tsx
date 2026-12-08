import { AlertCircle, Check } from "lucide-react";

import { Spinner } from "@/components/ui/Spinner";
import { cn } from "@/lib/utils";

import type { SaveStatus } from "../useAutosave";

/**
 * The top-bar save status: always one short line. A refused save's full reason (`detail`, for example a demo limit)
 * is too long for the bar, so `SaveErrorNotice` shows it in full under the bar and this indicator stays quiet for
 * screen readers (the notice announces it once).
 */
export function SaveIndicator({ status, detail }: { status: SaveStatus; detail?: string | null }) {
  const map = {
    saved: { icon: <Check className="h-3.5 w-3.5" />, text: "Saved", className: "text-muted-foreground" },
    saving: { icon: <Spinner className="h-3.5 w-3.5" />, text: "Saving…", className: "text-muted-foreground" },
    unsaved: { icon: null, text: "Unsaved changes", className: "text-muted-foreground" },
    retrying: { icon: <Spinner className="h-3.5 w-3.5" />, text: "Couldn't save, retrying…", className: "text-warning" },
    error: { icon: <AlertCircle className="h-3.5 w-3.5" />, text: "Couldn't save", className: "text-destructive" },
  }[status];
  const announcedElsewhere = status === "error" && !!detail;

  return (
    <span
      className={cn("inline-flex max-w-[32ch] shrink-0 items-center gap-1.5 whitespace-nowrap text-xs", map.className)}
      aria-live={announcedElsewhere ? "off" : "polite"}
    >
      {map.icon}
      <span className="truncate">{map.text}</span>
    </span>
  );
}

/** The full reason a save was refused, under the top bar, until a save succeeds. Announced once as an alert. */
export function SaveErrorNotice({ status, detail }: { status: SaveStatus; detail?: string | null }) {
  if (status !== "error" || !detail) return null;
  return (
    <p
      role="alert"
      className="flex items-start gap-2 border-b border-destructive/30 bg-destructive/5 px-4 py-2 text-sm text-destructive"
    >
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      {detail}
    </p>
  );
}
