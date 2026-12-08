import { useQueryClient } from "@tanstack/react-query";
import type { AxiosError } from "axios";
import { AlertTriangle, Database, FileText, Plus, RefreshCw } from "lucide-react";
import { useMemo, useState } from "react";

import {
  getBankEntriesListQueryKey,
  useBankEntriesCreate,
  useBankEntriesDestroy,
  useBankEntriesList,
  useBankEntriesPartialUpdate,
} from "@/api/generated/bank/bank";
import type { BankEntry, BankEntryKindEnum } from "@/api/generated/model";
import { MAIN_CONTENT_ID } from "@/components/layout/SkipLink";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Spinner } from "@/components/ui/Spinner";
import { cn } from "@/lib/utils";

import { BankEntryCard, SkillsCard } from "./BankEntryCard";
import { BankEntryForm } from "./BankEntryForm";
import { serverErrors, type BankEntryPayload } from "./bankSchema";
import { KINDS } from "./kinds";
import { StartFreshDialog } from "./StartFreshDialog";

type Filter = "all" | BankEntryKindEnum;

/** Kinds whose cards hold their attached facts. A fact about a skill (or another fact) gets its own card. */
const NESTS_FACTS = new Set<BankEntryKindEnum>(["role", "project", "education"]);

/** The server's cap on entries (`BANK_MAX_ENTRIES`). The page learns it is reached from the count, and a refusal refetches the list. */
const BANK_MAX_ENTRIES = 200;
const FULL_NOTE_ID = "bank-full-note";

const countLabel = (n: number) => `${n} ${n === 1 ? "entry" : "entries"}`;

export function BankPage() {
  const queryClient = useQueryClient();
  const { data, isLoading, isError, refetch } = useBankEntriesList();
  const create = useBankEntriesCreate();
  const patch = useBankEntriesPartialUpdate();
  const destroy = useBankEntriesDestroy();

  const [filter, setFilter] = useState<Filter>("all");
  // The kind a new entry starts as is fixed when the form opens, so a refetch that changes the filter can't touch it.
  // `opened` counts openings, so a save that finishes late only closes the form it came from.
  const [form, setForm] = useState<{ open: boolean; entry: BankEntry | null; kind: BankEntryKindEnum; opened: number }>({
    open: false,
    entry: null,
    kind: "role",
    opened: 0,
  });
  const [fresh, setFresh] = useState<{ open: boolean; mode: "fill" | "replace" }>({ open: false, mode: "fill" });
  const [toDelete, setToDelete] = useState<BankEntry | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  // A short polite note (role="status"), such as a fill that found the bank already had entries.
  const [notice, setNotice] = useState("");

  const entries = useMemo(() => data ?? [], [data]);
  const view = useMemo(() => {
    const byId = new Map(entries.map((e) => [e.id, e]));
    const counts = Object.fromEntries(KINDS.map((k) => [k.id, 0])) as Record<BankEntryKindEnum, number>;
    const nested = new Map<string, BankEntry[]>();
    const children = new Map<string, number>();
    for (const e of entries) {
      counts[e.kind] += 1;
      if (e.kind !== "fact" || !e.parent) continue;
      children.set(e.parent, (children.get(e.parent) ?? 0) + 1);
      const parent = byId.get(e.parent);
      if (parent && NESTS_FACTS.has(parent.kind)) nested.set(parent.id, [...(nested.get(parent.id) ?? []), e]);
    }
    const isNested = (e: BankEntry) => !!e.parent && nested.get(e.parent)?.includes(e) === true;
    return { byId, counts, nested, children, isNested };
  }, [entries]);

  // A filter whose last entry was deleted goes back to All, and stays there when that kind comes back.
  if (filter !== "all" && data && view.counts[filter] === 0) setFilter("all");
  const active: Filter = filter !== "all" && view.counts[filter] === 0 ? "all" : filter;
  const refresh = () => queryClient.invalidateQueries({ queryKey: getBankEntriesListQueryKey() });

  const openForm = (entry: BankEntry | null) =>
    setForm((f) => ({ open: true, entry, kind: active === "all" ? "role" : active, opened: f.opened + 1 }));
  const openFresh = (mode: "fill" | "replace") => {
    setNotice("");
    setFresh({ open: true, mode });
  };
  const closeForm = () => setForm((f) => ({ ...f, open: false }));

  const save = async (payload: BankEntryPayload) => {
    const opened = form.opened;
    try {
      if (form.entry) await patch.mutateAsync({ id: form.entry.id, data: payload });
      else await create.mutateAsync({ data: payload });
    } catch (err) {
      // The entry, or the entry a fact is attached to, was deleted elsewhere (another tab, or a Start fresh there):
      // refresh the list (and so the "Attached to" choices). The form stays open and says so.
      const { gone, parentGone } = serverErrors(err);
      if (!form.entry && (err as AxiosError<{ code?: unknown }>)?.response?.data?.code === "bank_full") {
        // The cached count was behind (another tab filled the bank): refetch so the true count arrives.
        await refresh();
      }
      if (gone || parentGone) await refresh();
      throw err;
    }
    await refresh();
    // Close only the form this save came from (it may have closed, and another opened, while the request ran).
    setForm((f) => (f.open && f.opened === opened ? { ...f, open: false } : f));
  };

  const confirmDelete = async () => {
    if (!toDelete || deleting) return;
    setDeleting(true);
    setDeleteError("");
    try {
      try {
        await destroy.mutateAsync({ id: toDelete.id });
      } catch (err) {
        // Already gone (deleted in another tab): that's what was asked for.
        if (!serverErrors(err).gone) throw err;
      }
      // Close once the entry is gone, so focus doesn't return to a button about to unmount.
      await refresh();
      setToDelete(null);
      if (form.entry?.id === toDelete.id) closeForm();
    } catch (err) {
      setDeleteError(serverErrors(err).form ?? "We couldn't delete this entry. Please try again.");
    } finally {
      setDeleting(false);
    }
  };

  const deleteDescription = (entry: BankEntry) => {
    const n = view.children.get(entry.id) ?? 0;
    const what = n ? `"${entry.title}" and its ${n} attached fact${n === 1 ? "" : "s"}` : `"${entry.title}"`;
    return `${what} will be permanently deleted. This can't be undone.`;
  };

  const actions = { onEdit: openForm, onDelete: setToDelete };
  const total = entries.length;
  const full = total >= BANK_MAX_ENTRIES;
  const shownKinds = KINDS.filter((k) => active === "all" || active === k.id);

  const groupEntries = (kind: BankEntryKindEnum): BankEntry[] => {
    const ofKind = entries.filter((e) => e.kind === kind);
    // In All (and the parent kinds' filters) a nested fact shows inside its entry's card only.
    return kind === "fact" && active !== "fact" ? ofKind.filter((e) => !view.isNested(e)) : ofKind;
  };

  return (
    <main id={MAIN_CONTENT_ID} tabIndex={-1} className="mx-auto max-w-6xl px-6 py-10 focus:outline-none">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="font-display text-4xl font-semibold text-foreground">Experience bank</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {isLoading
              ? "Loading…"
              : total === 0
                ? "No entries yet"
                : `${countLabel(total)}. Tailoring builds each resume from these and cites them.`}
          </p>
          {full && (
            <p id={FULL_NOTE_ID} className="mt-1 text-sm text-foreground">
              Your bank is full ({BANK_MAX_ENTRIES} entries). Delete some to add more.
            </p>
          )}
        </div>
        {total > 0 && (
          <div className="flex shrink-0 items-center gap-2">
            <Button variant="secondary" onClick={() => openFresh("replace")}>
              <RefreshCw className="h-4 w-4" aria-hidden /> Start fresh from a resume
            </Button>
            <Button
              onClick={() => {
                // aria-disabled, not disabled: the dialog returns focus here, and a disabled button can't take it.
                if (!full) openForm(null);
              }}
              aria-disabled={full ? "true" : undefined}
              aria-describedby={full ? FULL_NOTE_ID : undefined}
              className={full ? "cursor-not-allowed opacity-50" : undefined}
            >
              <Plus className="h-4 w-4" aria-hidden /> Add entry
            </Button>
          </div>
        )}
      </div>

      {/* Always in the page, so a new note is announced (politely) when it appears. */}
      <p role="status" className={notice ? "mt-4 text-sm text-foreground" : "sr-only"}>
        {notice}
      </p>

      {isLoading ? (
        <div className="mt-16 flex justify-center">
          <Spinner className="h-6 w-6 text-muted-foreground" />
        </div>
      ) : isError && !data ? (
        <Card className="mt-8 px-6 py-10 text-center">
          <p role="alert" className="text-foreground">
            We couldn't load your experience bank.
          </p>
          <Button variant="secondary" className="mt-4" onClick={() => void refetch?.()}>
            Try again
          </Button>
        </Card>
      ) : (
        <>
          {isError && (
            // A background refresh failed: keep what was loaded, and say it may be out of date.
            <div
              role="alert"
              className="mt-6 flex items-center justify-between gap-4 rounded-md border border-warning/30 bg-warning/5 px-4 py-2.5 text-sm text-foreground"
            >
              <span className="flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 shrink-0 text-warning" aria-hidden />
                We couldn't refresh your experience bank. What you see may be out of date.
              </span>
              <Button variant="secondary" size="sm" onClick={() => void refetch?.()}>
                Try again
              </Button>
            </div>
          )}
          {total === 0 ? (
            <Card className="mt-8 flex flex-col items-center px-6 py-16 text-center">
              <span className="flex h-14 w-14 items-center justify-center rounded-lg bg-surface-variant text-muted-foreground">
                <Database className="h-6 w-6" aria-hidden />
              </span>
              <h2 className="mt-5 font-display text-2xl font-semibold text-foreground">Fill your experience bank</h2>
              <p className="mt-2 max-w-sm text-muted-foreground">
                Copy in a resume you already have, then add the details and numbers that didn't fit on the page. Tailoring
                only uses what's here.
              </p>
              <div className="mt-6 flex items-center gap-2">
                <Button variant="secondary" onClick={() => openForm(null)}>
                  <Plus className="h-4 w-4" aria-hidden /> Add entry
                </Button>
                <Button onClick={() => openFresh("fill")}>
                  <FileText className="h-4 w-4" aria-hidden /> Copy from a resume
                </Button>
              </div>
            </Card>
          ) : (
            <>
              <div role="group" aria-label="Show" className="mb-6 mt-7 flex flex-wrap gap-2">
                {[{ id: "all" as const, plural: "All" }, ...KINDS]
                  .filter((k) => k.id === "all" || view.counts[k.id] > 0)
                  .map((k) => {
                    const pressed = active === k.id;
                    const count = k.id === "all" ? total : view.counts[k.id];
                    return (
                      <button
                        key={k.id}
                        type="button"
                        aria-pressed={pressed}
                        onClick={() => setFilter(k.id)}
                        className={cn(
                          "inline-flex items-center gap-1.5 rounded-md border bg-surface px-3 py-1.5 text-sm text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
                          pressed ? "border-accent ring-2 ring-accent" : "border-border hover:bg-surface-variant",
                        )}
                      >
                        {k.plural} <span className="tabular-nums text-muted-foreground">{count}</span>
                      </button>
                    );
                  })}
              </div>

              <div className="space-y-8">
                {shownKinds.map((k) => {
                  const list = groupEntries(k.id);
                  if (list.length === 0) return null;
                  const headingId = `bank-group-${k.id}`;
                  return (
                    <section key={k.id} aria-labelledby={headingId}>
                      <h2
                        id={headingId}
                        // An eyebrow label: Inter (the base layer gives headings the display serif).
                        className="mb-2.5 font-sans text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground"
                      >
                        {k.plural}
                      </h2>
                      {k.id === "skill" ? (
                        <SkillsCard skills={list} onEdit={openForm} />
                      ) : (
                        <div className="space-y-3">
                          {list.map((e) => (
                            <BankEntryCard
                              key={e.id}
                              entry={e}
                              facts={view.nested.get(e.id)}
                              about={e.parent ? view.byId.get(e.parent)?.title : undefined}
                              {...actions}
                            />
                          ))}
                        </div>
                      )}
                    </section>
                  );
                })}
              </div>
            </>
          )}
        </>
      )}

      <BankEntryForm
        open={form.open}
        onOpenChange={(open) => (open ? setForm((f) => ({ ...f, open })) : closeForm())}
        entry={form.entry}
        defaultKind={form.kind}
        parents={entries.filter((e) => e.kind !== "fact")}
        onSubmit={save}
        onDelete={setToDelete}
      />

      <StartFreshDialog
        open={fresh.open}
        mode={fresh.mode}
        entryCount={total}
        onOpenChange={(open) => setFresh((f) => ({ ...f, open }))}
        onAlreadyFilled={() => setNotice("Your bank already has entries, so nothing was copied.")}
      />

      <ConfirmDialog
        open={toDelete !== null}
        onOpenChange={(open) => {
          if (open || deleting) return;
          setToDelete(null);
          setDeleteError("");
        }}
        error={deleteError}
        title="Delete entry?"
        description={toDelete ? deleteDescription(toDelete) : undefined}
        confirmLabel="Delete"
        destructive
        loading={deleting}
        onConfirm={() => void confirmDelete()}
      />
    </main>
  );
}
