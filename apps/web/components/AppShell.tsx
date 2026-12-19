"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, ApiError, setCsrf, type Membership, type Session } from "@/lib/api";
import { SIM_BADGE } from "@/lib/schedule";

type Ctx = { session: Session; client: Membership; refresh: () => Promise<void> };
const SessionCtx = createContext<Ctx | null>(null);
export const useApp = () => {
  const c = useContext(SessionCtx);
  if (!c) throw new Error("useApp outside AppShell");
  return c;
};

export default function AppShell({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const s = await api<Session>("/auth/session");
      setCsrf(s.csrf_token);
      setSession(s);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) router.replace("/login");
      else setError("Cannot reach the API. Is the stack running?");
    }
  }, [router]);

  useEffect(() => { void refresh(); }, [refresh]);

  if (error) return <p className="p-8 text-red-700" role="alert">{error}</p>;
  if (!session) return <p className="p-8 text-stone-500">Loading…</p>;

  const client = session.memberships.find((m) => m.client_id === session.active_client_id) ?? session.memberships[0];
  if (!client) return <p className="p-8">Your account has no client memberships yet.</p>;

  async function selectClient(id: string) {
    const s = await api<Session>("/auth/select-client", { method: "POST", body: { client_id: id } });
    setSession(s);
    // Stay on settings, schedule and import pages (they remount per client, clearing their state);
    // a draft page belongs to one client, so it goes back to the list.
    if (!["/settings", "/schedule", "/imports"].some((p) => pathname.startsWith(p))) router.push("/drafts");
  }
  async function logout() {
    await api("/auth/logout", { method: "POST" });
    setCsrf(null);
    router.replace("/login");
  }

  return (
    <SessionCtx.Provider value={{ session, client, refresh }}>
      <header className="border-b border-stone-200 bg-white">
        <div className="mx-auto flex max-w-3xl flex-wrap items-center gap-3 px-4 py-3 text-sm">
          <span className="font-semibold">FlipOS Instagram</span>
          <span data-testid="mode-badge" className="rounded bg-amber-100 px-2 py-0.5 font-medium text-amber-900">
            Local-only mode · publishing disabled
          </span>
          {session.instagram_provider_mode === "simulated" && (
            <span data-testid="provider-badge" className="rounded bg-violet-100 px-2 py-0.5 font-medium text-violet-900">
              Simulated Instagram provider
            </span>
          )}
          <span data-testid="sim-badge" className="rounded bg-violet-50 px-2 py-0.5 font-medium text-violet-900">
            {SIM_BADGE}
          </span>
          <nav className="flex gap-3">
            <Link href="/drafts" className="underline-offset-2 hover:underline">Drafts</Link>
            <Link href="/schedule" data-testid="nav-schedule" className="underline-offset-2 hover:underline">Schedule</Link>
            <Link href="/imports" data-testid="nav-imports" className="underline-offset-2 hover:underline">Import month</Link>
            <Link href="/settings/instagram" data-testid="nav-instagram" className="underline-offset-2 hover:underline">Instagram</Link>
          </nav>
          <span className="ml-auto flex items-center gap-2">
            <label className="flex items-center gap-1">
              <span className="text-stone-500">Client</span>
              <select
                data-testid="client-select"
                className="rounded border border-stone-300 bg-white px-2 py-1"
                value={client.client_id}
                onChange={(e) => void selectClient(e.target.value)}
              >
                {session.memberships.map((m) => (
                  <option key={m.client_id} value={m.client_id}>{m.name}</option>
                ))}
              </select>
            </label>
            <span data-testid="whoami" className="text-stone-600">
              {session.user.display_name} · {client.role}
            </span>
            <button onClick={() => void logout()} className="rounded border border-stone-300 px-2 py-1 hover:bg-stone-100">
              Sign out
            </button>
          </span>
        </div>
      </header>
      <main className="mx-auto max-w-3xl px-4 py-6">
        <p className="mb-4 text-sm text-stone-600" data-testid="signed-in-client">
          Signed in to <strong>{client.name}</strong> ({client.timezone}
          {client.requires_approval ? ", approval required" : ""})
        </p>
        {children}
      </main>
    </SessionCtx.Provider>
  );
}
