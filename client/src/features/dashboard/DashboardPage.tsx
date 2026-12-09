import { useQueryClient } from "@tanstack/react-query";
import { FileText, Plus, Upload } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import type { ResumeList } from "@/api/generated/model";
import {
  getListResumesQueryKey,
  useCreateResume,
  useDeleteResume,
  useDuplicateResume,
  useListResumes,
} from "@/api/generated/resumes/resumes";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Spinner } from "@/components/ui/Spinner";
import { fieldErrors } from "@/lib/apiError";
import { useAuthStore } from "@/stores/auth";

import { ImportResumeModal } from "./ImportResumeModal";
import { ResumeCard } from "./ResumeCard";
import { MAIN_CONTENT_ID } from "@/components/layout/SkipLink";

export function DashboardPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const user = useAuthStore((s) => s.user);

  const { data: resumes, isLoading } = useListResumes();
  const createResume = useCreateResume();
  const duplicateResume = useDuplicateResume();
  const deleteResume = useDeleteResume();
  const [toDelete, setToDelete] = useState<ResumeList | null>(null);
  // Covers the delete and the list refresh after it (the dialog stays open for both).
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [importOpen, setImportOpen] = useState(false);
  // Why a new or duplicated resume was refused (for guests, the demo limit).
  const [createError, setCreateError] = useState("");

  const refreshList = () =>
    queryClient.invalidateQueries({ queryKey: getListResumesQueryKey() });

  const handleCreate = async () => {
    setCreateError("");
    try {
      const created = await createResume.mutateAsync({
        data: {
          title: "Untitled resume",
          template: "classic",
          content: {
            // A guest's name ("Demo guest") and email are placeholders, not theirs.
            personalInfo: user?.is_guest
              ? { name: "", email: "" }
              : { name: user?.name ?? "", email: user?.email ?? "" },
            summary: "",
            workExperience: [],
            education: [],
            skills: [],
            projects: [],
          },
        },
      });
      navigate(`/resumes/${created.id}`);
    } catch (err) {
      setCreateError(fieldErrors(err).detail ?? "We couldn't create a resume. Please try again.");
    }
  };

  const handleDuplicate = async (id: string) => {
    setCreateError("");
    try {
      await duplicateResume.mutateAsync({ id });
      await refreshList();
    } catch (err) {
      setCreateError(fieldErrors(err).detail ?? "We couldn't create a resume. Please try again.");
    }
  };

  const handleConfirmDelete = async () => {
    if (!toDelete || deleting) return;
    setDeleting(true);
    setDeleteError("");
    try {
      await deleteResume.mutateAsync({ id: toDelete.id });
      // Close only once the card is gone, so the dialog's focus return sees its opener is
      // gone and moves focus to <main> rather than to a button about to unmount.
      await refreshList();
      setToDelete(null);
    } catch (err) {
      // Keep the dialog open with the reason, so the user can retry or cancel.
      setDeleteError(fieldErrors(err).detail ?? "We couldn't delete this resume. Please try again.");
    } finally {
      setDeleting(false);
    }
  };

  const list = resumes ?? [];

  return (
    <main id={MAIN_CONTENT_ID} tabIndex={-1} className="mx-auto max-w-6xl px-6 py-10 focus:outline-none">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="font-display text-4xl font-semibold text-foreground">Your resumes</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {isLoading
              ? "Loading…"
              : list.length === 0
                ? "No resumes yet"
                : `${list.length} resume${list.length > 1 ? "s" : ""}`}
          </p>
        </div>
        {list.length > 0 && (
          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={() => setImportOpen(true)} className="gap-2">
              <Upload className="h-4 w-4" /> Import resume
            </Button>
            <Button onClick={handleCreate} loading={createResume.isPending} className="gap-2">
              <Plus className="h-4 w-4" /> New resume
            </Button>
          </div>
        )}
      </div>

      {createError && (
        <p role="alert" className="mt-4 rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {createError}
        </p>
      )}

      {isLoading ? (
        <div className="mt-16 flex justify-center">
          <Spinner className="h-6 w-6 text-muted-foreground" />
        </div>
      ) : list.length === 0 ? (
        <Card className="mt-8 flex flex-col items-center px-6 py-20 text-center">
          <span className="flex h-14 w-14 items-center justify-center rounded-xl bg-surface-variant text-muted-foreground">
            <FileText className="h-6 w-6" aria-hidden />
          </span>
          <h2 className="mt-5 font-display text-2xl font-semibold text-foreground">
            Create your first resume
          </h2>
          <p className="mt-2 max-w-sm text-muted-foreground">
            Start from a clean editorial template, then let AI help you tailor it to any role and
            sharpen every bullet.
          </p>
          <div className="mt-6 flex items-center gap-2">
            <Button variant="secondary" onClick={() => setImportOpen(true)} className="gap-2">
              <Upload className="h-4 w-4" /> Import resume
            </Button>
            <Button onClick={handleCreate} loading={createResume.isPending} className="gap-2">
              <Plus className="h-4 w-4" /> New resume
            </Button>
          </div>
        </Card>
      ) : (
        <div className="mt-8 grid grid-cols-1 gap-5 md:grid-cols-2 lg:grid-cols-3">
          {list.map((resume) => (
            <ResumeCard
              key={resume.id}
              resume={resume}
              onDuplicate={() => handleDuplicate(resume.id)}
              onDelete={() => setToDelete(resume)}
            />
          ))}
        </div>
      )}

      <ConfirmDialog
        open={toDelete !== null}
        onOpenChange={(open) => {
          if (open || deleting) return;
          setToDelete(null);
          setDeleteError("");
        }}
        error={deleteError}
        title="Delete resume?"
        description={
          toDelete
            ? `"${toDelete.title}" will be permanently deleted. This can't be undone.`
            : undefined
        }
        confirmLabel="Delete"
        destructive
        loading={deleting}
        onConfirm={handleConfirmDelete}
      />

      <ImportResumeModal open={importOpen} onOpenChange={setImportOpen} />
    </main>
  );
}
