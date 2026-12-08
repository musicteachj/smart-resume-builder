import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { FormProvider, useForm } from "react-hook-form";
import { describe, expect, it } from "vitest";

import { newProjectItem, type EditorValues } from "../editorSchema";
import { ProjectsSection } from "./ProjectsSection";

function Form({ children }: { children: ReactNode }) {
  const methods = useForm<EditorValues>({
    defaultValues: { content: { projects: [{ ...newProjectItem(), name: "Release Radar" }] } } as never,
  });
  return <FormProvider {...methods}>{children}</FormProvider>;
}

describe("ProjectsSection", () => {
  it("labels each project's Technologies input with its visible label", () => {
    render(
      <Form>
        <ProjectsSection />
      </Form>,
    );
    const input = screen.getByRole("textbox", { name: "Technologies" });
    expect(input).toHaveAttribute("placeholder", "Add a technology and press Enter");
  });
});
