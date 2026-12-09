import { useQueryClient } from "@tanstack/react-query";
import { Copy, Download, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { useParams } from "react-router-dom";

import {
  getListCoverLettersQueryKey,
  useDeleteCoverLetter,
  useListCoverLetters,
} from "@/api/generated/cover-letters/cover-letters";
import type { CoverLetter } from "@/api/generated/model";
import { Button } from "@/components/ui/Button";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Modal } from "@/components/ui/Modal";
import { Spinner } from "@/components/ui/Spinner";
import { fieldErrors } from "@/lib/apiError";
import { downloadBlob, safeFileName } from "@/lib/download";

import { CoverLetterEditor } from "./CoverLetterEditor";

/** Manage a resume's saved cover letters: list, open/edit, generate new, delete. */
export function CoverLettersModal({ onClose }: { onClose: () => void }) {
  const { id: resumeId = "" } = useParams<{ id: string }>();
  const qc = useQueryClient();
  const list = useListCoverLetters({ resume: resumeId });
  const del = useDeleteCoverLetter();

  const [view, setView] = useState<"list" | "editor">("list");
  const [editing, setEditing] = useState<CoverLetter | null>(null);
  const [pendingDelete, setPendingDelete] = useState<CoverLetter | null>(null);
  const [deleting, setDeleting] = useState(false); // the delete plus the list refresh
  const [deleteError, setDeleteError] = useState("");
  const [editorDirty, setEditorDirty] = useState(false);

  const invalidate = () =>
    qc.invalidateQueries({ queryKey: getListCoverLettersQueryKey({ resume: resumeId }) });

  const open = (letter: CoverLetter | null) => {
    setEditing(letter);
    setView("editor");
  };

  const showList = () => setView("list");

  const confirmDelete = async () => {
    if (!pendingDelete || deleting) return;
    setDeleting(true);
    setDeleteError("");
    try {
      await del.mutateAsync({ id: pendingDelete.id });
      // Close only once the row is gone, so focus returns into this modal rather than to
      // the row's Delete button just before it unmounts.
      await invalidate();
      setPendingDelete(null);
    } catch (err) {
      // Keep the dialog open with the reason, so the user can retry or cancel.
      setDeleteError(fieldErrors(err).detail ?? "We couldn't delete this cover letter. Please try again.");
    } finally {
      setDeleting(false);
    }
  };

  const copy = (letter: CoverLetter) => void navigator.clipboard.writeText(letter.body);
  const download = (letter: CoverLetter) =>
    downloadBlob(`${safeFileName(letter.title)}.txt`, new Blob([letter.body], { type: "text/plain;charset=utf-8" }));

  const letters = list.data ?? [];

  return (
    <>
      <Modal
        open
        onOpenChange={(o) => {
          if (!o) onClose();
        }}
        size="lg"
        confirmDiscard={{
          when: view === "editor" && editorDirty,
          title: "Discard changes?",
          description: "You'll lose this cover letter's unsaved changes if you close.",
        }}
        title="Cover letters"
        description={
          view !== "editor"
            ? "Saved cover letters for this resume."
            : editing
              ? "Edit this saved cover letter, then save your changes."
              : "Write a cover letter for a job posting, then review and save it."
        }
      >
        {view === "editor" ? (
          <CoverLetterEditor
            resumeId={resumeId}
            letter={editing}
            onBack={showList}
            onDirtyChange={setEditorDirty}
            onSaved={() => {
              void invalidate();
              showList();
            }}
          />
        ) : (
          <div className="space-y-3">
            <div className="flex justify-end">
              <Button size="sm" className="gap-1.5" onClick={() => open(null)}>
                <Plus className="h-4 w-4" /> New cover letter
              </Button>
            </div>
            {list.isLoading ? (
              <div className="flex justify-center py-8">
                <Spinner className="h-5 w-5" />
              </div>
            ) : letters.length === 0 ? (
              <p className="py-8 text-center text-sm text-muted-foreground">
                No saved cover letters yet. Generate one to get started.
              </p>
            ) : (
              <ul className="divide-y divide-border">
                {letters.map((l) => (
                  <li key={l.id} className="flex items-center gap-3 py-2.5">
                    <button
                      type="button"
                      className="min-w-0 flex-1 rounded-md text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      onClick={() => open(l)}
                    >
                      <div className="truncate font-medium">{l.title}</div>
                      <div className="truncate text-xs text-muted-foreground">{l.body.split("\n")[0]}</div>
                    </button>
                    {/* Each row's icon buttons name their letter, so they're distinct out of context. */}
                    <Button variant="ghost" size="icon" aria-label={`Copy ${l.title}`} onClick={() => copy(l)}>
                      <Copy className="h-4 w-4" />
                    </Button>
                    <Button variant="ghost" size="icon" aria-label={`Download ${l.title}`} onClick={() => download(l)}>
                      <Download className="h-4 w-4" />
                    </Button>
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label={`Delete ${l.title}`}
                      onClick={() => setPendingDelete(l)}
                    >
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Modal>

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(o) => {
          if (o || deleting) return;
          setPendingDelete(null);
          setDeleteError("");
        }}
        title="Delete cover letter?"
        description={pendingDelete ? `"${pendingDelete.title}" will be permanently removed.` : undefined}
        confirmLabel="Delete"
        destructive
        loading={deleting}
        error={deleteError}
        onConfirm={() => void confirmDelete()}
      />
    </>
  );
}
