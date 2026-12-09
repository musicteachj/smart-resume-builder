import { Info } from "lucide-react";
import { useId, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import { useParseResume } from "@/api/generated/ai/ai";
import type { ResumeContent } from "@/api/generated/model";
import { useCreateResume } from "@/api/generated/resumes/resumes";
import { Button } from "@/components/ui/Button";
import { FileControl } from "@/components/ui/FileControl";
import { Label } from "@/components/ui/Label";
import { Modal } from "@/components/ui/Modal";
import { Spinner } from "@/components/ui/Spinner";
import { Textarea } from "@/components/ui/Textarea";
import { useDiscardConfirm } from "@/components/ui/useDiscardConfirm";
import { aiErrorMessage } from "@/features/ai/aiError";
import { applyAiUsage } from "@/features/ai/aiUsage";
import { ResumeDocument } from "@/features/templates/ResumeDocument";
import { fieldErrors } from "@/lib/apiError";
import { extractFileText } from "@/lib/extractFileText";
import { useAuthStore } from "@/stores/auth";

type Step = "input" | "parsing" | "review";

const DISCARD_COPY = {
  title: "Discard imported resume?",
  description: "You'll lose the parsed resume and need to import it again. AI credits already used aren't refunded.",
};

export function ImportResumeModal({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const navigate = useNavigate();
  const parse = useParseResume();
  const create = useCreateResume();
  const pasteId = useId();
  const [step, setStep] = useState<Step>("input");
  const [file, setFile] = useState<File | null>(null);
  const [pasted, setPasted] = useState("");
  const [error, setError] = useState("");
  const [parsedContent, setParsedContent] = useState<ResumeContent | null>(null);
  // Bumped on reset so a parse that finishes after the user discarded it is ignored.
  const runId = useRef(0);
  const discard = useDiscardConfirm(DISCARD_COPY);
  const isGuest = useAuthStore((s) => s.user?.is_guest === true);

  const reset = () => {
    runId.current += 1;
    setStep("input");
    setFile(null);
    setPasted("");
    setError("");
    setParsedContent(null);
  };

  const runParse = async () => {
    const run = runId.current;
    setError("");
    setStep("parsing");
    let text: string;
    try {
      text = file ? await extractFileText(file) : pasted.trim();
      if (text.length < 30) throw new Error("Add a file or paste your resume text first.");
    } catch (err) {
      // File problems (unsupported type, too large, no text) carry a user-facing message.
      // aiErrorMessage only understands API errors, so it would replace them with a generic one.
      if (run !== runId.current) return;
      setError(err instanceof Error ? err.message : String(err));
      setStep("input");
      return;
    }
    try {
      const res = await parse.mutateAsync({ data: { text } });
      applyAiUsage(res.ai_usage);
      if (run !== runId.current) return;
      setParsedContent(res.content);
      setStep("review");
    } catch (err) {
      if (run !== runId.current) return;
      setError(aiErrorMessage(err));
      setStep("input");
    }
  };

  const confirm = async () => {
    if (!parsedContent) return;
    setError("");
    try {
      const created = await create.mutateAsync({
        data: { title: "Imported resume", template: "classic", content: parsedContent },
      });
      navigate(`/resumes/${created.id}`);
    } catch (err) {
      // A guest at the resume or storage cap gets the server's reason; anything else a retry hint.
      setError(fieldErrors(err).detail ?? "We couldn't create the resume. Please try again.");
    }
  };

  return (
    <Modal
      open={open}
      onOpenChange={(o) => {
        if (!o) reset();
        onOpenChange(o);
      }}
      size="lg"
      confirmDiscard={{ when: step !== "input", ...DISCARD_COPY }}
      title="Import a resume"
      description="Upload a PDF or DOCX, or paste the text. Claude structures it, and you review it before anything is created."
    >
      {step === "review" && parsedContent ? (
        <div className="space-y-4">
          <div className="max-h-[50vh] overflow-auto rounded-md border border-border bg-white">
            {/* 816px = 8.5in Letter at 96dpi. `zoom` (unlike transform) shrinks the layout box, so nothing scrolls sideways. */}
            <div className="pointer-events-none mx-auto" style={{ width: 816, zoom: 0.62 }}>
              <ResumeDocument content={parsedContent} template="classic" />
            </div>
          </div>
          {error && (
            <p role="alert" className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
              {error}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => discard.confirm(true, reset)}>
              Start over
            </Button>
            <Button size="sm" disabled={create.isPending} onClick={confirm}>
              Open in editor
            </Button>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          {isGuest && (
            <p
              role="status"
              className="flex items-start gap-2 rounded-md border border-border bg-surface-variant px-3 py-2 text-sm text-foreground"
            >
              <Info className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
              Please don't upload a real resume.
            </p>
          )}
          <FileControl
            ariaLabel="Upload resume file"
            onFile={(f) => {
              setFile(f ?? null);
              setError("");
            }}
            fileName={file?.name}
          />
          <div className="text-center text-xs text-muted-foreground">or</div>
          <div>
            <Label htmlFor={pasteId}>Paste resume text</Label>
            <Textarea
              id={pasteId}
              placeholder="Paste your resume text here…"
              rows={6}
              // The parse in flight already chose its text (or file): an edit now would only drop the file's name.
              disabled={step === "parsing"}
              value={pasted}
              onChange={(e) => {
                setPasted(e.target.value);
                // The text is what gets parsed now, not the file (which would win): drop it, and any error about it.
                if (file) {
                  setFile(null);
                  setError("");
                }
              }}
            />
          </div>
          {error && (
            <p role="alert" className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
              {error}
            </p>
          )}
          <div className="flex items-center justify-end gap-2">
            {step === "parsing" && (
              <span className="mr-auto flex items-center gap-2 text-sm text-muted-foreground">
                <Spinner className="h-4 w-4" /> {file ? "Reading file…" : "Parsing with AI…"}
              </span>
            )}
            <Button
              size="sm"
              disabled={step === "parsing" || (!file && pasted.trim().length < 30)}
              onClick={runParse}
            >
              Parse resume
            </Button>
          </div>
        </div>
      )}
      {discard.dialog}
    </Modal>
  );
}
