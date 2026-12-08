import { Controller, useFormContext } from "react-hook-form";

import { TagInput } from "../components/TagInput";
import type { EditorValues } from "../editorSchema";

export function SkillsSection() {
  const { control } = useFormContext<EditorValues>();
  return (
    <Controller
      control={control}
      name="content.skills"
      render={({ field }) => (
        <>
          {/* The section's heading says "Skills"; this names the text input itself for screen readers. */}
          <label htmlFor="skills-input" className="sr-only">
            Add a skill
          </label>
          <TagInput
            id="skills-input"
            value={field.value}
            onChange={field.onChange}
            placeholder="Add a skill and press Enter"
          />
        </>
      )}
    />
  );
}
