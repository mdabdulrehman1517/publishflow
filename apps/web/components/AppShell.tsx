"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import ThemeMenu from "@/components/ThemeMenu";
import { Alert, AlertAction, ClientMark, EmptyState, Icon, IconButton, Logo, PersonMark } from "@/components/ui";
import { api, ApiError, rememberReturnPath, SESSION_EXPIRED_EVENT, setCsrf, type Membership, type Session } from "@/lib/api";
import { modeBadge, setServerMode } from "@/lib/mode";
import { activeNav, keepsPageOnClientChange, NAV, pageTitle, type NavItem } from "@/lib/nav";
import { usePrefs } from "@/lib/usePrefs";
import { useMedia } from "@/lib/useUi";

type Ctx = { session: Session; client: Membership; refresh: () => Promise<void> };
const SessionCtx = createContext<Ctx | null>(null);
export const useApp = () => {
  const c = useContext(SessionCtx);
  if (!c) throw new Error("useApp outside AppShell");
  return c;
};

// Every page mounts its own shell. The last session is kept so moving between pages does not flash a
// loading screen; it is always re-read from the server on mount, and dropped on sign-out or a 401.
let lastSession: Session | null = null;

const FRAME = "min-h-dvh lg:pt-2 lg:pr-2 lg:pl-62 rail:pl-16";
const SHEET = "min-h-dvh bg-surface lg:min-h-[calc(100dvh-0.5rem)] lg:rounded-t-2xl lg:border lg:border-b-0 lg:border-line";

function Loading() {
  return (
    <div className={FRAME} role="status" aria-label="Loading">
      <div className={SHEET}>
        <div className="h-14 border-b border-line" />
        <div className="space-y-5 p-4 sm:p-7"><div className="skeleton h-8 w-56" /><div className="skeleton h-56" /><div className="skeleton h-40" /></div>
      </div>
    </div>
  );
}

function ClientSwitcher({ session, client, switching, onSelect }: {
  session: Session; client: Membership; switching: boolean; onSelect: (id: string) => void;
}) {
  return (
    // The real control is a native select laid over the tile: type-ahead, screen readers and phone pickers all work.
    <div className="relative flex items-center gap-2.5 rounded-xl border border-line bg-surface p-2 shadow-low transition-colors duration-150 has-[select:not(:disabled):hover]:border-line-strong has-[select:focus-visible]:outline-2 has-[select:focus-visible]:outline-offset-2 has-[select:focus-visible]:outline-focus rail:justify-center rail:border-transparent rail:bg-transparent rail:p-0 rail:shadow-none">
      <ClientMark id={client.client_id} name={client.name} className="size-8 rounded-[9px] text-xs rail:size-9" />
      <span className="min-w-0 flex-1 rail:hidden">
        <span className="block truncate leading-5 font-[650]">{client.name}</span>
        <span className="block truncate text-xs leading-4 text-subtle first-letter:capitalize">{client.role}{client.requires_approval ? " · approval required" : ""}</span>
      </span>
      {session.memberships.length > 1 && <Icon name="down" className={`mr-1 size-4 text-subtle rail:hidden ${switching ? "animate-shimmer" : ""}`} />}
      <select data-testid="client-select" aria-label="Client" title={`Client: ${client.name}`} value={client.client_id} disabled={switching}
        onChange={(e) => onSelect(e.target.value)} className="absolute inset-0 size-full text-ink opacity-0 [&>option]:bg-raised">
        {session.memberships.map((m) => <option key={m.client_id} value={m.client_id}>{m.name}</option>)}
      </select>
    </div>
  );
}

const RAIL_TIP = "tip rail-only top-1/2 left-full ml-2 -translate-y-1/2";

function Sidebar({ session, client, active, switching, onSelect, onSignOut, close }: {
  session: Session; client: Membership; active?: NavItem; switching: boolean; onSelect: (id: string) => void; onSignOut: () => void;
  /** Present in the small-screen drawer only. */
  close?: () => void;
}) {
  const { nav, setNav } = usePrefs();
  const simulated = session.instagram_provider_mode === "simulated";
  const mode = session.live_publishing_enabled ? "Publishing is on" : simulated ? "Practice mode" : "Publishing is off";
  return (
    <div className="flex h-full flex-col gap-3 overflow-y-auto px-3 pt-3.5 pb-3 rail:overflow-visible rail:px-2.5">
      <div className="flex items-center gap-2 rail:flex-col rail:gap-3">
        <Link href="/dashboard" onClick={close} aria-label="PublishFlow overview" className="flex min-w-0 flex-1 items-center gap-2.5 rounded-lg p-1">
          <Logo className="size-7" /><span className="text-base font-bold tracking-[-0.01em] rail:hidden">PublishFlow</span>
        </Link>
        {close ? <IconButton icon="close" label="Close navigation" tip={null} className="btn-ghost" onClick={close} />
          : <IconButton icon="sidebar" label={nav === "rail" ? "Expand sidebar" : "Collapse sidebar"} aria-expanded={nav !== "rail"} tip="right" data-testid="nav-toggle"
              className="btn-ghost btn-sm" iconClass="size-[18px]" onClick={() => setNav(nav === "rail" ? "full" : "rail")} />}
      </div>
      <ClientSwitcher session={session} client={client} switching={switching} onSelect={onSelect} />
      <nav aria-label="Main" className="flex-1">
        {NAV.map((g) => (
          <div key={g.group ?? "top"} role={g.group ? "group" : undefined} aria-label={g.group ?? undefined}
            className={g.group ? "mt-4 rail:mt-2 rail:border-t rail:border-line rail:pt-2" : ""}>
            {g.group && <p aria-hidden="true" className="px-2.5 pb-1 text-xs font-semibold text-subtle rail:hidden">{g.group}</p>}
            <ul className="space-y-0.5">
              {g.items.map((n) => {
                const on = n === active;
                return (
                  <li key={n.href}>
                    <Link href={n.href} data-testid={n.testId} aria-current={on ? "page" : undefined} onClick={close}
                      className={`relative flex min-h-9 items-center gap-2.5 rounded-[10px] px-2.5 font-semibold transition-colors duration-150 rail:justify-center rail:px-0 pointer-coarse:min-h-11 ${on ? "bg-raised text-ink shadow-low ring-1 ring-line" : "text-muted hover:bg-[color-mix(in_srgb,var(--color-ink)_6%,transparent)] hover:text-ink"}`}>
                      <Icon name={n.icon} className={`size-[18px] ${on ? "text-brand-ink" : ""}`} />
                      <span className="rail:sr-only">{n.label}</span>
                      <span aria-hidden="true" className={RAIL_TIP}>{n.label}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </nav>
      <div className="relative flex items-start gap-2.5 px-2.5 text-xs leading-4 rail:justify-center rail:px-0">
        <Icon name="shield" className={`size-[18px] ${session.live_publishing_enabled ? "text-ok-ink" : "text-warn-ink"}`} />
        <div className="rail:sr-only">
          <p className="font-bold">{mode}</p>
          <p className="mt-0.5 text-muted" data-testid={simulated ? "mode-badge" : undefined}><span data-testid="sim-badge">{modeBadge()}</span></p>
        </div>
        <span aria-hidden="true" className={RAIL_TIP}>{mode}</span>
      </div>
      <div className="flex items-center gap-2.5 border-t border-line pt-3 pl-1 rail:flex-col rail:pl-0">
        <PersonMark name={session.user.display_name} />
        <span data-testid="whoami" className="min-w-0 flex-1 rail:sr-only">
          <span className="block truncate text-[13px] leading-[18px] font-semibold" title={session.user.display_name}>{session.user.display_name}</span>
          <span className="block truncate text-xs leading-4 text-subtle" title={session.user.email}>{session.user.email}</span>
        </span>
        <button type="button" onClick={onSignOut} className="btn btn-ghost btn-sm btn-icon relative">
          <Icon name="signout" className="size-[18px]" /><span className="sr-only">Sign out</span>
          <span aria-hidden="true" data-tip="Sign out" className="tip right-0 bottom-full mb-1.5 before:content-[attr(data-tip)] rail:top-1/2 rail:right-auto rail:bottom-auto rail:left-full rail:mb-0 rail:ml-2 rail:-translate-y-1/2" />
        </button>
      </div>
    </div>
  );
}

function ModeChip({ session }: { session: Session }) {
  const simulated = session.instagram_provider_mode === "simulated";
  const live = session.live_publishing_enabled;
  const text = simulated ? "Simulated" : session.instagram_provider_mode !== "live" ? "Instagram not set up" : live ? "Live on Instagram" : "Publishing off";
  return (
    <span data-testid={simulated ? "provider-badge" : "provider-off-badge"} title={modeBadge()} className={`pill ${live ? "bg-ok-soft text-ok-ink" : "bg-warn-soft text-warn-ink"}`}>
      <span aria-hidden="true" className={`size-1.5 rounded-full ${live ? "bg-ok-dot" : "bg-warn-dot"}`} />{text}
    </span>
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
  const [drawer, setDrawer] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const wide = useMedia("(min-width: 64rem)");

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
      else setError("PublishFlow cannot reach its server right now. Nothing you saved is lost. Check your connection and try again.");
    }
  }, [setSession, toLogin]);

  useEffect(() => { void refresh(); }, [refresh]);

  // A 401 in the middle of work shows a banner instead of leaving the page: unsaved text stays readable.
  useEffect(() => {
    const on = () => setExpired(true);
    window.addEventListener(SESSION_EXPIRED_EVENT, on);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, on);
  }, []);

  useEffect(() => { if (drawer) dialog.current?.showModal(); }, [drawer]);

  const title = pageTitle(pathname);
  useEffect(() => { document.title = `${title} · PublishFlow`; }, [title]);

  if (error && !session) {
    return (
      <main className="flex min-h-dvh items-center justify-center p-4">
        <div className="panel w-full max-w-md" role="alert">
          <EmptyState icon="alert" title="Cannot connect" action={<button className="btn btn-primary" onClick={() => void refresh()}>Try again</button>}>{error}</EmptyState>
        </div>
      </main>
    );
  }
  if (!session) return <Loading />;
  setServerMode(session);  // wording only; the pages below render after this

  const client = session.memberships.find((m) => m.client_id === session.active_client_id) ?? session.memberships[0];

  async function selectClient(id: string) {
    setSwitching(true);
    setNotice(null);
    try {
      setSession(await api<Session>("/auth/select-client", { method: "POST", body: { client_id: id } }));
      // Most pages remount per client, clearing their state; a draft page belongs to one client, so it
      // goes back to the list.
      if (!keepsPageOnClientChange(pathname)) router.push("/drafts");
    } catch (e) {
      setNotice(e instanceof ApiError ? e.message : "Could not switch client. You are still in the previous one.");
    } finally {
      setSwitching(false);
      dialog.current?.close();
    }
  }
  async function logout() {
    try {
      await api("/auth/logout", { method: "POST" });
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 401)) {
        dialog.current?.close();
        setNotice("Could not sign out. Check the connection and try again.");
        return;
      }
    }
    setSession(null);
    router.replace("/login");
  }

  if (!client) {
    return (
      <main className="flex min-h-dvh items-center justify-center p-4">
        <div className="panel w-full max-w-md">
          <EmptyState icon="users" title="No clients yet" action={<button className="btn" onClick={() => void logout()}>Sign out</button>}>
            Your account has no client memberships yet. Ask an administrator to add you to a client.
          </EmptyState>
        </div>
      </main>
    );
  }

  const composing = pathname.startsWith("/drafts/");
  const canCreate = client.role === "editor" || client.role === "admin";
  const side = { session, client, active: activeNav(pathname), switching, onSelect: (id: string) => void selectClient(id), onSignOut: () => void logout() };

  return (
    <SessionCtx.Provider value={{ session, client, refresh }}>
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50 focus:rounded-lg focus:bg-raised focus:px-3 focus:py-2 focus:font-semibold focus:shadow-pop">Skip to content</a>
      {/* One sidebar at a time: a second, hidden copy would only confuse assistive technology. */}
      {wide && <aside aria-label="Workspace" className="fixed inset-y-0 left-0 z-30 w-62 rail:w-16"><Sidebar {...side} /></aside>}
      {drawer && !wide && (
        <dialog ref={dialog} className="nav" aria-label="Navigation" data-testid="nav-drawer" onClose={() => setDrawer(false)}
          onClick={(e) => { if (e.target === dialog.current) dialog.current?.close(); }}>
          <Sidebar {...side} close={() => dialog.current?.close()} />
        </dialog>
      )}

      <div className={FRAME}>
        <div className={SHEET}>
          <header className="sticky top-0 z-20 flex h-14 items-center gap-1.5 border-b border-line bg-surface px-2 sm:gap-3 sm:px-7 lg:rounded-t-2xl">
            <IconButton icon="menu" label="Open navigation" tip={null} className="btn-ghost lg:hidden" iconClass="size-5" data-testid="open-nav" onClick={() => setDrawer(true)} />
            <div className="flex min-w-0 flex-1 flex-col-reverse sm:flex-row sm:items-center sm:gap-2">
              <p className="truncate text-xs leading-4 text-muted sm:max-w-64 sm:flex-none sm:text-sm sm:leading-5" data-testid="signed-in-client"><span className="sr-only">Client: </span>{client.name}</p>
              <span aria-hidden="true" className="hidden text-line-strong sm:inline">/</span>
              <p className="truncate text-[15px] leading-5 font-[650]" data-testid="page-title">{title}</p>
            </div>
            <ModeChip session={session} />
            <ThemeMenu />
            <button type="button" onClick={() => void logout()} className="btn btn-icon btn-ghost lg:hidden"><Icon name="signout" className="size-[18px]" /><span className="sr-only">Sign out</span></button>
            {canCreate && !composing && (
              <Link href="/drafts?compose=1" className="btn btn-primary max-sm:w-9 max-sm:px-0 pointer-coarse:max-sm:w-11"
                onClick={() => { if (pathname === "/drafts") document.getElementById("caption")?.focus(); }}>
                <Icon name="plus" /><span className="max-sm:sr-only">Create post</span>
              </Link>
            )}
          </header>
          <main id="main" tabIndex={-1} className="outline-none">
            {(expired || notice) && (
              <div className="space-y-2 px-4 pt-4 sm:px-7">
                {expired && <Alert tone="warn">Your session has ended. Copy any unsaved text, then <AlertAction onClick={toLogin}>sign in again</AlertAction>.</Alert>}
                {notice && <Alert tone="error">{notice}</Alert>}
              </div>
            )}
            {children}
          </main>
        </div>
      </div>
    </SessionCtx.Provider>
  );
}
