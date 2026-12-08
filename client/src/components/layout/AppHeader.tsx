import { LogOut, Moon, Sun, UserRound } from "lucide-react";
import { useState } from "react";
import { Link, NavLink } from "react-router-dom";

import { Brand } from "@/components/layout/Brand";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/DropdownMenu";
import { AXIOS_INSTANCE } from "@/api/axios";
import { UsagePill } from "@/components/ui/UsagePill";
import { useSignOut } from "@/features/auth/useSignOut";
import { EndDemoDialog } from "@/features/demo/EndDemoDialog";
import { initials } from "@/lib/format";
import { cn } from "@/lib/utils";
import { useAuthStore } from "@/stores/auth";
import { useThemeStore } from "@/stores/theme";

const NAV = [
  { to: "/dashboard", label: "Resumes" },
  { to: "/bank", label: "Experience bank" },
];

export function AppHeader() {
  const user = useAuthStore((s) => s.user);
  const theme = useThemeStore((s) => s.theme);
  const toggleTheme = useThemeStore((s) => s.toggle);
  const signOut = useSignOut();
  // A demo guest has no account page, no usage readout, and its email is synthetic.
  const isGuest = user?.is_guest === true;
  const [endDemoOpen, setEndDemoOpen] = useState(false);

  // Clear the refresh cookie server-side, then go home and clear the in-memory session.
  const handleLogout = async () => {
    try {
      await AXIOS_INSTANCE.post("/api/auth/logout");
    } finally {
      signOut();
    }
  };

  return (
    <header className="sticky top-0 z-header border-b border-border bg-background/90 backdrop-blur">
      <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-6">
        <div className="flex items-center">
          <Link
            to="/dashboard"
            className="rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          >
            <Brand />
          </Link>
          <nav aria-label="Main" className="ml-7 flex h-16 gap-1">
            {NAV.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) =>
                  cn(
                    "relative flex items-center px-2.5 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
                    // The active page gets a 2px accent rule along the header's bottom edge.
                    isActive
                      ? "text-foreground after:absolute after:inset-x-0 after:bottom-0 after:h-0.5 after:bg-accent"
                      : "text-muted-foreground hover:text-foreground",
                  )
                }
              >
                {item.label}
              </NavLink>
            ))}
          </nav>
        </div>

        <div className="flex items-center gap-4">
          {user?.ai_usage && !isGuest && (
            <UsagePill used={user.ai_usage.calls_today} limit={user.ai_usage.daily_limit} />
          )}
          <button
            type="button"
            onClick={toggleTheme}
            aria-label={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
            className="flex h-9 w-9 items-center justify-center rounded-full border border-border bg-surface text-foreground hover:bg-surface-variant focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          >
            {theme === "dark" ? <Sun className="h-4 w-4" aria-hidden /> : <Moon className="h-4 w-4" aria-hidden />}
          </button>
          <DropdownMenu>
            <DropdownMenuTrigger
              className="flex h-9 w-9 items-center justify-center rounded-full border border-border bg-surface text-xs font-semibold text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
            >
              {/* The initials are decorative; the button is named by the hidden text. (An
                  aria-label that leaves out the visible initials fails WCAG 2.5.3.) */}
              <span aria-hidden>{initials(user?.name ?? "")}</span>
              <span className="sr-only">Account menu</span>
            </DropdownMenuTrigger>
            <DropdownMenuContent>
              <div className="px-2.5 py-1.5 text-xs text-muted-foreground">{isGuest ? "Demo guest" : user?.email}</div>
              <DropdownMenuSeparator />
              {isGuest ? (
                <DropdownMenuItem onSelect={() => setEndDemoOpen(true)}>
                  <LogOut className="h-4 w-4" aria-hidden />
                  Sign out and end demo
                </DropdownMenuItem>
              ) : (
                <>
                  <DropdownMenuItem asChild>
                    <Link to="/account">
                      <UserRound className="h-4 w-4" aria-hidden />
                      Account
                    </Link>
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => void handleLogout()}>
                    <LogOut className="h-4 w-4" aria-hidden />
                    Sign out
                  </DropdownMenuItem>
                </>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
          {isGuest && <EndDemoDialog open={endDemoOpen} onOpenChange={setEndDemoOpen} />}
        </div>
      </div>
    </header>
  );
}
