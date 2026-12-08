import { zodResolver } from "@hookform/resolvers/zod";
import { ChevronDown, Trash2 } from "lucide-react";
import { forwardRef, useId, useState, type SelectHTMLAttributes } from "react";
import { Controller, useForm, useWatch } from "react-hook-form";

import type { BankEntry, BankEntryKindEnum } from "@/api/generated/model";
import { Button } from "@/components/ui/Button";
import { Field } from "@/components/ui/Field";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { Textarea } from "@/components/ui/Textarea";
import { useDiscardConfirm } from "@/components/ui/useDiscardConfirm";
import { BulletEditor } from "@/features/editor/components/BulletEditor";
import { TagInput } from "@/features/editor/components/TagInput";
import { cn } from "@/lib/utils";

import {
  bankEntrySchema,
  defaultValues,
  ENTRY_GONE,
  serverErrors,
  toPayload,
  type BankEntryPayload,
  type BankEntryValues,
} from "./bankSchema";
import { factText, KINDS, kindLabel } from "./kinds";
import { provenance } from "./provenance";

const DISCARD_COPY = {
  title: "Discard your changes?",
  description: "Your changes to this entry won't be saved.",
  confirmLabel: "Discard",
};

const FIELD_NAMES = new Set<keyof BankEntryValues>([
  "title",
  "organization",
  "location",
  "start_date",
  "end_date",
  "bullets",
  "tags",
  "detail",
  "parent",
]);

interface BankEntryFormProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The entry to edit, or null to add one. */
  entry: BankEntry | null;
  /** The kind a new entry starts as. */
  defaultKind?: BankEntryKindEnum;
  /** Entries a fact can attach to (every non-fact entry). */
  parents: BankEntry[];
  /** Saves the entry; rejects with the API error when the server refuses it. */
  onSubmit: (payload: BankEntryPayload) => Promise<void>;
  /** Asks to delete the entry being edited (the caller confirms first). */
  onDelete: (entry: BankEntry) => void;
}

const NativeSelect = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement>>(
  ({ className, children, ...props }, ref) => (
    <div className="relative">
      <select
        ref={ref}
        className={cn(
          "flex h-10 w-full appearance-none rounded-md border border-input-border bg-surface pl-3 pr-9 text-sm text-foreground",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1 focus-visible:ring-offset-background",
          className,
        )}
        {...props}
      >
        {children}
      </select>
      <ChevronDown
        className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
        aria-hidden
      />
    </div>
  ),
);
NativeSelect.displayName = "NativeSelect";

function describe(entry: BankEntry | null): string {
  if (!entry) return "Tailoring builds resumes only from what's in your bank, so add the details and numbers worth keeping.";
  const { text, question } = provenance(entry);
  const asked = question ? ` Asked: ${question}${/[.?!]$/.test(question) ? "" : "."}` : "";
  return `${text}.${asked} Saving marks it as edited by you.`;
}

/**
 * Add or edit one bank entry, in the shared Modal. Fields follow the entry's kind.
 *
 * Each opening (or a different entry opened in place) mounts a fresh form, so its very first frame already shows that
 * entry. Nothing else remounts it: a refetch that changes the page's filter, and so `defaultKind`, keeps what was typed.
 */
export function BankEntryForm(props: BankEntryFormProps) {
  const { open, entry } = props;
  const [session, setSession] = useState({ n: 0, open, entry });
  if (open !== session.open || (open && entry !== session.entry)) {
    const opening = open && (!session.open || entry !== session.entry);
    setSession({ n: opening ? session.n + 1 : session.n, open, entry });
  }
  return <EntryDialog key={session.n} {...props} />;
}

function EntryDialog({
  open,
  onOpenChange,
  entry,
  defaultKind = "role",
  parents,
  onSubmit,
  onDelete,
}: BankEntryFormProps) {
  const id = useId();
  const [formError, setFormError] = useState("");
  const {
    register,
    control,
    handleSubmit,
    setError,
    clearErrors,
    getValues,
    setValue,
    formState: { errors, isDirty, isSubmitting },
  } = useForm<BankEntryValues>({
    resolver: zodResolver(bankEntrySchema),
    mode: "onTouched",
    defaultValues: defaultValues(entry, defaultKind),
    // RHF focuses in the order fields were first registered, which isn't the on-screen order once the kind changes
    // (Role's Title registers before Fact's fields exist). `focusFirstInvalid` goes by position instead.
    shouldFocusError: false,
  });
  const kind = useWatch({ control, name: "kind" });
  const discard = useDiscardConfirm(DISCARD_COPY);

  const close = () => onOpenChange(false);
  // No closing (X, Esc, overlay) while a save is in flight: its result belongs to this form.
  const requestOpenChange = (next: boolean) => {
    if (!next && isSubmitting) return;
    onOpenChange(next);
  };
  // The bullets' focus target for "focus the first invalid field": the first bullet that's too long, else the first.
  const focusBullets = (group: HTMLElement) => {
    const boxes = group.querySelectorAll("textarea");
    const tooLong = (getValues("bullets") ?? []).findIndex((b) => b.length > 500);
    (boxes[Math.max(tooLong, 0)] ?? group).focus();
  };
  const cancel = () => discard.confirm(isDirty, close);

  const f = (name: string) => `${id}-${name}`;

  /** Focus the invalid field that comes first on screen, among those the current kind shows (a field the kind hides
   * isn't rendered, so it has no element). Each field's control carries the id `f(name)`; for the bullets, it's
   * their group. */
  const focusFirstInvalid = (names: string[]) => {
    const targets = names
      .map((name) => document.getElementById(f(name)))
      .filter((el): el is HTMLElement => el !== null);
    targets.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));
    const first = targets[0];
    if (!first) return;
    if (first.id === f("bullets")) focusBullets(first);
    else first.focus();
  };

  const submit = handleSubmit(async (values) => {
    setFormError("");
    try {
      await onSubmit(toPayload(values));
    } catch (err) {
      const { fields, form, gone, parentGone } = serverErrors(err);
      if (gone) {
        setFormError(ENTRY_GONE);
        return;
      }
      // The chosen parent is gone (the page refreshes the choices): clear it, so the form holds what the select
      // shows ("Nothing (a standalone fact)"). Saving as is then saves a standalone fact; or the person picks another.
      if (parentGone) setValue("parent", "", { shouldDirty: true });
      const placed: string[] = [];
      const unplaced: string[] = [];
      for (const [name, message] of Object.entries(fields)) {
        if (FIELD_NAMES.has(name as keyof BankEntryValues)) {
          setError(name as keyof BankEntryValues, { message });
          placed.push(name);
        } else {
          unplaced.push(message);
        }
      }
      focusFirstInvalid(placed);
      const fallback = placed.length ? undefined : "We couldn't save this entry. Please try again.";
      setFormError(form ?? unplaced[0] ?? fallback ?? "");
    }
  }, (invalid) => focusFirstInvalid(Object.keys(invalid)));

  const err = (name: keyof BankEntryValues) => errors[name]?.message as string | undefined;
  // A list's error is on the list (too many) or on one item (too long).
  const bulletError = errors.bullets?.message ?? errors.bullets?.find?.((b) => b?.message)?.message;
  const tagsError = errors.tags?.message ?? errors.tags?.find?.((t) => t?.message)?.message;

  const titleLabel = { role: "Title", project: "Name", skill: "Skill", education: "Degree", fact: "Short label" }[kind];

  return (
    <Modal
      open={open}
      onOpenChange={requestOpenChange}
      size="lg"
      title={entry ? `Edit ${kindLabel(entry.kind)}` : "Add entry"}
      description={describe(entry)}
      confirmDiscard={{ when: isDirty && !isSubmitting, ...DISCARD_COPY }}
    >
      <form onSubmit={submit} noValidate className="space-y-4">
        {formError && (
          <p role="alert" className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
            {formError}
          </p>
        )}

        {!entry && (
          <Field label="Kind" htmlFor={f("kind")}>
            <NativeSelect
              id={f("kind")}
              // Another kind shows other fields: drop the last kind's messages so none lands on the wrong field.
              {...register("kind", { onChange: () => clearErrors() })}
            >
              {KINDS.map((k) => (
                <option key={k.id} value={k.id}>
                  {k.label.charAt(0).toUpperCase() + k.label.slice(1)}
                </option>
              ))}
            </NativeSelect>
          </Field>
        )}

        {kind === "fact" ? (
          <>
            <Field label="Fact" htmlFor={f("detail")} error={err("detail")} hint="A detail or number worth keeping, in your own words.">
              <Textarea id={f("detail")} rows={3} {...register("detail")} />
            </Field>
            <Field
              label={titleLabel}
              htmlFor={f("title")}
              error={err("title")}
              hint="Optional. Leave blank to use the start of the fact."
            >
              <Input id={f("title")} {...register("title")} />
            </Field>
            <Field label="Attached to" htmlFor={f("parent")} error={err("parent")}>
              <NativeSelect id={f("parent")} {...register("parent")}>
                <option value="">Nothing (a standalone fact)</option>
                {parents
                  .filter((p) => p.id !== entry?.id)
                  .map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.kind === "fact" ? factText(p) : p.title} ({kindLabel(p.kind)})
                    </option>
                  ))}
              </NativeSelect>
            </Field>
          </>
        ) : (
          <div className={cn("grid gap-4", kind === "skill" ? "grid-cols-1" : "grid-cols-2")}>
            <Field label={titleLabel} htmlFor={f("title")} error={err("title")}>
              <Input id={f("title")} {...register("title")} />
            </Field>
            {(kind === "role" || kind === "education") && (
              <Field label={kind === "role" ? "Organization" : "School"} htmlFor={f("organization")} error={err("organization")}>
                <Input id={f("organization")} {...register("organization")} />
              </Field>
            )}
            {kind === "education" && (
              <Field label="Graduated" htmlFor={f("end_date")} error={err("end_date")} hint="YYYY-MM">
                <Input id={f("end_date")} inputMode="numeric" {...register("end_date")} />
              </Field>
            )}
          </div>
        )}

        {kind === "role" && (
          <div className="grid grid-cols-3 gap-4">
            <Field label="Location" htmlFor={f("location")} error={err("location")}>
              <Input id={f("location")} {...register("location")} />
            </Field>
            <Field label="Start" htmlFor={f("start_date")} error={err("start_date")} hint="YYYY-MM">
              <Input id={f("start_date")} inputMode="numeric" {...register("start_date")} />
            </Field>
            <Field label="End" htmlFor={f("end_date")} error={err("end_date")} hint="YYYY-MM. Leave blank if current.">
              <Input id={f("end_date")} inputMode="numeric" {...register("end_date")} />
            </Field>
          </div>
        )}

        {(kind === "project" || kind === "education") && (
          <Field
            label={kind === "project" ? "Description" : "Details"}
            htmlFor={f("detail")}
            error={err("detail")}
            hint={kind === "education" ? "Honors, GPA, or coursework." : undefined}
          >
            <Textarea id={f("detail")} rows={3} {...register("detail")} />
          </Field>
        )}

        {kind === "project" && (
          <Controller
            control={control}
            name="tags"
            render={({ field }) => (
              // Field names the text input and ties its hint or error to it.
              <Field label="Technologies" htmlFor={f("tags")} error={tagsError} hint="Press Enter after each one.">
                <TagInput
                  ref={field.ref}
                  id={f("tags")}
                  value={field.value}
                  onChange={field.onChange}
                  placeholder="Type a technology"
                />
              </Field>
            )}
          />
        )}

        {kind === "role" && (
          <div role="group" aria-labelledby={f("bullets-label")}>
            <p id={f("bullets-label")} className="mb-1.5 text-sm font-semibold text-foreground">
              Bullets
            </p>
            <Controller
              control={control}
              name="bullets"
              render={({ field }) => (
                <div
                  tabIndex={-1}
                  className="focus:outline-none"
                  id={f("bullets")}
                >
                  <BulletEditor value={field.value} onChange={field.onChange} improve={false} />
                </div>
              )}
            />
            {bulletError && (
              <p role="alert" className="mt-1.5 text-sm text-destructive">
                {bulletError}
              </p>
            )}
          </div>
        )}

        <div className="flex items-center justify-between gap-3 pt-2">
          {entry ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => onDelete(entry)}
              // Like Cancel: deleting would close the form while its save is still being sent.
              disabled={isSubmitting}
              className="gap-1.5 text-destructive hover:bg-destructive/10"
            >
              <Trash2 className="h-4 w-4" aria-hidden /> Delete entry
            </Button>
          ) : (
            <span />
          )}
          <div className="flex gap-3">
            <Button type="button" variant="secondary" size="sm" onClick={cancel} disabled={isSubmitting}>
              Cancel
            </Button>
            <Button type="submit" size="sm" loading={isSubmitting}>
              Save
            </Button>
          </div>
        </div>
      </form>
      {discard.dialog}
    </Modal>
  );
}
