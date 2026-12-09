import { FooterLinks } from "@/components/layout/FooterLinks";

/** The public split footer (copyright left, legal links right) on the landing, auth, and legal pages. */
export function SiteFooter() {
  return (
    <footer className="mx-auto flex w-full max-w-6xl items-center justify-between border-t border-border px-6 py-5 text-sm text-muted-foreground">
      <span>© 2026 ResumeIQ</span>
      <FooterLinks />
    </footer>
  );
}
