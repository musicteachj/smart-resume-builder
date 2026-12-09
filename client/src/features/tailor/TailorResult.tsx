import { CheckCircle2, Hash, MinusCircle } from "lucide-react";
import { Fragment, useState, type ReactNode, type Ref } from "react";
import { Link } from "react-router-dom";

import type { BankEntry, Resume, TailorCited, TailorResult as Result } from "@/api/generated/model";
import { Button } from "@/components/ui/Button";
import { ScoreMeter } from "@/features/ai/ScoreMeter";
import { dateRange, formatMonth, joinTruthy } from "@/features/templates/documentFormat";
import { normalizeSectionOrder, type SectionKey } from "@/features/templates/sections";
import { getDocumentFontFamily, getTemplate } from "@/features/templates/templates";
import { cn } from "@/lib/utils";

import { SourcePopover } from "./SourcePopover";

const MATCH_CAPTION = "Match with the posting: under 50 needs work · 50 to 74 good · 75+ strong.";

/** A claim's last word at most this long is kept on one line with its markers; a longer one (a URL) may wrap. */
const MAX_PAIRED_WORD = 24;

const eyebrow = "font-sans text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground";

/** The match score, or a line saying the run has none. */
export function MatchScore({ result }: { result: Result }) {
  if (result.match_score === null) {
    return <p className="text-sm text-muted-foreground">No match score for this run.</p>;
  }
  return (
    <div className="space-y-2">
      <ScoreMeter score={result.match_score} caption={MATCH_CAPTION} label="Match with the posting" />
      {result.score_before_removal && (
        <p className="text-xs text-muted-foreground">Scored before the claims it couldn't verify were removed.</p>
      )}
    </div>
  );
}

/** What the fact-check changed: claims an answer fixed, and claims removed because the bank can't back them up. */
export function FactCheck({ result }: { result: Result }) {
  // The server lists the conflicts an answer settled (`fixed`; a declined question is never there). One the last
  // fact-check removed after all isn't shown as fixed. A run saved before `fixed` existed has none.
  const fixed = (result.fixed ?? []).filter((f) => !result.removed.includes(f.claim));
  return (
    <div>
      <h2 className={cn(eyebrow, "border-t border-border pt-4")}>Fact-check</h2>
      {fixed.length === 0 && result.removed.length === 0 ? (
        <p className="mt-2 text-sm text-foreground">Every claim traces to your bank.</p>
      ) : (
        <ul className="mt-1 divide-y divide-border">
          {fixed.map((f, i) => (
            <li key={`fixed-${i}`} className="flex gap-2.5 py-2.5 text-sm text-foreground">
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-hidden />
              <p>
                <span className="font-semibold">Fixed with your answer:</span> "{f.claim}"
              </p>
            </li>
          ))}
          {result.removed.map((claim, i) => (
            <li key={`removed-${i}`} className="flex gap-2.5 py-2.5 text-sm text-foreground">
              <MinusCircle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
              <p>
                <span className="font-semibold">Removed, couldn't verify:</span> "{claim}"{" "}
                <Link
                  to="/bank"
                  className="rounded-sm underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  Add it to your experience bank
                </Link>{" "}
                if it's true.
              </p>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The score and the fact-check, stacked (the tablet layout; the desktop rail places them around the steps). */
export function ResultSummary({ result }: { result: Result }) {
  return (
    <div className="space-y-5">
      <MatchScore result={result} />
      <FactCheck result={result} />
    </div>
  );
}

interface TailorResultProps {
  result: Result;
  /** The resume the run saved (header, education, projects); undefined while it loads or once it's deleted. */
  savedResume: Resume | undefined;
  /** False when the run's resume has been deleted since. */
  saved?: boolean;
  /** True while the saved resume is being read: nothing is said yet, as the read may find it deleted. */
  savedLoading?: boolean;
  entries: BankEntry[];
  headingRef: Ref<HTMLHeadingElement>;
  /** Shown beside Show sources (Start over). */
  actions?: ReactNode;
}

/** A claim's sources, each once (a claim may list the same entry twice). */
const uniqueIds = (c: TailorCited) => [...new Set(c.entry_ids)];

/** Number each cited entry once, in the order the preview shows them. */
function numberSources(result: Result): Map<string, number> {
  const numbers = new Map<string, number>();
  const cite = (c: TailorCited) => uniqueIds(c).forEach((id) => numbers.has(id) || numbers.set(id, numbers.size + 1));
  result.draft.roles.forEach((r) => r.bullets.forEach(cite));
  result.draft.skills.forEach(cite);
  return numbers;
}

/** The finished run: where it was saved, and a preview of the tailored resume whose lines cite their bank entries. */
export function TailorResult({
  result,
  savedResume,
  saved = true,
  savedLoading = false,
  entries,
  headingRef,
  actions,
}: TailorResultProps) {
  const [showSources, setShowSources] = useState(true);
  const byId = new Map(entries.map((e) => [e.id, e]));
  const numbers = numberSources(result);

  /** A claim's text with its markers, the last word and the markers kept on one line (a marker never wraps alone). */
  const cited = (c: TailorCited) => {
    const ids = uniqueIds(c);
    if (!showSources || ids.length === 0) return c.text;
    const text = c.text.trimEnd();
    const lastWord = text.search(/\S*$/);
    // A very long last word (a URL, "PostgreSQL/MySQL/SQLite") can't be kept whole on a line: let the markers follow it.
    if (text.length - lastWord > MAX_PAIRED_WORD) {
      return (
        <>
          {text}
          {ids.map((id) => (
            <SourcePopover key={id} n={numbers.get(id)!} entry={byId.get(id)} />
          ))}
        </>
      );
    }
    return (
      <>
        {text.slice(0, lastWord)}
        <span className="whitespace-nowrap">
          {text.slice(lastWord)}
          {ids.map((id) => (
            <SourcePopover key={id} n={numbers.get(id)!} entry={byId.get(id)} />
          ))}
        </span>
      </>
    );
  };

  const content = savedResume?.content;
  const pi = content?.personalInfo;
  const { draft } = result;
  const sections: Record<SectionKey, ReactNode> = {
    summary: draft.summary ? (
      <DocSection title="Summary">
        <p className="text-[12.5px] leading-relaxed">{draft.summary}</p>
      </DocSection>
    ) : null,
    experience:
      draft.roles.length > 0 ? (
        <DocSection title="Experience">
          <div className="space-y-3">
            {draft.roles.map((role, i) => {
              const entry = byId.get(role.entry_id);
              return (
                <div key={`${role.entry_id}-${i}`}>
                  {entry && (
                    <div className="flex items-baseline justify-between gap-4 text-[13px]">
                      <p>
                        <span className="font-bold">{entry.title}</span>
                        {entry.organization && `, ${entry.organization}`}
                      </p>
                      <span className="shrink-0 text-[11px] text-muted-foreground">
                        {dateRange(entry.start_date, entry.end_date)}
                      </span>
                    </div>
                  )}
                  <ul className="mt-1 list-disc space-y-1 pl-5 text-[12px] leading-snug">
                    {role.bullets.map((b, j) => (
                      <li key={j}>{cited(b)}</li>
                    ))}
                  </ul>
                </div>
              );
            })}
          </div>
        </DocSection>
      ) : null,
    skills:
      draft.skills.length > 0 ? (
        <DocSection title="Skills">
          <p className="text-[12px] leading-relaxed">
            {draft.skills.map((s, i) => (
              <Fragment key={`${s.text}-${i}`}>
                {i > 0 && ", "}
                {cited(s)}
              </Fragment>
            ))}
          </p>
        </DocSection>
      ) : null,
    education:
      content && content.education.length > 0 ? (
        <DocSection title="Education">
          <div className="space-y-2">
            {content.education.map((e) => (
              <div key={e.id}>
                <div className="flex items-baseline justify-between gap-4">
                  <p className="text-[13px] font-bold">{e.school}</p>
                  <span className="shrink-0 text-[11px] text-muted-foreground">{formatMonth(e.graduationDate)}</span>
                </div>
                <p className="text-[12px] italic text-muted-foreground">{joinTruthy([e.degree, e.field], ", ")}</p>
              </div>
            ))}
          </div>
        </DocSection>
      ) : null,
    projects:
      content?.projects && content.projects.length > 0 ? (
        <DocSection title="Projects">
          <div className="space-y-2">
            {content.projects.map((p) => (
              <div key={p.id}>
                <p className="text-[13px] font-bold">{p.name}</p>
                {p.description && <p className="text-[12px] leading-snug">{p.description}</p>}
              </div>
            ))}
          </div>
        </DocSection>
      ) : null,
  };

  // The same face as the PDF: the resume's chosen document font, else its template's default (as ResumeDocument).
  const sans = getTemplate(savedResume?.template ?? "classic").font === "sans";
  const fontFamily = getDocumentFontFamily(savedResume?.document_font);
  const contact = pi ? joinTruthy([pi.location, pi.email, pi.phone], " · ") : "";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <h1 ref={headingRef} tabIndex={-1} className="font-display text-2xl font-semibold text-foreground focus:outline-none">
            Your tailored resume
          </h1>
          <p className="mt-1 min-h-5 text-sm text-muted-foreground">
            {!saved
              ? "The tailored resume was deleted."
              : savedResume
                ? `Saved as "${savedResume.title}".`
                : savedLoading
                  ? null
                  : "Saved as a new resume."}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {actions}
          <Button
            variant="secondary"
            size="sm"
            aria-pressed={showSources}
            onClick={() => setShowSources((v) => !v)}
            className="aria-pressed:border-input-border aria-pressed:bg-surface-variant"
          >
            <Hash className="h-4 w-4" aria-hidden /> Show sources
          </Button>
        </div>
      </div>

      {/* Below 1024px there is no rail: the score and the fact-check come first. */}
      <div className="lg:hidden">
        <ResultSummary result={result} />
      </div>

      <section aria-label="Tailored resume preview" className="rounded-lg bg-surface-variant p-4 sm:p-6">
        {/* The document stays light in dark mode (theme-light keeps the light tokens), as in the editor, and keeps
            its own typeface. */}
        <article
          style={fontFamily ? { fontFamily } : undefined}
          className={cn(
            "theme-light resume-document mx-auto max-w-[816px] bg-surface p-[clamp(28px,4vw,52px)] text-foreground shadow-medium",
            sans ? "font-document-sans" : "font-document",
          )}
        >
          {pi && (
            <header className="text-center">
              <h2 className="text-[26px] font-bold leading-tight">{pi.name || "Your Name"}</h2>
              {pi.headline && <p className="mt-0.5 text-[13px] italic text-muted-foreground">{pi.headline}</p>}
              {contact && <p className="mt-1.5 text-[11px]">{contact}</p>}
            </header>
          )}
          {normalizeSectionOrder(savedResume?.section_order).map((key) => (
            <Fragment key={key}>{sections[key]}</Fragment>
          ))}
        </article>
      </section>
    </div>
  );
}

function DocSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-5">
      <h3 className="mb-2 border-b border-foreground pb-1 text-[11px] font-bold uppercase tracking-[0.12em]">{title}</h3>
      {children}
    </section>
  );
}
