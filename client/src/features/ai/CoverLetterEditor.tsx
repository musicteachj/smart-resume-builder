import { Check, Copy, Download, RefreshCw } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { useFormContext } from "react-hook-form";

import { useGenerateCoverLetter } from "@/api/generated/ai/ai";
import { useCreateCoverLetter, usePatchCoverLetter } from "@/api/generated/cover-letters/cover-letters";
import type { CoverLetter, ResumeContent } from "@/api/generated/model";
import { Button } from "@/components/ui/Button";
import { FileControl } from "@/components/ui/FileControl";
import { Input } from "@/components/ui/Input";
import { Label } from "@/components/ui/Label";
import { Textarea } from "@/components/ui/Textarea";
import { useDiscardConfirm } from "@/components/ui/useDiscardConfirm";
import type { EditorValues } from "@/features/editor/editorSchema";
import { downloadBlob, safeFileName } from "@/lib/download";
import { extractFileText } from "@/lib/extractFileText";

import { aiErrorMessage } from "./aiError";
import { applyAiUsage } from "./aiUsage";
import { defaultCoverLetterTitle } from "./coverLetters";

interface Props {
  resumeId: string;
  /** null = create a new letter; otherwise edit this one. */
  letter: CoverLetter | null;
  /** Parent invalidates the list + returns to it. */
  onSaved: () => void;
  onBack: () => void;
  /** Reports whether there are unsaved changes, so the parent can guard closing. */
  onDirtyChange?: (dirty: boolean) => void;
}

/** Generate a new cover letter from a JD, or edit an existing saved one, then save it. */
export function CoverLetterEditor({ resumeId, letter, onSaved, onBack, onDirtyChange }: Props) {
  const { getValues } = useFormContext<EditorValues>();
  const gen = useGenerateCoverLetter();
  const create = useCreateCoverLetter();
  const patch = usePatchCoverLetter();

  const [jd, setJd] = useState(letter?.job_description ?? "");
  const [title, setTitle] = useState(letter?.title ?? defaultCoverLetterTitle(getValues("title")));
  const [body, setBody] = useState<string | null>(letter?.body ?? null);
  const [error, setError] = useState("");
  const [reading, setReading] = useState(false);
  const [fileName, setFileName] = useState("");
  const jdId = useId();
  const titleId = useId();
  const bodyId = useId();
  const [copied, setCopied] = useState(false);
  // The last body that came from the server or the AI, to tell hand edits apart.
  const [baseline, setBaseline] = useState<string | null>(letter?.body ?? null);

  const discardBack = useDiscardConfirm({
    title: "Discard changes?",
    description: "This cover letter has unsaved changes. You'll lose them if you go back.",
  });
  const discardEdits = useDiscardConfirm({
    title: "Replace your edits?",
    description: "Regenerating replaces the letter, including the edits you've made to it.",
    confirmLabel: "Regenerate",
  });

  // Unsaved: a generation in flight, a new letter's generated body, or edits to a saved letter.
  const dirty =
    gen.isPending || (letter ? body !== letter.body || title !== letter.title : body !== null);

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);
  // Clear the parent's flag when the editor goes away (saved or backed out).
  useEffect(() => () => onDirtyChange?.(false), [onDirtyChange]);

  const readFile = async (file: File | undefined) => {
    if (!file) return;
    setError("");
    setReading(true);
    try {
      setJd(await extractFileText(file));
      setFileName(file.name);
    } catch (err) {
      setFileName("");
      setError(err instanceof Error ? err.message : aiErrorMessage(err));
    } finally {
      setReading(false);
    }
  };

  const generate = async () => {
    setError("");
    try {
      const res = await gen.mutateAsync({
        data: { content: getValues("content") as unknown as ResumeContent, job_description: jd },
      });
      applyAiUsage(res.ai_usage);
      setBody(res.cover_letter);
      setBaseline(res.cover_letter);
    } catch (err) {
      setError(aiErrorMessage(err));
    }
  };

  const save = async () => {
    setError("");
    try {
      if (letter) {
        await patch.mutateAsync({ id: letter.id, data: { title, body: body ?? "", job_description: jd } });
      } else {
        await create.mutateAsync({ data: { resume: resumeId, title, body: body ?? "", job_description: jd } });
      }
      onSaved();
    } catch (err) {
      setError(aiErrorMessage(err));
    }
  };

  const copy = async () => {
    await navigator.clipboard.writeText(body ?? "");
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  const download = () => {
    downloadBlob(
      `${safeFileName(title)}.txt`,
      new Blob([body ?? ""], { type: "text/plain;charset=utf-8" }),
    );
  };

  // New letter, before generation: job-description input.
  if (body === null) {
    return (
      <div className="space-y-4">
        <FileControl
          ariaLabel="Upload job description file"
          onFile={(f) => void readFile(f)}
          fileName={fileName}
          reading={reading}
        />
        <div className="text-center text-xs text-muted-foreground">or paste below</div>
        <div>
          <Label htmlFor={jdId}>Job description</Label>
          <Textarea
            id={jdId}
            value={jd}
            onChange={(e) => {
              setJd(e.target.value);
              setFileName(""); // the text is the user's now, not the file's
            }}
            rows={9}
            placeholder="Paste the full job description here…"
          />
        </div>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <div className="flex items-center justify-end gap-2">
          {/* The reading status shows once, inside the file control. */}
          <span className="mr-auto text-xs text-muted-foreground">
            {!reading && "Uses 1 of your daily AI credits."}
          </span>
          <Button variant="ghost" size="sm" onClick={onBack} disabled={gen.isPending}>Back</Button>
          <Button size="sm" onClick={() => void generate()} loading={gen.isPending} disabled={reading || jd.trim().length < 20}>
            Generate
          </Button>
        </div>
      </div>
    );
  }

  // Have a body (generated or existing): title + editable body + save/export.
  const saving = create.isPending || patch.isPending;
  const canRegenerate = jd.trim().length >= 20;
  return (
    <div className="space-y-4">
      <div>
        <Label htmlFor={titleId}>Title</Label>
        <Input id={titleId} value={title} onChange={(e) => setTitle(e.target.value)} />
      </div>
      <div>
        <Label htmlFor={bodyId}>Cover letter</Label>
        <Textarea id={bodyId} value={body} onChange={(e) => setBody(e.target.value)} rows={16} />
      </div>
      {letter && jd && (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">Job description</summary>
          <p className="mt-2 whitespace-pre-wrap">{jd}</p>
        </details>
      )}
      {canRegenerate && (
        <p className="text-xs text-muted-foreground">Regenerating uses 1 of your daily AI credits.</p>
      )}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-4">
        <div className="flex items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => discardBack.confirm(dirty, onBack)}
            disabled={saving || gen.isPending}
          >
            Back
          </Button>
          {canRegenerate && (
            <Button
              variant="ghost"
              size="sm"
              className="gap-1.5"
              onClick={() => discardEdits.confirm(body !== baseline, () => void generate())}
              loading={gen.isPending}
              disabled={saving}
            >
              <RefreshCw className="h-4 w-4" /> Regenerate
            </Button>
          )}
        </div>
        <div className="flex gap-2">
          <Button variant="secondary" size="sm" className="gap-1.5" onClick={() => void copy()}>
            {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
            {copied ? "Copied" : "Copy"}
          </Button>
          <Button variant="secondary" size="sm" className="gap-1.5" onClick={download}>
            <Download className="h-4 w-4" /> Download .txt
          </Button>
          <Button
            size="sm"
            onClick={() => void save()}
            loading={saving}
            disabled={gen.isPending || !body.trim() || !title.trim()}
          >
            Save
          </Button>
        </div>
      </div>
      {discardBack.dialog}
      {discardEdits.dialog}
    </div>
  );
}
