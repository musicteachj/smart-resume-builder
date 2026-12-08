import { FileText, Gauge, Mail, Sparkles, Target } from "lucide-react";
import { useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { Button } from "@/components/ui/Button";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/DropdownMenu";
import { useEditorSession } from "@/features/editor/EditorSession";
import { useAuthStore } from "@/stores/auth";

import { AtsHealthModal } from "./AtsHealthModal";
import { CoverLettersModal } from "./CoverLettersModal";
import { GenerateSummaryModal } from "./GenerateSummaryModal";

type AiModal = "summary" | "cover" | "ats";

/** The editor's AI menu: content and analysis tools, with a usage readout (not for demo
 * guests, whose allowance is a budget, not a daily call count). Tailoring is its own page. */
export function AiMenu() {
  const [modal, setModal] = useState<AiModal | null>(null);
  const usage = useAuthStore((s) => (s.user?.is_guest ? undefined : s.user?.ai_usage));
  const navigate = useNavigate();
  const params = useParams();
  const session = useEditorSession();

  // Set when some edits couldn't be saved: tailoring would use the last saved version, so ask first.
  const [unsavedFor, setUnsavedFor] = useState<string | null>(null);

  // Save the edits first: an empty bank is filled from the saved resume when the run starts.
  const openTailoring = async () => {
    const id = session?.resumeId ?? params.id;
    if (!id) return;
    let saved: boolean;
    try {
      saved = (await session?.flush()) ?? true;
    } catch {
      saved = false;
    }
    if (saved) navigate(`/resumes/${id}/tailor`);
    else setUnsavedFor(id);
  };

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="secondary" size="sm" className="gap-1.5">
            <Sparkles className="h-4 w-4" /> AI
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent>
          {usage && (
            <>
              <div className="px-2.5 py-1.5 text-xs text-muted-foreground">
                {usage.calls_today} / {usage.daily_limit} AI calls today
              </div>
              <DropdownMenuSeparator />
            </>
          )}
          <DropdownMenuItem onSelect={() => setModal("summary")}>
            <FileText className="h-4 w-4" aria-hidden /> Generate summary
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => void openTailoring()}>
            <Target className="h-4 w-4" aria-hidden /> Tailor to job description
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setModal("cover")}>
            <Mail className="h-4 w-4" aria-hidden /> Cover letters
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setModal("ats")}>
            <Gauge className="h-4 w-4" aria-hidden /> ATS health check
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      {modal === "summary" && <GenerateSummaryModal onClose={() => setModal(null)} />}
      {modal === "cover" && <CoverLettersModal onClose={() => setModal(null)} />}
      {modal === "ats" && <AtsHealthModal onClose={() => setModal(null)} />}
      <ConfirmDialog
        open={unsavedFor !== null}
        onOpenChange={(open) => !open && setUnsavedFor(null)}
        title="Some edits aren't saved yet"
        description="Fix the highlighted fields to save them. Tailoring uses your last saved version."
        confirmLabel="Tailor the saved version"
        cancelLabel="Keep editing"
        onConfirm={() => {
          const id = unsavedFor;
          setUnsavedFor(null);
          if (id) navigate(`/resumes/${id}/tailor`);
        }}
      />
    </>
  );
}
