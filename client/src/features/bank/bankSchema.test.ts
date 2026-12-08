import { describe, expect, it } from "vitest";

import { bankEntrySchema, defaultValues, serverErrors } from "./bankSchema";

const role = (bullets: string[]) => ({ ...defaultValues(null, "role"), title: "Engineer", bullets });

describe("bankEntrySchema", () => {
  it("counts only the bullets a save keeps toward the 12-bullet cap", () => {
    const twelve = Array.from({ length: 12 }, (_, i) => `Bullet ${i + 1}`);
    expect(bankEntrySchema.safeParse(role([...twelve, "  "])).success).toBe(true);
    const thirteen = bankEntrySchema.safeParse(role([...twelve, "One more"]));
    expect(thirteen.success).toBe(false);
    expect(thirteen.error?.issues[0]?.message).toBe("A role can have up to 12 bullets.");
  });
});

describe("serverErrors", () => {
  const axiosError = (status: number, data: unknown) => ({ isAxiosError: true, response: { status, data } });

  it("puts field messages on fields and detail on the form", () => {
    expect(serverErrors(axiosError(400, { title: ["Too long."], detail: "Refused." }))).toEqual({
      fields: { title: "Too long." },
      form: "Refused.",
    });
  });

  it("gives a nested list error (one bullet) a readable message", () => {
    expect(serverErrors(axiosError(400, { bullets: { 3: ["Too long."] } })).fields.bullets).toBe("Check this field.");
  });

  it("flags a 404 as gone and never passes on Django's text (each caller picks its own copy)", () => {
    expect(serverErrors(axiosError(404, { detail: "No BankEntry matches the given query." }))).toEqual({
      fields: {},
      gone: true,
    });
  });

  it("puts a list error on the entry's own detail field under that field, not in the banner", () => {
    expect(serverErrors(axiosError(400, { detail: ["Ensure this field has no more than 1000 characters."] }))).toEqual({
      fields: { detail: "Ensure this field has no more than 1000 characters." },
      form: undefined,
    });
  });
});
