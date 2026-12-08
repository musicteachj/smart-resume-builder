import { AlertTriangle, Hash, HelpCircle, type LucideIcon } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode, type Ref } from "react";

import type { BankEntry, TailorAnswer, TailorQuestion } from "@/api/generated/model";
import { Button } from "@/components/ui/Button";
import { Label } from "@/components/ui/Label";
import { Textarea } from "@/components/ui/Textarea";
import { cn } from "@/lib/utils";

import { questionsHeading } from "./railState";
import { answersKey, readSession, writeSession } from "./useTailorRun";

const ANSWER_MAX = 500;

type Kind = TailorQuestion["kind"];
type Choice = "yes" | "no" | null;
interface Draft {
  choice: Choice;
  text: string;
}
interface Problems {
  choice?: string;
  text?: string;
}

/** Each kind's tag, choices (the first one means has_experience), answer label, and missing-answer message. */
const KINDS: Record<
  Kind,
  { Icon: LucideIcon; tag: (q: TailorQuestion) => string; tint: string; icon: string; yes: string; no: string; field: string; missing: string }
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
    missing: 'Say where and how, or choose "No, I haven\'t".',
  },
  number: {
    Icon: Hash,
    tag: () => "Missing number",
    tint: "bg-surface-variant",
    icon: "text-muted-foreground",
    yes: "I know the number",
    no: "I don't know it",
    field: "The number",
    missing: 'Write the number, or choose "I don\'t know it".',
  },
  conflict: {
    Icon: AlertTriangle,
    tag: () => "Doesn't match your bank",
    tint: "bg-warning/10",
    icon: "text-warning",
    yes: "Correct it",
    no: "Keep what the bank says",
    field: "What's true",
    missing: 'Say what\'s true, or choose "Keep what the bank says".',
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

function problems(q: TailorQuestion, draft: Draft): Problems {
  if (!draft.choice) return { choice: "Choose one." };
  if (draft.choice === "no") return {};
  const text = draft.text.trim();
  if (!text) return { text: KINDS[q.kind].missing };
  if (text.length > ANSWER_MAX) return { text: `Keep it to ${ANSWER_MAX} characters or fewer.` };
  return {};
}

function initialDrafts(runId: string, questions: TailorQuestion[]): Record<string, Draft> {
  let saved: Record<string, Partial<Draft>> = {};
  try {
    saved = JSON.parse(readSession(answersKey(runId)) ?? "{}") ?? {};
  } catch {
    saved = {};
  }
  return Object.fromEntries(
    questions.map((q) => {
      const kept = saved[q.id];
      const choice: Choice = kept?.choice === "yes" || kept?.choice === "no" ? kept.choice : q.suggested_answer ? "yes" : null;
      const text = typeof kept?.text === "string" ? kept.text : (q.suggested_answer ?? "");
      return [q.id, { choice, text }];
    }),
  );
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
  const [drafts, setDrafts] = useState(() => initialDrafts(runId, questions));
  const [shown, setShown] = useState<Record<string, Problems>>({});
  const choiceRefs = useRef(new Map<string, HTMLInputElement>());
  const textRefs = useRef(new Map<string, HTMLTextAreaElement>());
  const byId = new Map(entries.map((e) => [e.id, e]));

  useEffect(() => {
    writeSession(answersKey(runId), JSON.stringify(drafts));
  }, [runId, drafts]);

  const update = (q: TailorQuestion, change: Partial<Draft>) => {
    setDrafts((d) => ({ ...d, [q.id]: { ...d[q.id]!, ...change } }));
    // A choice made clears the choice message; the answer is checked again on blur.
    if (change.choice) setShown((s) => ({ ...s, [q.id]: { text: change.choice === "no" ? undefined : s[q.id]?.text } }));
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const found = Object.fromEntries(questions.map((q) => [q.id, problems(q, drafts[q.id]!)]));
    setShown(found);
    const first = questions.find((q) => found[q.id]!.choice || found[q.id]!.text);
    if (first) {
      (found[first.id]!.choice ? choiceRefs.current.get(first.id) : textRefs.current.get(first.id))?.focus();
      return;
    }
    onSubmit(
      questions.map((q): TailorAnswer => {
        const d = drafts[q.id]!;
        return d.choice === "yes"
          ? { question_id: q.id, has_experience: true, text: d.text.trim() }
          : { question_id: q.id, has_experience: false };
      }),
    );
  };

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
        const draft = drafts[q.id]!;
        const problem = shown[q.id] ?? {};
        const base = `${formId}-${q.id}`;
        const from = sourceLine(q, byId);
        const describedBy = [from && `${base}-from`, problem.choice && `${base}-choice`].filter(Boolean).join(" ");
        const textMessage = problem.text ? `${base}-text-error` : q.suggested_answer ? `${base}-hint` : undefined;
        return (
          <section key={q.id} aria-labelledby={`${base}-q`} className="rounded-lg border border-border bg-surface p-5 shadow-light">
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
              <legend id={`${base}-q`} className="text-sm font-semibold text-foreground">
                {q.text}
              </legend>
              {from && (
                <p id={`${base}-from`} className="mt-1 text-[13px] text-muted-foreground">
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
                        "inline-flex h-9 cursor-pointer items-center rounded-md border bg-surface px-3 text-sm text-foreground hover:bg-surface-variant",
                        "has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring has-[:focus-visible]:ring-offset-2 has-[:focus-visible]:ring-offset-background",
                        checked ? "border-accent outline outline-1 outline-accent" : "border-input-border",
                      )}
                    >
                      <input
                        ref={(el) => {
                          if (value === "yes" && el) choiceRefs.current.set(q.id, el);
                        }}
                        type="radio"
                        name={`${base}-choice`}
                        value={value}
                        checked={checked}
                        onChange={() => update(q, { choice: value })}
                        className="sr-only"
                      />
                      {value === "yes" ? kind.yes : kind.no}
                    </label>
                  );
                })}
              </div>
              {problem.choice && (
                <p id={`${base}-choice`} role="alert" className="mt-1.5 text-sm text-destructive">
                  {problem.choice}
                </p>
              )}
            </fieldset>

            {draft.choice === "yes" && (
              <div className="mt-4">
                <div className="mb-1.5 flex items-center gap-2">
                  <Label htmlFor={`${base}-text`} className="mb-0">
                    {kind.field}
                  </Label>
                  {q.suggested_answer && (
                    <span className="rounded-sm bg-surface-variant px-1.5 py-0.5 text-[11px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
                      Sample answer
                    </span>
                  )}
                </div>
                <Textarea
                  ref={(el) => {
                    if (el) textRefs.current.set(q.id, el);
                    else textRefs.current.delete(q.id);
                  }}
                  id={`${base}-text`}
                  rows={2}
                  value={draft.text}
                  aria-invalid={problem.text ? true : undefined}
                  aria-describedby={textMessage}
                  onChange={(e) => update(q, { text: e.target.value })}
                  onBlur={() => setShown((s) => ({ ...s, [q.id]: { ...s[q.id], text: problems(q, drafts[q.id]!).text } }))}
                />
                {problem.text ? (
                  <p id={`${base}-text-error`} role="alert" className="mt-1.5 text-sm text-destructive">
                    {problem.text}
                  </p>
                ) : q.suggested_answer ? (
                  <p id={`${base}-hint`} className="mt-1.5 text-[13px] text-muted-foreground">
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
