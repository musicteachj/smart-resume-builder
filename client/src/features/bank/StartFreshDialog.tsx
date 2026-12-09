import { useQueryClient } from "@tanstack/react-query";
import type { AxiosError } from "axios";
import { FileText } from "lucide-react";
import { useId, useState } from "react";
import { Link } from "react-router-dom";

import {
  getBankEntriesListQueryKey,
  useBankFillFromResume,
  useBankReplaceFromResume,
} from "@/api/generated/bank/bank";
import { useListResumes } from "@/api/generated/resumes/resumes";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { Spinner } from "@/components/ui/Spinner";
import { cn } from "@/lib/utils";

import { serverErrors } from "./bankSchema";

interface StartFreshDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** "fill" copies a resume into an empty bank; "replace" deletes the bank first. */
  mode: "fill" | "replace";
  /** How many entries a replace deletes. */
  entryCount: number;
  /** A fill found the bank already has entries (filled elsewhere): the dialog closed and nothing was copied. */
  onAlreadyFilled?: () => void;
  /** The resume to preselect each time the dialog opens (the tailoring page offers its own resume). */
  defaultResumeId?: string;
}

const entries = (n: number) => `${n} ${n === 1 ? "entry" : "entries"}`;

/**
 * Pick a resume to copy into the bank (a plain copy, no AI). In "replace" mode this is also the confirmation: it says
 * what will be deleted, and nothing happens until a resume is chosen and the destructive button pressed.
 */
export function StartFreshDialog({
  open,
  onOpenChange,
  mode,
  entryCount,
  onAlreadyFilled,
  defaultResumeId,
}: StartFreshDialogProps) {
  const queryClient = useQueryClient();
  const groupId = useId();
  const resumes = useListResumes({ query: { enabled: open } });
  const fill = useBankFillFromResume();
  const replace = useBankReplaceFromResume();
  const [picked, setPicked] = useState(defaultResumeId ?? "");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const list = resumes.data ?? [];
  // A single resume is chosen for you. A preselected resume counts only while it is in the list.
  const chosen = list.some((r) => r.id === picked) ? picked : list.length === 1 ? list[0]!.id : "";

  // Each opening starts clear.
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setPicked(defaultResumeId ?? "");
      setError("");
    }
  }

  const replacing = mode === "replace";

  const handleOpenChange = (next: boolean) => {
    if (busy) return; // not mid-request
    onOpenChange(next);
  };

  const confirm = async () => {
    if (!chosen) {
      setError("Choose a resume.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const body = { data: { resume_id: chosen } };
      if (replacing) await replace.mutateAsync(body);
      else await fill.mutateAsync(body);
      await queryClient.invalidateQueries({ queryKey: getBankEntriesListQueryKey() });
      setBusy(false);
      onOpenChange(false);
    } catch (err) {
      // The bank may not be what the page shows (a 409 bank_not_empty means it filled elsewhere): show the real one.
      const refreshed = queryClient.invalidateQueries({ queryKey: getBankEntriesListQueryKey() });
      if ((err as AxiosError<{ code?: string }>)?.response?.data?.code === "bank_not_empty") {
        // Copying needs an empty bank. Close once the page has the entries (and "Start fresh"), rather than leave a
        // dialog whose button can only fail again.
        await refreshed;
        setBusy(false);
        onOpenChange(false);
        onAlreadyFilled?.();
        return;
      }
      setBusy(false);
      setError(
        serverErrors(err).form ??
          (serverErrors(err).fields.resume_id ? "That resume is gone. Choose another." : undefined) ??
          "We couldn't copy that resume. Please try again.",
      );
    }
  };

  return (
    <Modal
      open={open}
      onOpenChange={handleOpenChange}
      title={replacing ? "Start fresh from a resume?" : "Copy from a resume"}
      description={
        replacing
          ? `This deletes all ${entries(entryCount)} in your bank, including your answers and edits, then copies in the resume you choose. This can't be undone.`
          : "Copies the resume's roles, projects, education, and skills into your bank. No AI is used, and the resume isn't changed."
      }
    >
      {resumes.isLoading ? (
        <div className="flex justify-center py-6">
          <Spinner className="h-5 w-5 text-muted-foreground" />
        </div>
      ) : resumes.isError ? (
        <div className="space-y-4">
          <p role="alert" className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
            We couldn't load your resumes.
          </p>
          <div className="flex justify-end">
            <Button type="button" variant="secondary" size="sm" onClick={() => void resumes.refetch()}>
              Try again
            </Button>
          </div>
        </div>
      ) : list.length === 0 ? (
        <div className="space-y-4">
          <p className="text-sm text-foreground">You don't have a resume yet. Make or import one first, then copy it in.</p>
          <div className="flex justify-end">
            <Button asChild variant="secondary" size="sm">
              <Link to="/dashboard">Go to your resumes</Link>
            </Button>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          <fieldset>
            <legend className="mb-2 text-sm font-semibold text-foreground">
              Resume
            </legend>
            <div className="max-h-64 space-y-2 overflow-y-auto">
              {list.map((r) => (
                <label
                  key={r.id}
                  className={cn(
                    "flex cursor-pointer items-center gap-3 rounded-md border px-3 py-2.5 text-sm text-foreground hover:bg-surface-variant",
                    "has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring",
                    chosen === r.id ? "border-accent" : "border-input-border",
                  )}
                >
                  <input
                    type="radio"
                    name={`${groupId}-resume`}
                    value={r.id}
                    checked={chosen === r.id}
                    onChange={() => {
                      setPicked(r.id);
                      setError("");
                    }}
                    className="h-4 w-4 accent-accent focus-visible:outline-none"
                  />
                  <FileText className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
                  <span className="min-w-0 truncate">{r.title}</span>
                </label>
              ))}
            </div>
          </fieldset>
          {error && (
            <p role="alert" className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
              {error}
            </p>
          )}
          <div className="flex justify-end gap-3 pt-2">
            <Button type="button" variant="secondary" size="sm" onClick={() => handleOpenChange(false)} disabled={busy}>
              Cancel
            </Button>
            <Button
              type="button"
              variant={replacing ? "destructive" : "primary"}
              size="sm"
              loading={busy}
              onClick={() => void confirm()}
            >
              {replacing ? `Replace ${entries(entryCount)}` : "Copy into my bank"}
            </Button>
          </div>
        </div>
      )}
    </Modal>
  );
}
