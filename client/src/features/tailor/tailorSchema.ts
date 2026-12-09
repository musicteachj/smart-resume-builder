import { z } from "zod";

import type { TailorAnswer, TailorQuestion } from "@/api/generated/model";

/** The posting a run starts from: 1 to 8,000 characters (the server's limit, `TailorRunStart.job_description`). */
export const POSTING_MAX = 8000;

const fmt = (n: number) => n.toLocaleString("en-US");

export const postingSchema = z.object({
  posting: z.string().superRefine((text, ctx) => {
    if (!text.trim()) ctx.addIssue({ code: "custom", message: "Paste the job posting, or choose a file." });
    else if (text.length > POSTING_MAX) {
      ctx.addIssue({ code: "custom", message: `The posting is ${fmt(text.length)} characters. Keep it to ${fmt(POSTING_MAX)}.` });
    }
  }),
});

export type PostingValues = z.infer<typeof postingSchema>;

/** An answer, 1 to 500 characters when the first choice is picked (the server's `ANSWER_MAX`); ignored otherwise. */
export const ANSWER_MAX = 500;

/** What each kind's missing answer says: it names the other choice, so declining is one click away. */
const MISSING: Record<TailorQuestion["kind"], string> = {
  gap: 'Say where and how, or choose "No, I haven\'t".',
  number: 'Write the number, or choose "I don\'t know it".',
  conflict: 'Say what\'s true, or choose "Keep what the bank says".',
};

const answerDraft = z.object({ choice: z.enum(["yes", "no"]).nullable(), text: z.string() });

export type AnswerDraft = z.infer<typeof answerDraft>;
export interface AnswersValues {
  answers: AnswerDraft[];
}

/** The answers form for one pause: one draft per question, in the questions' order. */
export function answersSchema(questions: TailorQuestion[]) {
  return z.object({ answers: z.array(answerDraft) }).superRefine(({ answers }, ctx) => {
    answers.forEach((draft, i) => {
      const question = questions[i];
      if (!question) return;
      if (!draft.choice) {
        ctx.addIssue({ code: "custom", path: ["answers", i, "choice"], message: "Choose one." });
        return;
      }
      if (draft.choice === "no") return;
      const text = draft.text.trim();
      if (!text) ctx.addIssue({ code: "custom", path: ["answers", i, "text"], message: MISSING[question.kind] });
      else if (text.length > ANSWER_MAX) {
        ctx.addIssue({
          code: "custom",
          path: ["answers", i, "text"],
          message: `Keep it to ${ANSWER_MAX} characters or fewer.`,
        });
      }
    });
  });
}

/** One answer per question shown, a declined one included; text only with the first choice. */
export function toAnswers(questions: TailorQuestion[], { answers }: AnswersValues): TailorAnswer[] {
  return questions.map((q, i): TailorAnswer => {
    const draft = answers[i]!;
    return draft.choice === "yes"
      ? { question_id: q.id, has_experience: true, text: draft.text.trim() }
      : { question_id: q.id, has_experience: false };
  });
}
