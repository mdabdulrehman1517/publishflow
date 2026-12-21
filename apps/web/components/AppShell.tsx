"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { Alert, Icon, Logo, type IconName } from "@/components/ui";
import { api, ApiError, rememberReturnPath, SESSION_EXPIRED_EVENT, setCsrf, type Membership, type Session } from "@/lib/api";
import { modeBadge, setServerMode } from "@/lib/mode";

type Ctx = { session: Session; client: Membership; refresh: () => Promise<void> };
const SessionCtx = createContext<Ctx | null>(null);
export const useApp = () => {
  const c = useContext(SessionCtx);
  if (!c) throw new Error("useApp outside AppShell");
  return c;
};

const NAV: { href: string; label: string; title: string; icon: IconName; testId: string; also?: string }[] = [
  { href: "/dashboard", label: "Overview", title: "Overview", icon: "home", testId: "nav-dashboard" },
  { href: "/calendar", label: "Content Calendar", title: "Content calendar", icon: "calendar", testId: "nav-calendar" },
  { href: "/drafts", label: "Posts and Drafts", title: "Posts and drafts", icon: "posts", testId: "nav-drafts" },
  { href: "/schedule", label: "Schedule List", title: "Schedule list", icon: "clock", testId: "nav-schedule" },
  { href: "/imports", label: "Bulk Import", title: "Bulk import", icon: "upload", testId: "nav-imports" },
  { href: "/settings/instagram", label: "Connected Accounts", title: "Connected accounts", icon: "link", testId: "nav-instagram" },
  { href: "/settings/team", label: "Team", title: "Team and sign-in", icon: "users", testId: "nav-team" },
];

// Every page mounts its own shell. The last session is kept so moving between pages does not flash a
// loading screen; it is always re-read from the server on mount, and dropped on sign-out or a 401.
let lastSession: Session | null = null;

function Loading() {
  return (
    <div className="p-8 lg:pl-68" role="status" aria-label="Loading">
      <div className="skeleton h-8 w-56" /><div className="skeleton mt-6 h-40 w-full" /><div className="skeleton mt-4 h-64 w-full" />
    </div>
  );
}

export default function AppShell({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [session, setSessionState] = useState<Session | null>(() => lastSession);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [expired, setExpired] = useState(false);
  const [switching, setSwitching] = useState(false);

  const setSession = useCallback((s: Session | null) => {
    lastSession = s;
    setCsrf(s?.csrf_token ?? null);
    setSessionState(s);
  }, []);

  const toLogin = useCallback(() => {
    setSession(null);
    rememberReturnPath(window.location.pathname);
    router.replace("/login");
  }, [router, setSession]);

  const refresh = useCallback(async () => {
    try {
      setSession(await api<Session>("/auth/session"));
      setError(null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) toLogin();
      else setError("Cannot reach the API. Is the stack running?");
    }
  }, [setSession, toLogin]);

  useEffect(() => { void refresh(); }, [refresh]);

  // A 401 in the middle of work shows a banner instead of leaving the page: unsaved text stays readable.
  useEffect(() => {
    const on = () => setExpired(true);
    window.addEventListener(SESSION_EXPIRED_EVENT, on);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, on);
  }, []);

  if (error && !session) {
    return (
      <div className="mx-auto mt-24 max-w-md px-4">
        <Alert tone="error">{error}</Alert>
        <button className="btn mt-3" onClick={() => void refresh()}>Try again</button>
      </div>
    );
  }
  if (!session) return <Loading />;
  setServerMode(session);  // wording only; the pages below render after this

  const client = session.memberships.find((m) => m.client_id === session.active_client_id) ?? session.memberships[0];
  if (!client) return <p className="p-8">Your account has no client memberships yet.</p>;

  async function selectClient(id: string) {
    setSwitching(true);
    setNotice(null);
    try {
      setSession(await api<Session>("/auth/select-client", { method: "POST", body: { client_id: id } }));
      // These pages remount per client, clearing their state; a draft page belongs to one client, so it
      // goes back to the list.
      if (!["/dashboard", "/calendar", "/settings", "/schedule", "/imports"].some((p) => pathname.startsWith(p))) router.push("/drafts");
    } catch (e) {
      setNotice(e instanceof ApiError ? e.message : "Could not switch client. You are still in the previous one.");
    } finally {
      setSwitching(false);
    }
  }
  async function logout() {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 401)) {
        setNotice("Could not sign out. Check the connection and try again.");
        return;
      }
    }
    setSession(null);
    router.replace("/login");
  }

  const active = NAV.find((n) => pathname === n.href || pathname.startsWith(`${n.href}/`));
  const title = /^\/drafts\/./.test(pathname) ? "Post composer" : active?.title ?? "PublishFlow";

  return (
    <SessionCtx.Provider value={{ session, client, refresh }}>
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-lg focus:bg-white focus:p-2">Skip to content</a>
      <aside className="border-b border-zinc-200 bg-white lg:fixed lg:inset-y-0 lg:left-0 lg:z-20 lg:flex lg:w-60 lg:flex-col lg:border-r lg:border-b-0">
        <Link href="/dashboard" className="flex h-16 items-center gap-2.5 px-5">
          <Logo />
          <span className="text-base font-semibold tracking-tight">PublishFlow</span>
        </Link>
        <nav aria-label="Main" className="flex gap-1 overflow-x-auto px-3 pb-3 lg:flex-1 lg:flex-col lg:pt-2">
          {NAV.map((n) => {
            const on = n === active;
            return (
              <Link key={n.href} href={n.href} data-testid={n.testId} aria-current={on ? "page" : undefined}
                className={`flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium whitespace-nowrap transition-colors ${on ? "bg-brand-50 text-brand-700" : "text-zinc-600 hover:bg-zinc-100 hover:text-zinc-900"}`}>
                <Icon name={n.icon} className="h-[18px] w-[18px]" />{n.label}
              </Link>
            );
          })}
        </nav>
        <div className="mx-3 mb-3 hidden rounded-lg border border-zinc-200 bg-zinc-50 p-3 text-xs leading-5 text-zinc-600 lg:block">
          <p className="flex items-center gap-1.5 font-semibold text-zinc-800"><Icon name="shield" />{session.live_publishing_enabled ? "Publishing is on" : session.instagram_provider_mode === "simulated" ? "Practice mode" : "Publishing is off"}</p>
          {session.instagram_provider_mode === "simulated" && <p className="mt-1" data-testid="mode-badge">Local-only mode · publishing disabled</p>}
          <p data-testid="sim-badge">{modeBadge()}</p>
        </div>
      </aside>

      <div className="lg:pl-60">
        <header className="z-10 border-b border-zinc-200 bg-white lg:sticky lg:top-0">
          <div className="flex min-h-16 flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2 sm:px-6">
            <div className="min-w-0">
              <p className="text-base leading-6 font-semibold" data-testid="page-title">{title}</p>
              <p className="text-xs text-zinc-500" data-testid="signed-in-client">
                Signed in to <strong className="font-medium text-zinc-700">{client.name}</strong> ({client.timezone}
                {client.requires_approval ? ", approval required" : ""})
              </p>
            </div>
            <div className="ml-auto flex flex-wrap items-center gap-3 text-sm">
              <span data-testid={session.instagram_provider_mode === "simulated" ? "provider-badge" : "provider-off-badge"}
                className={`pill ${session.live_publishing_enabled ? "bg-teal-100 text-teal-900" : "bg-amber-100 text-amber-900"}`} title={modeBadge()}>
                <span className={`h-1.5 w-1.5 rounded-full ${session.live_publishing_enabled ? "bg-teal-500" : "bg-amber-500"}`} />
                {session.instagram_provider_mode === "simulated" ? "Simulated Instagram provider"
                  : session.instagram_provider_mode !== "live" ? "Instagram not set up" : session.live_publishing_enabled ? "Live on Instagram" : "Publishing off"}
              </span>
              <label>
                <span className="sr-only">Client</span>
                <select data-testid="client-select" className="input max-w-56 font-medium" value={client.client_id} disabled={switching}
                  onChange={(e) => void selectClient(e.target.value)}>
                  {session.memberships.map((m) => <option key={m.client_id} value={m.client_id}>{m.name}</option>)}
                </select>
              </label>
              <span className="hidden items-center gap-2 border-l border-zinc-200 pl-3 sm:flex">
                <span aria-hidden="true" className="flex h-8 w-8 items-center justify-center rounded-full bg-brand-100 text-xs font-semibold text-brand-800">
                  {session.user.display_name.split(/\s+/).slice(0, 2).map((w) => w[0]).join("").toUpperCase()}
                </span>
                <span data-testid="whoami" className="text-xs leading-4 text-zinc-600">
                  <span className="block max-w-40 truncate font-medium text-zinc-900">{session.user.display_name}</span>
                  <span className="capitalize">{client.role}</span>
                </span>
              </span>
              <button onClick={() => void logout()} className="btn"><Icon name="signout" />Sign out</button>
            </div>
          </div>
        </header>
        <main id="main" className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
          {expired && (
            <Alert tone="warn" className="mb-4">
              Your session has ended. Copy any unsaved text, then{" "}
              <button className="font-semibold underline" onClick={toLogin}>sign in again</button>.
            </Alert>
          )}
          {notice && <Alert tone="error" className="mb-4">{notice}</Alert>}
          {children}
        </main>
      </div>
    </SessionCtx.Provider>
  );
}
