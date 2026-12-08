import { describe, expect, it } from "vitest";

import type { TailorQuestion } from "@/api/generated/model";

import { answersSchema, postingSchema, toAnswers } from "./tailorSchema";

const question = (kind: TailorQuestion["kind"], id = kind): TailorQuestion => ({
  id,
  kind,
  topic: "Terraform",
  entry_id: null,
  text: "?",
  suggested_answer: null,
});

const messages = (result: { success: boolean; error?: { issues: { path: PropertyKey[]; message: string }[] } }) =>
  result.success ? [] : result.error!.issues.map((i) => [i.path.join("."), i.message]);

describe("postingSchema", () => {
  it("needs a posting of at most 8,000 characters", () => {
    expect(messages(postingSchema.safeParse({ posting: "   " }))).toEqual([
      ["posting", "Paste the job posting, or choose a file."],
    ]);
    expect(messages(postingSchema.safeParse({ posting: "x".repeat(8001) }))).toEqual([
      ["posting", "The posting is 8,001 characters. Keep it to 8,000."],
    ]);
    expect(postingSchema.safeParse({ posting: "x".repeat(8000) }).success).toBe(true);
  });
});

describe("answersSchema", () => {
  const questions = [question("gap"), question("number"), question("conflict")];
  const schema = answersSchema(questions);

  it("needs a choice for every question", () => {
    const empty = { choice: null, text: "" };
    expect(messages(schema.safeParse({ answers: [empty, empty, empty] })).map(([path]) => path)).toEqual([
      "answers.0.choice",
      "answers.1.choice",
      "answers.2.choice",
    ]);
  });

  it("needs an answer of 1 to 500 characters only with the first choice, worded per kind", () => {
    const result = schema.safeParse({
      answers: [
        { choice: "yes", text: " " },
        { choice: "yes", text: "x".repeat(501) },
        { choice: "no", text: "" },
      ],
    });
    expect(messages(result)).toEqual([
      ["answers.0.text", 'Say where and how, or choose "No, I haven\'t".'],
      ["answers.1.text", "Keep it to 500 characters or fewer."],
    ]);
  });

  it("turns drafts into one answer per question, text only with the first choice", () => {
    expect(
      toAnswers(questions, {
        answers: [
          { choice: "yes", text: "  Wrote modules.  " },
          { choice: "no", text: "ignored" },
          { choice: "no", text: "" },
        ],
      }),
    ).toEqual([
      { question_id: "gap", has_experience: true, text: "Wrote modules." },
      { question_id: "number", has_experience: false },
      { question_id: "conflict", has_experience: false },
    ]);
  });
});
