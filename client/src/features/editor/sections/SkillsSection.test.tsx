import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { FormProvider, useForm, useWatch } from "react-hook-form";
import { describe, expect, it } from "vitest";

import type { EditorValues } from "../editorSchema";
import { SkillsSection } from "./SkillsSection";

function Form({ children }: { children: ReactNode }) {
  const methods = useForm<EditorValues>({ defaultValues: { content: { skills: ["Go"] } } as never });
  return (
    <FormProvider {...methods}>
      {children}
      <Skills />
    </FormProvider>
  );
}

function Skills() {
  const skills = useWatch<EditorValues>({ name: "content.skills" }) as string[];
  return <output>{skills.join(", ")}</output>;
}

describe("SkillsSection", () => {
  it("names its text input, so a screen reader says what it adds", async () => {
    render(
      <Form>
        <SkillsSection />
      </Form>,
    );
    const input = screen.getByRole("textbox", { name: "Add a skill" });
    await userEvent.type(input, "Rust{Enter}");
    expect(screen.getByRole("status")).toHaveTextContent("Go, Rust");
  });
});
