import { zodResolver } from "@hookform/resolvers/zod";
import { arrayMove } from "@dnd-kit/sortable";
import { ArrowLeft } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import { FormProvider, useForm, useWatch } from "react-hook-form";
import { Link, useParams } from "react-router-dom";
import { useReactToPrint } from "react-to-print";

import type { Resume } from "@/api/generated/model";
import {
  getGetResumeQueryKey,
  getListResumesQueryKey,
  useGetResume,
} from "@/api/generated/resumes/resumes";
import { MAIN_CONTENT_ID } from "@/components/layout/SkipLink";
import { SortableList } from "@/components/ui/SortableList";
import { Spinner } from "@/components/ui/Spinner";
import { downloadBlob, safeFileName } from "@/lib/download";
import { ResumeDocument } from "@/features/templates/ResumeDocument";
import type { SectionKey } from "@/features/templates/sections";
import { getTemplate } from "@/features/templates/templates";

import { docxFontName, resumeToDocxBlob } from "./exportDocx";
import type { ExportFormat } from "./exportFormats";
import { resumeToText } from "./exportText";

import { EditorSessionProvider, type EditorSession } from "./EditorSession";
import { SaveErrorNotice } from "./components/SaveIndicator";
import { EditorTopBar } from "./EditorTopBar";
import { CollapsibleSection } from "./components/CollapsibleSection";
import { editorSchema, toFormValues, type EditorValues } from "./editorSchema";
import { EducationSection } from "./sections/EducationSection";
import { PersonalInfoSection } from "./sections/PersonalInfoSection";
import { ProjectsSection } from "./sections/ProjectsSection";
import { SkillsSection } from "./sections/SkillsSection";
import { SummarySection } from "./sections/SummarySection";
import { ExperienceSection } from "./sections/ExperienceSection";
import { useAutosave } from "./useAutosave";

/** The reorderable content-section panels (Personal info is pinned, not in here). */
const SECTION_PANELS: Record<
  SectionKey,
  { title: string; description?: string; defaultOpen?: boolean; node: ReactNode }
> = {
  summary: { title: "Summary", description: "A short professional overview", node: <SummarySection /> },
  experience: { title: "Work experience", description: "Your roles, dates, and achievements", node: <ExperienceSection /> },
  education: { title: "Education", description: "Schools, degrees, and dates", node: <EducationSection /> },
  skills: { title: "Skills", description: "Tools and strengths, grouped by category", node: <SkillsSection /> },
  projects: { title: "Projects", description: "Side projects and other work worth showing", defaultOpen: false, node: <ProjectsSection /> },
};

export function EditorPage() {
  const { id } = useParams();
  const { data: resume, isLoading, isError } = useGetResume(id!);
  // Bumped after a restore to remount the form with the restored values.
  const [revision, setRevision] = useState(0);
  const remount = useCallback(() => setRevision((r) => r + 1), []);

  if (isLoading) {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-background">
        <Spinner className="h-6 w-6 text-muted-foreground" />
      </div>
    );
  }

  if (isError || !resume) {
    return (
      <main
        id={MAIN_CONTENT_ID}
        tabIndex={-1}
        className="flex min-h-dvh flex-col items-center justify-center gap-3 bg-background px-6 text-center focus:outline-none"
      >
        <h1 className="font-display text-2xl font-semibold text-foreground">Resume not found</h1>
        <p className="text-muted-foreground">It may have been deleted, or it isn’t yours.</p>
        <Link
          to="/dashboard"
          className="inline-flex items-center gap-1.5 rounded-sm text-sm font-semibold text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden /> Back to dashboard
        </Link>
      </main>
    );
  }

  // Key by id so navigating editor→editor (e.g. opening a freshly saved tailored copy)
  // remounts the form with the new resume's values rather than keeping the old ones;
  // the revision does the same after a restore.
  return (
    <EditorForm
      key={`${resume.id}:${revision}`}
      resume={resume}
      onRemount={remount}
    />
  );
}

function EditorForm({ resume, onRemount }: { resume: Resume; onRemount: () => void }) {
  const methods = useForm<EditorValues>({
    resolver: zodResolver(editorSchema),
    defaultValues: toFormValues(resume),
    mode: "onChange",
  });
  const { status, errorDetail, flush, abandonPending } = useAutosave(resume.id, methods);
  const queryClient = useQueryClient();
  const session = useMemo<EditorSession>(
    () => ({
      resumeId: resume.id,
      flush,
      onRestored: (restored) => {
        queryClient.setQueryData(getGetResumeQueryKey(resume.id), restored);
        void queryClient.invalidateQueries({ queryKey: getListResumesQueryKey() });
        abandonPending(); // the form is about to be replaced; don't write it back
        onRemount();
      },
    }),
    [resume.id, flush, abandonPending, queryClient, onRemount],
  );
  const content = useWatch({ control: methods.control, name: "content" });
  const template = useWatch({ control: methods.control, name: "template" });
  const documentFont = useWatch({ control: methods.control, name: "documentFont" });
  const sectionOrder = useWatch({ control: methods.control, name: "sectionOrder" });
  const title = useWatch({ control: methods.control, name: "title" });

  const printRef = useRef<HTMLDivElement>(null);
  const handleExport = useReactToPrint({
    contentRef: printRef,
    documentTitle: safeFileName(title),
    pageStyle: "@page { size: letter; margin: 0.5in; }",
  });

  const exportAs = (format: ExportFormat) => {
    const base = safeFileName(title);
    if (format === "pdf") {
      handleExport();
    } else if (format === "txt") {
      const blob = new Blob([resumeToText(content, sectionOrder)], { type: "text/plain;charset=utf-8" });
      downloadBlob(`${base}.txt`, blob);
    } else {
      // .docx: apply the chosen document font, else the template's default face.
      const font = docxFontName(documentFont) ?? (getTemplate(template).font === "sans" ? "Arial" : "Georgia");
      void resumeToDocxBlob(content, { sectionOrder, font }).then((blob) =>
        downloadBlob(`${base}.docx`, blob),
      );
    }
  };

  return (
    <EditorSessionProvider value={session}>
      <FormProvider {...methods}>
        <div className="flex h-dvh flex-col bg-background">
          <EditorTopBar status={status} errorDetail={errorDetail} onExport={exportAs} />
          <SaveErrorNotice status={status} detail={errorDetail} />
          <main
            id={MAIN_CONTENT_ID}
            tabIndex={-1}
            className="grid min-h-0 flex-1 grid-cols-1 focus:outline-none lg:grid-cols-2"
          >
            {/* The visible title is the editable input in the top bar; this names the page. */}
            <h1 className="sr-only">Edit resume: {title || "Untitled resume"}</h1>
            {/* Form */}
            <div className="min-h-0 space-y-3 overflow-y-auto border-border p-5 lg:border-r">
              <CollapsibleSection title="Personal info" description="Name, title, and contact details">
                <PersonalInfoSection />
              </CollapsibleSection>
              {/* Reorderable content sections: drag to change their order in the document. */}
              <SortableList
                items={sectionOrder}
                getId={(key) => key}
                itemLabel={(key) => SECTION_PANELS[key as SectionKey].title}
                onReorder={(from, to) =>
                  methods.setValue("sectionOrder", arrayMove(sectionOrder, from, to), { shouldDirty: true })
                }
              >
                {(key, handle) => {
                  const panel = SECTION_PANELS[key as SectionKey];
                  return (
                    <CollapsibleSection
                      title={panel.title}
                      description={panel.description}
                      defaultOpen={panel.defaultOpen}
                      handle={handle}
                    >
                      {panel.node}
                    </CollapsibleSection>
                  );
                }}
              </SortableList>
            </div>

            {/* Live preview. Its headings are the resume's own (name, sections). */}
            <section aria-label="Resume preview" className="min-h-0 overflow-y-auto bg-surface-variant p-6">
              <div className="mx-auto max-w-[816px] shadow-medium">
                <div ref={printRef}>
                  <ResumeDocument
                    content={content}
                    template={template}
                    documentFont={documentFont}
                    sectionOrder={sectionOrder}
                  />
                </div>
              </div>
            </section>
          </main>
        </div>
      </FormProvider>
    </EditorSessionProvider>
  );
}
