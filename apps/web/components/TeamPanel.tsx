"use client";

import { useCallback, useEffect, useState } from "react";
import { useApp } from "@/components/AppShell";
import FacebookButton from "@/components/FacebookButton";
import { Alert, Icon } from "@/components/ui";
import { api, errorText, type Session } from "@/lib/api";
import { facebookMessage, goToFacebook } from "@/lib/signin";

type Member = { id: string; user_id: string; email: string; display_name: string; role: string };
type Invite = { id: string; email: string; role: string; expires_at: string; url: string | null };

const ROLES = [
  { value: "viewer", label: "Viewer", can: "can look at posts and the calendar" },
  { value: "editor", label: "Editor", can: "can create, edit and schedule posts" },
  { value: "approver", label: "Approver", can: "can approve posts" },
  { value: "admin", label: "Admin", can: "can do everything, including Instagram and the team" },
];

export default function TeamPanel() {
  const { session, client, refresh } = useApp();
  const admin = client.role === "admin";
  const base = `/clients/${client.client_id}`;
  const [members, setMembers] = useState<Member[] | null>(null);
  const [invites, setInvites] = useState<Invite[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("editor");
  const [link, setLink] = useState<{ email: string; url: string } | null>(null);
  const [copied, setCopied] = useState(false);

  const load = useCallback(async () => {
    if (!admin) return;
    const [m, i] = await Promise.all([api<Member[]>(`${base}/memberships`), api<Invite[]>(`${base}/invites`)]);
    setMembers(m);
    setInvites(i);
  }, [admin, base]);

  useEffect(() => {
    const { search } = window.location;
    setError(facebookMessage(search));
    if (new URLSearchParams(search).get("facebook") === "linked") setOk("Facebook is linked. You can sign in with it from now on.");
    if (search) window.history.replaceState(null, "", window.location.pathname);
    load().catch((e) => setError(errorText(e, "Could not load the team.")));
  }, [load]);

  /** Run one change, then show the server's current list. ``done`` is what to say afterwards. */
  async function run(key: string, change: () => Promise<string | null>) {
    setBusy(key);
    setError(null);
    setOk(null);
    try {
      setOk(await change());
      setConfirming(null);
      await load();
    } catch (e) {
      setError(errorText(e, "Could not reach PublishFlow. Nothing was changed."));
    } finally {
      setBusy(null);
    }
  }

  const invite = (e: React.FormEvent) => {
    e.preventDefault();
    void run("invite", async () => {
      const made = await api<Invite>(`${base}/invites`, { method: "POST", body: { email, role } });
      setLink({ email: made.email, url: made.url! });
      setCopied(false);
      setEmail("");
      return null;
    });
  };

  const { facebook_available: available, facebook_linked: linked, facebook_only: only } = session;

  return (
    <div className="space-y-6">
      {error && <Alert tone="error">{error}</Alert>}
      {ok && <Alert tone="ok">{ok}</Alert>}

      <section className="card p-5" aria-labelledby="your-sign-in">
        <h2 id="your-sign-in" className="text-base font-semibold">Your sign-in</h2>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-4">
          <p className="max-w-xl text-sm text-zinc-600" data-testid="facebook-state">
            {linked ? <>Facebook is linked to <strong className="font-medium text-zinc-900">{session.user.email}</strong>. {only ? "It is how you sign in to PublishFlow." : "Your password keeps working as a backup."}</>
              : available ? "Link your Facebook account to sign in with one click. Your password keeps working as a backup."
              : "Sign-in with Facebook becomes available here once the Meta app is set up on this server."}
          </p>
          {linked && !only && (
            <button className="btn" disabled={busy !== null} onClick={() => void run("unlink", async () => {
              await api<Session>("/auth/facebook/unlink", { method: "POST" });
              await refresh();
              return "Facebook is no longer linked. Sign in with your password.";
            })}>Unlink Facebook</button>
          )}
          {!linked && available && (
            <div className="w-full max-w-56"><FacebookButton busy={busy === "link"} disabled={busy !== null}
              onClick={() => void run("link", async () => { await goToFacebook("/auth/facebook/link"); return null; })}>Link Facebook</FacebookButton></div>
          )}
        </div>
      </section>

      {!admin && <p className="text-sm text-zinc-600">Only admins can see and change who is on the team.</p>}

      {admin && (
        <section className="card" aria-labelledby="members">
          <div className="border-b border-zinc-200 p-5">
            <h2 id="members" className="text-base font-semibold">People in {client.name}</h2>
          </div>
          {!members && <div className="skeleton m-5 h-12" role="status" aria-label="Loading" />}
          <ul className="divide-y divide-zinc-100">
            {members?.map((m) => {
              const me = m.user_id === session.user.id;
              return (
                <li key={m.id} className="flex flex-wrap items-center gap-3 px-5 py-3" data-testid="member">
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">{m.display_name}{me && <span className="font-normal text-zinc-500"> (you)</span>}</p>
                    <p className="truncate text-xs text-zinc-500">{m.email}</p>
                  </div>
                  <select className="input" aria-label={`Role of ${m.display_name}`} value={m.role} disabled={busy !== null || me}
                    onChange={(e) => { const next = e.target.value; void run(m.id, async () => {
                      await api(`${base}/memberships/${m.id}`, { method: "PATCH", body: { role: next } });
                      return `${m.display_name} is now ${ROLES.find((r) => r.value === next)?.label.toLowerCase()}.`;
                    }); }}>
                    {ROLES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                  </select>
                  {!me && (confirming === m.id ? (
                    <span className="flex gap-2">
                      <button className="btn text-red-700" disabled={busy !== null} onClick={() => void run(m.id, async () => {
                        await api(`${base}/memberships/${m.id}`, { method: "DELETE" });
                        return `${m.display_name} no longer has access. Their posts are kept.`;
                      })}>Remove access</button>
                      <button className="btn" onClick={() => setConfirming(null)}>Keep</button>
                    </span>
                  ) : <button className="btn" disabled={busy !== null} onClick={() => setConfirming(m.id)} aria-label={`Remove ${m.display_name}`}>Remove</button>)}
                </li>
              );
            })}
            {invites.map((i) => (
              <li key={i.id} className="flex flex-wrap items-center gap-3 px-5 py-3" data-testid="invite">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">{i.email}</p>
                  <p className="text-xs text-zinc-500">Invited as {i.role}. The link works until {new Date(i.expires_at).toLocaleDateString(undefined, { day: "numeric", month: "long" })}.</p>
                </div>
                <button className="btn" disabled={busy !== null} onClick={() => void run(i.id, async () => {
                  await api(`${base}/invites/${i.id}`, { method: "DELETE" });
                  if (link?.email === i.email) setLink(null);
                  return "The invite was cancelled. Its link no longer works.";
                })}>Cancel invite</button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {admin && (
        <section className="card p-5" aria-labelledby="invite">
          <h2 id="invite" className="text-base font-semibold">Invite someone</h2>
          <p className="mt-1 text-sm text-zinc-600">You get a link to send them. They join with their own Facebook account, so there is no password to share.</p>
          {!available && <Alert tone="info" className="mt-3">Invites can be sent once Facebook sign-in is set up on this server.</Alert>}
          <form onSubmit={invite} className="mt-4 flex flex-wrap items-end gap-3">
            <label className="min-w-56 flex-1 text-sm font-medium">Email
              <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} disabled={!available} className="input mt-1 w-full" />
            </label>
            <label className="text-sm font-medium">Role
              <select value={role} onChange={(e) => setRole(e.target.value)} disabled={!available} className="input mt-1 block">
                {ROLES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
              </select>
            </label>
            <button className="btn btn-primary" disabled={!available || busy !== null}><Icon name="plus" />Create invite link</button>
          </form>
          <p className="mt-2 text-xs text-zinc-500">{ROLES.find((r) => r.value === role)?.label}: {ROLES.find((r) => r.value === role)?.can}.</p>
          {link && (
            <div className="mt-4 rounded-lg border border-teal-200 bg-teal-50 p-3" data-testid="invite-link">
              <p className="text-sm font-medium text-teal-900">Send this link to {link.email}. It works once, for 7 days, and is shown only now.</p>
              <div className="mt-2 flex gap-2">
                <input readOnly value={link.url} aria-label="Invite link" className="input min-w-0 flex-1 text-xs" onFocus={(e) => e.target.select()} />
                <button className="btn" onClick={() => void navigator.clipboard.writeText(link.url).then(() => setCopied(true), () => {})}>{copied ? "Copied" : "Copy"}</button>
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
