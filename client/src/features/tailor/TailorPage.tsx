import { zodResolver } from "@hookform/resolvers/zod";
import type { AxiosError } from "axios";
import { AlertTriangle, ArrowLeft, FileText, Info, List, RefreshCw } from "lucide-react";
import { useEffect, useId, useRef, useState, type ReactNode, type Ref } from "react";
import { useForm, useWatch } from "react-hook-form";
import { Link, useParams } from "react-router-dom";

import { useBankEntriesList } from "@/api/generated/bank/bank";
import type { BankEntry } from "@/api/generated/model";
import { useGetResume } from "@/api/generated/resumes/resumes";
import { MAIN_CONTENT_ID } from "@/components/layout/SkipLink";
import { Button } from "@/components/ui/Button";
import { FileControl } from "@/components/ui/FileControl";
import { Label } from "@/components/ui/Label";
import { Spinner } from "@/components/ui/Spinner";
import { Textarea } from "@/components/ui/Textarea";
import { useDiscardConfirm } from "@/components/ui/useDiscardConfirm";
import { StartFreshDialog } from "@/features/bank/StartFreshDialog";
import { useDemoStatus } from "@/features/demo/useDemoStatus";
import { extractFileText } from "@/lib/extractFileText";
import { useAuthStore } from "@/stores/auth";

import { QuestionForm } from "./QuestionForm";
import { railState, type RailPhase } from "./railState";
import { CompactProgress, HowItWorks, PostingHeader, StepList } from "./StepRail";
import { FactCheck, MatchScore, TailorResult } from "./TailorResult";
import { POSTING_MAX, postingSchema, type PostingValues } from "./tailorSchema";
import { useTailorRun, type RunError, type RunPhase } from "./useTailorRun";

const fmt = (n: number) => n.toLocaleString("en-US");

/** The server's words, plus when to try again if a busy server sent a Retry-After and didn't say. */
function errorText(error: RunError): string {
  if (error.code === "tailor_busy" && error.retryAfter !== undefined && !/try again/i.test(error.detail)) {
    return `${error.detail} Try again in a minute.`;
  }
  return error.detail;
}

/** Refusals that may pass on their own: offer Continue (no credit) rather than only a way out. */
const RETRYABLE = new Set([
  "run_busy",
  "tailor_busy",
  "network",
  "refresh_failed",
  "ai_busy",
  "ai_rate_limited",
  "ai_unavailable",
  "load_failed",
  // Answers sent for a pause the run has left: continue re-streams its current questions or state.
  "questions_changed",
  "run_not_paused",
  // Answers the server wouldn't take (a question already answered differently, say): nothing of this request was
  // saved, so continue resumes with the answers saved before, or shows the questions again.
  "invalid_answers",
]);
/** Continue is offered for these, plus any server error (`http_5xx`, from a non-JSON 5xx). */
const retryable = (code: string) => RETRYABLE.has(code) || /^http_5\d\d$/.test(code);

/** A guest's demo cap refused the save at the very end (the graph had finished): continue only saves the result, with
 * no AI call, so it works once the guest makes room. */
const savePending = (error: RunError | null, steps: { step: string }[]) =>
  error?.code === "demo_limit" && steps[steps.length - 1]?.step === "finish";

/** Refusals that pause a run for good as far as this visitor goes (their demo AI share is used, this run is larger
 * than what's left of it, or live AI is off): Continue would only be refused again, so the way out is the primary
 * action. The others (today's budget, a busy demo) pass, so Continue stays. */
const NO_CONTINUE = new Set(["ai_visitor_used", "ai_run_too_large", "ai_off"]);

const ALERT = "rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive";
const HEADING = "font-display text-2xl font-semibold text-foreground focus:outline-none";

function railPhase(
  phase: RunPhase,
  error: RunError | null,
  runId: string | null,
  interruption: "dropped" | "failed" | "paused" | null,
): RailPhase {
  switch (phase) {
    case "running":
    case "paused":
    case "done":
      return phase;
    case "waiting":
      return "running"; // a step is still running on the server
    case "interrupted":
      // A refusal paused it between steps: nothing was cut off, so the next step is held, not interrupted.
      return interruption === "paused" ? "held" : "stopped";
    case "error":
      return runId && error?.code !== "load_failed" ? "stopped" : "idle";
    default:
      return "idle";
  }
}

/** The editor's "Tailor to job description": a run streamed step by step, its questions, and the tailored resume. */
export function TailorPage() {
  const { id } = useParams();
  const resumeId = id!;
  const resume = useGetResume(resumeId);
  const bank = useBankEntriesList();
  const entries: BankEntry[] = bank.data ?? [];
  const run = useTailorRun(resumeId);
  const saved = useGetResume(run.resultResumeId ?? "", { query: { enabled: !!run.resultResumeId } });

  const { status, demoMode } = useDemoStatus();
  const guest = useAuthStore((s) => s.user?.is_guest === true);
  // A demo guest starts from the sample posting; anyone else starts empty.
  const [posting, setPosting] = useState<string | null>(null);
  const postingValue = posting ?? (demoMode && guest ? (status?.sample_job_posting ?? "") : "");

  const headingRef = useRef<HTMLHeadingElement>(null);
  const shownPhase = useRef(run.phase);
  // A new view takes focus to its heading, so keyboard and screen-reader users land on it (not after a reload).
  useEffect(() => {
    const before = shownPhase.current;
    shownPhase.current = run.phase;
    if (before !== run.phase && before !== "restoring") headingRef.current?.focus();
  }, [run.phase]);

  const discard = useDiscardConfirm({
    title: "Start over?",
    description:
      "This run and its unanswered questions are deleted. Answers you already gave stay in your experience bank. A tailored resume it saved stays too.",
    confirmLabel: "Start over",
  });
  const startOver = () =>
    discard.confirm(true, () => {
      void run.startOver().then((kept) => {
        if (kept) setPosting(kept);
      });
    });
  const startOverButton = (
    <Button variant="secondary" onClick={startOver}>
      Start over
    </Button>
  );

  if (resume.isLoading) {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-background">
        <Spinner className="h-6 w-6 text-muted-foreground" />
      </div>
    );
  }
  if (resume.isError || !resume.data) {
    return (
      <main
        id={MAIN_CONTENT_ID}
        tabIndex={-1}
        className="flex min-h-dvh flex-col items-center justify-center gap-3 bg-background px-6 text-center focus:outline-none"
      >
        <h1 className="font-display text-2xl font-semibold text-foreground">Resume not found</h1>
        <p className="text-muted-foreground">It may have been deleted, or it isn't yours.</p>
        <Button asChild variant="secondary">
          <Link to="/dashboard">Back to your resumes</Link>
        </Button>
      </main>
    );
  }

  const phase = railPhase(run.phase, run.error, run.runId, run.interruption);
  // The resume the run saved may have been deleted since: the run's link is cleared, or reading it answers 404.
  const savedExists = run.resultResumeId !== null && (saved.error as AxiosError | null)?.response?.status !== 404;
  // While it is being read, say nothing about it yet: the read may find it deleted.
  const savedLoading = run.resultResumeId !== null && saved.isLoading;
  const rail = railState({ steps: run.steps, phase, questions: run.questions });
  const editorPath = `/resumes/${resumeId}`;

  let view: ReactNode;
  switch (run.phase) {
    case "restoring":
      view = (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Spinner /> Loading your last run…
        </div>
      );
      break;
    case "idle":
      view = (
        <StartView
          resumeId={resumeId}
          entries={entries}
          bankLoaded={bank.data !== undefined}
          posting={postingValue}
          onPostingChange={setPosting}
          error={run.error}
          headingRef={headingRef}
          onStart={run.start}
        />
      );
      break;
    case "running":
      view = (
        <div>
          <h1 ref={headingRef} tabIndex={-1} className={HEADING}>
            Working on it
          </h1>
          <p className="mt-2 max-w-prose text-sm leading-relaxed text-muted-foreground">
            Steps appear as they finish, and are announced to screen readers. You can leave this page; the run picks
            up where it stopped.
          </p>
        </div>
      );
      break;
    case "waiting":
      // A stream still holds the run: Continue and Start over would be refused, so neither is offered.
      view = (
        <div>
          <h1 ref={headingRef} tabIndex={-1} className={HEADING}>
            Still working on it
          </h1>
          <p className="mt-2 max-w-prose text-sm leading-relaxed text-muted-foreground">
            The last step is still running on our side. This page updates when it finishes.
          </p>
        </div>
      );
      break;
    case "paused":
      view = (
        <QuestionForm
          key={run.runId}
          runId={run.runId!}
          questions={run.questions}
          entries={entries}
          headingRef={headingRef}
          onSubmit={run.answer}
          secondaryAction={startOverButton}
        />
      );
      break;
    case "done":
      view = run.result ? (
        <TailorResult
          result={run.result}
          savedResume={run.resultResumeId ? saved.data : undefined}
          saved={savedExists}
          savedLoading={savedLoading}
          entries={entries}
          headingRef={headingRef}
          actions={
            <Button variant="secondary" size="sm" onClick={startOver}>
              Start over
            </Button>
          }
        />
      ) : (
        <div className="space-y-4">
          <h1 ref={headingRef} tabIndex={-1} className={HEADING}>
            This run is done
          </h1>
          <p className="text-sm text-muted-foreground">Its result isn't available any more.</p>
          {startOverButton}
        </div>
      );
      break;
    case "interrupted": {
      // "while writing" when the step that was going is known; "after finding gaps" when only the last finished
      // step is (the run may have been about to ask, or to write).
      const step = rail.current !== null ? `while ${rail.items[rail.current]!.gerund}` : `after ${rail.lastDone?.gerund ?? "finishing"}`;
      const { interruption } = run;
      // Paused by a refusal this visitor can't wait out: no Continue, and the editor is the way on.
      const noContinue = interruption === "paused" && !!run.error && NO_CONTINUE.has(run.error.code);
      view = (
        <div className="space-y-4">
          <h1 ref={headingRef} tabIndex={-1} className={HEADING}>
            {interruption === "dropped" ? "The connection dropped" : "This run stopped"}
          </h1>
          <div className="flex gap-2.5 rounded-md border border-warning/30 bg-warning/5 p-3 text-sm text-foreground">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
            {interruption === "paused" ? (
              // A refusal paused it mid-run (the budget, say): no step was cut off, so no step is named. The server's
              // words come first when the refusal arrived on this page.
              <div className="space-y-1">
                {run.error && (
                  <p role="alert" className="font-semibold">
                    {errorText(run.error)}
                  </p>
                )}
                {noContinue ? (
                  <p>This run stopped before it finished. Answers you already gave are saved in your experience bank.</p>
                ) : (
                  <p>
                    This run stopped before it finished. Continue picks up where it left off; it doesn't use another AI
                    credit.
                  </p>
                )}
              </div>
            ) : (
              <div className="space-y-1">
                {run.error && (
                  <p role="alert" className="font-semibold">
                    {errorText(run.error)}
                  </p>
                )}
                <p>
                  <strong className="font-semibold">
                    {interruption === "failed" ? `It stopped ${step}.` : `It dropped ${step}.`}
                  </strong>{" "}
                  Your answers and the finished steps are saved. Picking up where it stopped doesn't use another AI
                  credit.
                </p>
              </div>
            )}
          </div>
          <div className="flex flex-wrap justify-end gap-2">
            {startOverButton}
            {interruption === "paused" && (
              <Button asChild variant={noContinue ? "primary" : "secondary"}>
                <Link to={editorPath}>Back to the editor</Link>
              </Button>
            )}
            {!noContinue && (
              <Button onClick={run.continueRun}>
                <RefreshCw className="h-4 w-4" aria-hidden /> Continue
              </Button>
            )}
          </div>
        </div>
      );
      break;
    }
    case "error": {
      const unsaved = savePending(run.error, run.steps);
      view = (
        <div className="space-y-4">
          <h1 ref={headingRef} tabIndex={-1} className={HEADING}>
            Tailoring stopped
          </h1>
          {run.error && (
            <p role="alert" className={ALERT}>
              {errorText(run.error)}
            </p>
          )}
          {unsaved && (
            <p className="text-sm text-foreground">
              Your tailored resume is written but not saved yet. Make room (delete a resume, for example), then press
              Continue to save it. It doesn't use another AI credit.
            </p>
          )}
          <div className="flex flex-wrap justify-end gap-2">
            {run.runId && startOverButton}
            <Button asChild variant="secondary">
              <Link to={editorPath}>Back to the editor</Link>
            </Button>
            {run.runId && run.error && (retryable(run.error.code) || unsaved) && (
              <Button onClick={run.continueRun}>
                <RefreshCw className="h-4 w-4" aria-hidden /> Continue
              </Button>
            )}
          </div>
        </div>
      );
      break;
    }
  }

  const done = run.phase === "done" && run.result;

  return (
    <div className="flex min-h-dvh flex-col bg-background">
      <header className="sticky top-0 z-header flex items-center justify-between gap-3 border-b border-border bg-background/90 px-4 py-2.5 backdrop-blur">
        <div className="flex min-w-0 items-center gap-2">
          <Link
            to={editorPath}
            aria-label="Back to the editor"
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-surface-variant hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden />
          </Link>
          <p className="min-w-0 truncate text-sm">
            {/* Read as one phrase with a pause; the visible line's "·" is decoration. */}
            <span className="sr-only">Tailor to job description, {resume.data.title}</span>
            <span aria-hidden>
              <span className="font-semibold text-foreground">Tailor to job description</span>
              <span className="hidden text-muted-foreground lg:inline">
                <span> · </span>
                <span>{resume.data.title}</span>
              </span>
            </span>
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Button asChild variant="secondary" size="sm">
            <Link to="/bank">
              <List className="h-4 w-4" aria-hidden /> Experience bank
            </Link>
          </Button>
          {done && savedExists && !savedLoading && (
            <Button asChild size="sm">
              <Link to={`/resumes/${run.resultResumeId}`}>
                <FileText className="h-4 w-4" aria-hidden /> Open tailored resume
              </Link>
            </Button>
          )}
        </div>
      </header>

      <main
        id={MAIN_CONTENT_ID}
        tabIndex={-1}
        className="flex-1 focus:outline-none lg:grid lg:grid-cols-[300px_minmax(0,1fr)]"
      >
        <aside aria-label="Tailoring steps" className="hidden border-r border-border bg-surface px-4 py-6 lg:block">
          {phase === "idle" ? (
            <HowItWorks items={rail.items} />
          ) : done ? (
            <div className="space-y-5">
              <MatchScore result={run.result!} />
              <StepList items={rail.items} />
              <FactCheck result={run.result!} />
            </div>
          ) : (
            <>
              <PostingHeader job={run.job} />
              <StepList items={rail.items} />
            </>
          )}
        </aside>

        <div className="min-w-0">
          {phase !== "idle" && <CompactProgress rail={rail} />}
          <div className="mx-auto max-w-3xl px-6 py-8 lg:px-10">
            {run.startOverError && (
              <p role="alert" className={`${ALERT} mb-4`}>
                {run.startOverError}
              </p>
            )}
            {view}
          </div>
        </div>

        {/* One polite region: each finished step, the pause, and the result. Errors use role="alert". */}
        <div aria-live="polite" className="sr-only">
          {run.announcements.map((a) => (
            <p key={a.id}>{a.text}</p>
          ))}
        </div>
      </main>
      {discard.dialog}
    </div>
  );
}

interface StartViewProps {
  resumeId: string;
  entries: BankEntry[];
  bankLoaded: boolean;
  posting: string;
  onPostingChange: (posting: string) => void;
  error: RunError | null;
  headingRef: Ref<HTMLHeadingElement>;
  onStart: (posting: string) => void;
}

function StartView({ resumeId, entries, bankLoaded, posting, onPostingChange, error, headingRef, onStart }: StartViewProps) {
  const fieldId = useId();
  const textarea = useRef<HTMLTextAreaElement>(null);
  const {
    register,
    control,
    handleSubmit,
    getValues,
    setValue,
    reset,
    formState: { errors },
  } = useForm<PostingValues>({
    resolver: zodResolver(postingSchema),
    mode: "onTouched",
    defaultValues: { posting },
  });
  const value = useWatch({ control, name: "posting" });
  const problem = errors.posting?.message;
  // Every edit goes up to the page, which keeps it (a refused start comes back to this view, and Start over keeps the
  // posting), so the page's posting differs from the form's only when one arrives late from outside (the demo's
  // sample, once its status loads): the untouched form takes it.
  useEffect(() => {
    if (getValues("posting") !== posting) reset({ posting });
  }, [posting, getValues, reset]);
  const [fileError, setFileError] = useState("");
  const [reading, setReading] = useState(false);
  // The file the posting was read from, shown in the upload control in place of "PDF or DOCX".
  const [fileName, setFileName] = useState("");
  const { ref: postingRef, ...postingField } = register("posting", {
    // Typing or pasting only: setValue (a file's text) doesn't fire this, so the name stays for an upload.
    onChange: (e: { target: { value: string } }) => {
      setFileName("");
      onPostingChange(e.target.value);
    },
  });
  const [freshOpen, setFreshOpen] = useState(false);
  const notice = useRef<HTMLDivElement>(null);
  const freshClosed = useRef(false);
  // An empty bank is filled from this resume when the run starts; a bank with other resumes' entries isn't.
  const nothingFromHere = bankLoaded && entries.length > 0 && !entries.some((e) => e.source_resume === resumeId);

  // A replace that worked removes the notice and the button that opened the dialog, so the dialog's own focus return
  // would land on <main>: send focus to the posting instead. Radix unmounts the dialog one render after `open` turns
  // false and returns focus in a timeout queued then, so this waits one tick longer. A cancel keeps the notice, and
  // focus goes back to its button as usual.
  useEffect(() => {
    if (freshOpen || !freshClosed.current) return;
    freshClosed.current = false;
    let inner: number | undefined;
    const outer = window.setTimeout(() => {
      inner = window.setTimeout(() => {
        if (!notice.current?.isConnected) textarea.current?.focus();
      });
    });
    return () => {
      window.clearTimeout(outer);
      window.clearTimeout(inner);
    };
  }, [freshOpen]);
  const onFreshOpenChange = (open: boolean) => {
    if (!open) freshClosed.current = true;
    setFreshOpen(open);
  };

  const readFile = async (file: File | undefined) => {
    if (!file) return;
    setFileError("");
    setReading(true);
    try {
      const text = await extractFileText(file);
      setValue("posting", text, { shouldDirty: true, shouldTouch: true, shouldValidate: true });
      onPostingChange(text);
      setFileName(file.name);
    } catch (err) {
      setFileName("");
      // extractFileText's messages are written for people (unsupported type, a scanned PDF).
      setFileError(err instanceof Error ? err.message : "We couldn't read that file.");
    } finally {
      setReading(false);
    }
  };

  // An invalid posting gets focus (RHF's shouldFocusError) and its message below the field.
  const start = handleSubmit((values) => onStart(values.posting));

  return (
    <div className="space-y-6">
      <div>
        <h1 ref={headingRef} tabIndex={-1} className={HEADING}>
          Tailor to job description
        </h1>
        <p className="mt-2 max-w-prose text-sm leading-relaxed text-muted-foreground">
          We'll build a new resume from your experience bank. Every line cites the entry it came from, and anything the
          bank can't back up is asked, not invented.
        </p>
      </div>

      {nothingFromHere && (
        <div ref={notice} className="flex gap-3 rounded-lg border border-border bg-surface p-4 shadow-light">
          <Info className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
          <div className="space-y-3">
            <p className="text-sm text-foreground">
              Your experience bank has nothing from this resume yet, so tailoring would only use your other entries.
            </p>
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="secondary" size="sm" onClick={() => setFreshOpen(true)}>
                Start fresh from this resume
              </Button>
              <span className="text-[13px] text-muted-foreground">Replaces your bank, after you confirm.</span>
            </div>
          </div>
        </div>
      )}
      {/* Outside the notice, so a replace that removes the notice doesn't unmount the dialog mid-close. */}
      <StartFreshDialog
        open={freshOpen}
        onOpenChange={onFreshOpenChange}
        mode="replace"
        entryCount={entries.length}
        defaultResumeId={resumeId}
      />

      <form noValidate onSubmit={start} className="space-y-4">
        <div>
          <FileControl
            ariaLabel="Upload a PDF or DOCX of the posting"
            onFile={(f) => void readFile(f)}
            fileName={fileName}
            reading={reading}
          />
          {fileError && (
            <p role="alert" className="mt-1.5 text-sm text-destructive">
              {fileError}
            </p>
          )}
          <p className="mt-3 text-xs text-muted-foreground">or paste below</p>
        </div>

        <div>
          <Label htmlFor={fieldId}>Job posting</Label>
          <Textarea
            ref={(el) => {
              postingRef(el);
              textarea.current = el;
            }}
            id={fieldId}
            rows={8}
            placeholder="Paste the full job posting here..."
            aria-invalid={problem ? true : undefined}
            aria-describedby={problem ? `${fieldId}-error` : undefined}
            {...postingField}
          />
          <div className="mt-1.5 flex items-start justify-between gap-4">
            {problem ? (
              <p id={`${fieldId}-error`} role="alert" className="text-sm text-destructive">
                {problem}
              </p>
            ) : (
              <span />
            )}
            {value.length > POSTING_MAX - 1000 && (
              <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
                {fmt(value.length)} / {fmt(POSTING_MAX)}
              </span>
            )}
          </div>
        </div>

        {error && (
          <p role="alert" className={ALERT}>
            {errorText(error)}
          </p>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-[13px] text-muted-foreground">Uses 1 of your daily AI credits for the whole run.</p>
          <Button type="submit" disabled={reading}>
            Start tailoring
          </Button>
        </div>
      </form>
    </div>
  );
}
