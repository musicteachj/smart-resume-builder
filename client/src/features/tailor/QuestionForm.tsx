import { zodResolver } from "@hookform/resolvers/zod";
import { AlertTriangle, Check, Hash, HelpCircle, type LucideIcon } from "lucide-react";
import { useEffect, useId, useMemo, type ReactNode, type Ref } from "react";
import { useForm, useWatch, type FieldErrors } from "react-hook-form";

import type { BankEntry, TailorAnswer, TailorQuestion } from "@/api/generated/model";
import { Button } from "@/components/ui/Button";
import { Label } from "@/components/ui/Label";
import { Textarea } from "@/components/ui/Textarea";
import { cn } from "@/lib/utils";

import { questionsHeading } from "./railState";
import { ANSWER_MAX, answersSchema, toAnswers, type AnswerDraft, type AnswersValues } from "./tailorSchema";
import { answersKey, readSession, writeSession } from "./useTailorRun";

type Kind = TailorQuestion["kind"];

/** Each kind's tag, choices (the first one means has_experience), and answer label. */
const KINDS: Record<
  Kind,
  { Icon: LucideIcon; tag: (q: TailorQuestion) => string; tint: string; icon: string; yes: string; no: string; field: string }
> = {
  gap: {
    Icon: HelpCircle,
    tag: (q) => (q.topic ? `Gap · ${q.topic}` : "Gap"),
    // Ink text on the warning tint: warning text on its own tint is too faint (the icon carries the color).
    tint: "bg-warning/10",
    icon: "text-warning",
    yes: "Yes, I have",
    no: "No, I haven't",
    field: "Where and how",
  },
  number: {
    Icon: Hash,
    tag: () => "Missing number",
    tint: "bg-surface-variant",
    icon: "text-muted-foreground",
    yes: "I know the number",
    no: "I don't know it",
    field: "The number",
  },
  conflict: {
    Icon: AlertTriangle,
    tag: () => "Doesn't match your bank",
    tint: "bg-warning/10",
    icon: "text-warning",
    yes: "Correct it",
    no: "Keep what the bank says",
    field: "What's true",
  },
};

/** "From: Senior Software Engineer, Brightwell Commerce": the entry a question is about (a fact names its role). */
function sourceLine(q: TailorQuestion, byId: Map<string, BankEntry>): string | null {
  if (q.kind === "gap" || !q.entry_id) return null;
  let entry = byId.get(q.entry_id);
  if (entry?.kind === "fact" && entry.parent) entry = byId.get(entry.parent) ?? entry;
  if (!entry) return null;
  return `From: ${entry.organization ? `${entry.title}, ${entry.organization}` : entry.title}`;
}

/** The drafts kept in the session for this run (keyed by question id), else a sample answer chosen, else nothing. */
function initialDrafts(runId: string, questions: TailorQuestion[]): AnswerDraft[] {
  let saved: Record<string, Partial<AnswerDraft>> = {};
  try {
    saved = JSON.parse(readSession(answersKey(runId)) ?? "{}") ?? {};
  } catch {
    saved = {};
  }
  return questions.map((q) => {
    const kept = saved[q.id];
    const choice = kept?.choice === "yes" || kept?.choice === "no" ? kept.choice : q.suggested_answer ? "yes" : null;
    const text = typeof kept?.text === "string" ? kept.text : (q.suggested_answer ?? "");
    return { choice, text };
  });
}

interface QuestionFormProps {
  runId: string;
  questions: TailorQuestion[];
  /** The bank, to name the entry a question is about. */
  entries: BankEntry[];
  headingRef: Ref<HTMLHeadingElement>;
  onSubmit: (answers: TailorAnswer[]) => void;
  /** Shown beside the submit button (Start over). */
  secondaryAction?: ReactNode;
}

/** The run's questions: one card each, a choice and (when the answer is yes) the answer. Drafts are kept in the
 * session with the run, so leaving and coming back doesn't lose them. */
export function QuestionForm({ runId, questions, entries, headingRef, onSubmit, secondaryAction }: QuestionFormProps) {
  const formId = useId();
  const schema = useMemo(() => answersSchema(questions), [questions]);
  const {
    register,
    control,
    handleSubmit,
    clearErrors,
    formState: { errors },
  } = useForm<AnswersValues>({
    resolver: zodResolver(schema),
    mode: "onTouched",
    defaultValues: { answers: initialDrafts(runId, questions) },
    // The answer boxes appear only after a choice, so registration order isn't screen order: `focusFirstInvalid`
    // goes by question instead.
    shouldFocusError: false,
  });
  const drafts = useWatch({ control, name: "answers" });
  const byId = new Map(entries.map((e) => [e.id, e]));
  const base = (q: TailorQuestion) => `${formId}-${q.id}`;

  // Keep the drafts in the session with the run, keyed by question id.
  useEffect(() => {
    const byQuestion = Object.fromEntries(questions.map((q, i) => [q.id, drafts[i]]));
    writeSession(answersKey(runId), JSON.stringify(byQuestion));
  }, [runId, questions, drafts]);

  /** Focus the first problem on screen: a question's choice (its first radio), else its answer. */
  const focusFirstInvalid = (found: FieldErrors<AnswersValues>) => {
    for (const [i, q] of questions.entries()) {
      const problem = found.answers?.[i];
      if (problem?.choice) return document.getElementById(`${base(q)}-yes`)?.focus();
      if (problem?.text) return document.getElementById(`${base(q)}-text`)?.focus();
    }
  };

  const submit = handleSubmit((values) => onSubmit(toAnswers(questions, values)), focusFirstInvalid);

  return (
    <form noValidate onSubmit={submit} className="space-y-5">
      <div>
        <h1 ref={headingRef} tabIndex={-1} className="font-display text-2xl font-semibold text-foreground focus:outline-none">
          {questionsHeading(questions.length)}
        </h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Your answers are saved to your experience bank, so you won't be asked again.
        </p>
      </div>

      {questions.map((q, i) => {
        const kind = KINDS[q.kind];
        const draft = drafts[i]!;
        const problem = { choice: errors.answers?.[i]?.choice?.message, text: errors.answers?.[i]?.text?.message };
        const id = base(q);
        const from = sourceLine(q, byId);
        const describedBy = [from && `${id}-from`, problem.choice && `${id}-choice`].filter(Boolean).join(" ");
        // The demo's sample answer is labeled only while it is still the answer: once edited or cleared, it's theirs.
        const sample = !!q.suggested_answer && draft.text === q.suggested_answer;
        const textMessage = problem.text ? `${id}-text-error` : sample ? `${id}-hint` : undefined;
        // One registration for both radios (RHF keeps a field's last options, so per-radio handlers would collide).
        // No blur check: focus passing through the group (or arrowing within it) isn't a choice left unmade, so
        // "Choose one." waits for submit, and a choice made after that clears it.
        const choiceField = register(`answers.${i}.choice`, {
          // "No" needs no answer, so its message goes. "Yes" leaves the answer alone until it's checked on blur or
          // submit: flagging the empty box at once would shift the layout as the visitor types, and move the submit
          // button out from under a click.
          onChange: (e: { target: HTMLInputElement }) => {
            if (e.target.value === "no" && e.target.checked) clearErrors(`answers.${i}.text`);
          },
        });
        return (
          <section key={q.id} aria-labelledby={`${id}-q`} className="rounded-lg border border-border bg-surface p-5 shadow-light">
            <div className="flex items-start justify-between gap-4">
              <span className={cn("inline-flex items-center gap-1.5 rounded-sm px-2 py-0.5 text-xs font-medium text-foreground", kind.tint)}>
                <kind.Icon className={cn("h-3.5 w-3.5", kind.icon)} aria-hidden />
                {kind.tag(q)}
              </span>
              <span className="shrink-0 text-xs text-muted-foreground">
                {i + 1} of {questions.length}
              </span>
            </div>

            <fieldset className="mt-3" aria-describedby={describedBy || undefined}>
              <legend id={`${id}-q`} className="text-sm font-semibold text-foreground">
                {q.text}
              </legend>
              {from && (
                <p id={`${id}-from`} className="mt-1 text-[13px] text-muted-foreground">
                  {from}
                </p>
              )}
              <div className="mt-3 flex flex-wrap gap-2">
                {(["yes", "no"] as const).map((value) => {
                  const checked = draft.choice === value;
                  return (
                    <label
                      key={value}
                      className={cn(
                        "inline-flex h-9 cursor-pointer items-center gap-1.5 rounded-md border px-3 text-sm text-foreground",
                        "has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring has-[:focus-visible]:ring-offset-2 has-[:focus-visible]:ring-offset-background",
                        // Chosen: the accent ring plus a neutral fill and a check, so color isn't the only cue. The check's slot
                        // is kept in both states and the weight doesn't change, so choosing never shifts the chips.
                        checked
                          ? "border-accent bg-surface-variant outline outline-1 outline-accent"
                          : "border-input-border bg-surface hover:bg-surface-variant",
                      )}
                    >
                      <span className="flex h-4 w-4 shrink-0 items-center justify-center" aria-hidden>
                        {checked && <Check className="h-4 w-4 text-accent" />}
                      </span>
                      <input
                        id={`${id}-${value}`}
                        type="radio"
                        value={value}
                        {...choiceField}
                        onBlur={undefined}
                        className="sr-only"
                      />
                      {value === "yes" ? kind.yes : kind.no}
                    </label>
                  );
                })}
              </div>
              {problem.choice && (
                <p id={`${id}-choice`} role="alert" className="mt-1.5 text-sm text-destructive">
                  {problem.choice}
                </p>
              )}
            </fieldset>

            {draft.choice === "yes" && (
              <div className="mt-4">
                <div className="mb-1.5 flex items-center gap-2">
                  <Label htmlFor={`${id}-text`} className="mb-0">
                    {kind.field}
                  </Label>
                  {sample && (
                    <span className="rounded-sm bg-surface-variant px-1.5 py-0.5 text-[11px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                      Sample answer
                    </span>
                  )}
                </div>
                <Textarea
                  id={`${id}-text`}
                  rows={2}
                  aria-invalid={problem.text ? true : undefined}
                  aria-describedby={textMessage}
                  {...register(`answers.${i}.text`)}
                />
                {problem.text ? (
                  <p id={`${id}-text-error`} role="alert" className="mt-1.5 text-sm text-destructive">
                    {problem.text}
                  </p>
                ) : sample ? (
                  <p id={`${id}-hint`} className="mt-1.5 text-[13px] text-muted-foreground">
                    A sample answer for the demo. Edit it, or replace it with your own.
                  </p>
                ) : null}
                {draft.text.length > ANSWER_MAX - 50 && (
                  <p className="mt-1 text-right text-xs tabular-nums text-muted-foreground">
                    {draft.text.length} / {ANSWER_MAX}
                  </p>
                )}
              </div>
            )}
          </section>
        );
      })}

      <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
        <p className="text-[13px] text-muted-foreground">Continuing doesn't use another AI credit.</p>
        <div className="flex items-center gap-2">
          {secondaryAction}
          <Button type="submit">Continue tailoring</Button>
        </div>
      </div>
    </form>
  );
}
