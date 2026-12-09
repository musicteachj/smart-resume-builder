import { lazy, Suspense, useEffect } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";

import { AuthedLayout } from "@/components/layout/AuthedLayout";
import { SkipLink } from "@/components/layout/SkipLink";
import { PageErrorBoundary } from "@/components/PageErrorBoundary";
import { bootstrapAuth } from "@/features/auth/bootstrap";
import { AccountsOnlyRoute, LoadingSplash, ProtectedRoute, PublicOnlyRoute } from "@/routes/guards";

// Each page is its own chunk, so visitors only download the page they open (the
// editor, with drag-and-drop, templates, and print, is by far the largest).
const LandingPage = lazy(() =>
  import("@/features/marketing/LandingPage").then((m) => ({ default: m.LandingPage })),
);
const LoginPage = lazy(() => import("@/features/auth/LoginPage").then((m) => ({ default: m.LoginPage })));
const RegisterPage = lazy(() =>
  import("@/features/auth/RegisterPage").then((m) => ({ default: m.RegisterPage })),
);
const ForgotPasswordPage = lazy(() =>
  import("@/features/auth/ForgotPasswordPage").then((m) => ({ default: m.ForgotPasswordPage })),
);
const ResetPasswordPage = lazy(() =>
  import("@/features/auth/ResetPasswordPage").then((m) => ({ default: m.ResetPasswordPage })),
);
const AccountPage = lazy(() =>
  import("@/features/account/AccountPage").then((m) => ({ default: m.AccountPage })),
);
const PrivacyPage = lazy(() => import("@/features/legal/PrivacyPage").then((m) => ({ default: m.PrivacyPage })));
const TermsPage = lazy(() => import("@/features/legal/TermsPage").then((m) => ({ default: m.TermsPage })));
const DashboardPage = lazy(() =>
  import("@/features/dashboard/DashboardPage").then((m) => ({ default: m.DashboardPage })),
);
const BankPage = lazy(() => import("@/features/bank/BankPage").then((m) => ({ default: m.BankPage })));
const EditorPage = lazy(() => import("@/features/editor/EditorPage").then((m) => ({ default: m.EditorPage })));
const TailorPage = lazy(() => import("@/features/tailor/TailorPage").then((m) => ({ default: m.TailorPage })));

function App() {
  const { pathname } = useLocation();
  // Restore the session (silent refresh via the httpOnly cookie) once on load.
  useEffect(() => {
    void bootstrapAuth();
  }, []);

  return (
    <>
      {/* First tab stop on every page; each page's <main> carries the target id. */}
      <SkipLink />
      {/* Last-resort boundary: resets on navigation, so other pages still work. */}
      <PageErrorBoundary resetKey={pathname}>
        <Suspense fallback={<LoadingSplash />}>
          <Routes>
            <Route path="/" element={<LandingPage />} />
            {/* Public for everyone, signed in or not. */}
            <Route path="/privacy" element={<PrivacyPage />} />
            <Route path="/terms" element={<TermsPage />} />

            {/* Account pages: in demo mode they don't exist, so they redirect home. */}
            <Route element={<AccountsOnlyRoute />}>
              <Route path="/reset-password" element={<ResetPasswordPage />} />
              <Route element={<PublicOnlyRoute />}>
                <Route path="/login" element={<LoginPage />} />
                <Route path="/register" element={<RegisterPage />} />
                <Route path="/forgot-password" element={<ForgotPasswordPage />} />
              </Route>
            </Route>

            <Route element={<ProtectedRoute />}>
              <Route element={<AuthedLayout />}>
                <Route path="/dashboard" element={<DashboardPage />} />
                <Route path="/bank" element={<BankPage />} />
                <Route element={<AccountsOnlyRoute />}>
                  <Route path="/account" element={<AccountPage />} />
                </Route>
              </Route>
              {/* Editor and tailoring are full-screen with their own top bars (no app header). */}
              <Route path="/resumes/:id" element={<EditorPage />} />
              <Route path="/resumes/:id/tailor" element={<TailorPage />} />
            </Route>

            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </Suspense>
      </PageErrorBoundary>
    </>
  );
}

export default App;
