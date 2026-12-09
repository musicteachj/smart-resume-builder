import { useId } from "react";

import { Spinner } from "@/components/ui/Spinner";

/**
 * One styled control around a real, visually hidden file input: the input keeps its keyboard and screen-reader
 * behavior (and its name), and the control shows its focus ring. `relative` keeps the hidden input inside the
 * control so it can't create a page-level scroll.
 */
export function FileControl({
  ariaLabel,
  onFile,
  fileName,
  reading = false,
  placeholder = "PDF or DOCX",
  accept = ".pdf,.docx",
}: {
  /** The input's accessible name. */
  ariaLabel: string;
  onFile: (file: File | undefined) => void;
  fileName?: string;
  reading?: boolean;
  placeholder?: string;
  accept?: string;
}) {
  const hintId = useId();
  return (
    <label className="relative inline-flex h-9 max-w-full cursor-pointer items-center gap-3 rounded-md border border-input-border bg-surface px-3 text-sm hover:bg-surface-variant has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring has-[:focus-visible]:ring-offset-2 has-[:focus-visible]:ring-offset-background">
      <input
        type="file"
        accept={accept}
        aria-label={ariaLabel}
        aria-describedby={hintId}
        onChange={(e) => {
          onFile(e.target.files?.[0]);
          // Clear it so picking the same file again (after an error, say) still fires a change.
          e.target.value = "";
        }}
        className="sr-only"
      />
      <span className="shrink-0 font-semibold text-foreground">Choose file</span>
      <span id={hintId} className="flex min-w-0 items-center gap-2 text-[13px] text-muted-foreground">
        {reading ? (
          <>
            <Spinner /> Reading file…
          </>
        ) : (
          <span className="truncate">{fileName || placeholder}</span>
        )}
      </span>
    </label>
  );
}
