import { X } from "lucide-react";
import { useState, type KeyboardEvent, type Ref } from "react";

import { Input } from "@/components/ui/Input";

interface TagInputProps {
  value: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
  /** The text input's id, so a `<label htmlFor>` (or `Field`) names it. */
  id?: string;
  /** Passed to the text input (`Field` sets these for its hint or error). */
  "aria-describedby"?: string;
  "aria-invalid"?: boolean | "true" | "false";
  /** The text input (a plain prop in React 19), so a form can focus it, as RHF's `field.ref` does. */
  ref?: Ref<HTMLInputElement>;
}

export function TagInput({ value, onChange, placeholder, ref, ...inputProps }: TagInputProps) {
  const [draft, setDraft] = useState("");

  const add = () => {
    const v = draft.trim();
    if (v && !value.includes(v)) onChange([...value, v]);
    setDraft("");
  };

  const remove = (i: number) => onChange(value.filter((_, idx) => idx !== i));

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      add();
    } else if (e.key === "Backspace" && !draft && value.length) {
      remove(value.length - 1);
    }
  };

  return (
    <div>
      {value.length > 0 && (
        <div className="mb-2 flex flex-wrap gap-1.5">
          {value.map((tag, i) => (
            <span
              key={`${tag}-${i}`}
              className="inline-flex items-center gap-1 rounded-sm bg-surface-variant px-2 py-0.5 text-xs text-foreground"
            >
              {tag}
              <button
                type="button"
                onClick={() => remove(i)}
                aria-label={`Remove ${tag}`}
                className="text-muted-foreground hover:text-foreground"
              >
                <X className="h-3 w-3" />
              </button>
            </span>
          ))}
        </div>
      )}
      <Input
        ref={ref}
        {...inputProps}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={onKeyDown}
        onBlur={add}
        placeholder={placeholder ?? "Type and press Enter"}
      />
    </div>
  );
}
