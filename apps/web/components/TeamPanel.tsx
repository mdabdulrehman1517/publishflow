"use client";

import { useCallback, useEffect, useState } from "react";
import { useApp } from "@/components/AppShell";
import FacebookButton from "@/components/FacebookButton";
import { Alert, ConfirmDialog, Icon, PersonMark, Tag } from "@/components/ui";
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
  const [confirming, setConfirming] = useState<Member | null>(null);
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

  const remove = (m: Member) => run(m.id, async () => {
    await api(`${base}/memberships/${m.id}`, { method: "DELETE" });
    return `${m.display_name} no longer has access. Their posts are kept.`;
  });

  return (
    <div className="page max-w-[64rem]">
      <h1 className="h1">Team</h1>
      <p className="mt-1 text-muted">{admin ? `Who can work on ${client.name}, and what they can do.` : "Only admins can see and change who is on the team."}</p>
      {error && <Alert tone="error" className="mt-5">{error}</Alert>}
      {ok && <Alert tone="ok" className="mt-5">{ok}</Alert>}

      {admin && (members || !error) && (
        <section className="panel mt-6" aria-labelledby="members">
          <h2 id="members" className="h2 border-b border-line px-5 py-3.5">People in {client.name}{members && <span className="font-medium text-subtle"> · {members.length}</span>}</h2>
          {!members && !error && <div className="space-y-3 p-5" role="status" aria-label="Loading">{[0, 1].map((i) => <div key={i} className="skeleton h-10" />)}</div>}
          <ul className="divide-y divide-line">
            {members?.map((m) => {
              const me = m.user_id === session.user.id;
              return (
                <li key={m.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-5 py-3" data-testid="member">
                  <PersonMark name={m.display_name} className="size-9 text-xs" />
                  <div className="min-w-0 flex-1 basis-40">
                    <p className="truncate font-semibold">{m.display_name}{me && <span className="font-normal text-subtle"> (you)</span>}</p>
                    <p className="truncate text-[13px] leading-[18px] text-subtle">{m.email}</p>
                  </div>
                  <select className="input" aria-label={`Role of ${m.display_name}`} title={me ? "You cannot change your own role" : undefined} value={m.role} disabled={busy !== null || me}
                    onChange={(e) => { const next = e.target.value; void run(m.id, async () => {
                      await api(`${base}/memberships/${m.id}`, { method: "PATCH", body: { role: next } });
                      return `${m.display_name} is now ${ROLES.find((r) => r.value === next)?.label.toLowerCase()}.`;
                    }); }}>
                    {ROLES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                  </select>
                  {!me && <button type="button" className="btn btn-ghost" disabled={busy !== null} onClick={() => setConfirming(m)} aria-label={`Remove ${m.display_name}`}>Remove</button>}
                </li>
              );
            })}
            {invites.map((i) => (
              <li key={i.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-5 py-3" data-testid="invite">
                <span aria-hidden="true" className="flex size-9 flex-none items-center justify-center rounded-full border border-dashed border-field text-subtle"><Icon name="send" /></span>
                <div className="min-w-0 flex-1 basis-40">
                  <p className="truncate font-semibold">{i.email}</p>
                  <p className="text-[13px] leading-[18px] text-subtle">Invited as {i.role}. The link works until {new Date(i.expires_at).toLocaleDateString(undefined, { day: "numeric", month: "long" })}.</p>
                </div>
                <Tag tone="warn">Not joined yet</Tag>
                <button type="button" className="btn btn-ghost" disabled={busy !== null} onClick={() => void run(i.id, async () => {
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
        <section className="mt-9" aria-labelledby="invite">
          <h2 id="invite" className="h2">Invite someone</h2>
          <p className="mt-0.5 max-w-2xl text-muted">You get a link to send them. They join with their own Facebook account, so there is no password to share.</p>
          {available ? (
            <form onSubmit={invite} className="mt-4 flex flex-wrap items-end gap-3">
              <label className="field flex-1 basis-60">Email
                <input type="email" required autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} className="input w-full font-normal" />
              </label>
              <label className="field">Role
                <select value={role} onChange={(e) => setRole(e.target.value)} className="input" aria-describedby="role-can">
                  {ROLES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                </select>
              </label>
              <button className="btn btn-primary" disabled={busy !== null}><Icon name="plus" />{busy === "invite" ? "Creating…" : "Create invite link"}</button>
              <p id="role-can" className="hint basis-full">{ROLES.find((r) => r.value === role)?.label}: {ROLES.find((r) => r.value === role)?.can}.</p>
            </form>
          ) : <Alert tone="info" className="mt-4">Invites can be sent once Facebook sign-in is set up on this server.</Alert>}
          {link && (
            <div className="mt-4 rounded-2xl border border-line-strong bg-sunken p-4" data-testid="invite-link" role="status">
              <p className="font-semibold">Send this link to {link.email}</p>
              <p className="mt-0.5 text-[13px] text-muted">It works once, for 7 days, and is shown only now.</p>
              <div className="mt-3 flex gap-2">
                <input readOnly value={link.url} aria-label="Invite link" className="input min-w-0 flex-1" onFocus={(e) => e.target.select()} />
                <button type="button" className="btn" onClick={() => void navigator.clipboard.writeText(link.url).then(() => setCopied(true), () => {})}><Icon name={copied ? "check" : "copy"} />{copied ? "Copied" : "Copy"}</button>
              </div>
            </div>
          )}
        </section>
      )}

      <section className="mt-9 border-t border-line pt-7" aria-labelledby="your-sign-in">
        <h2 id="your-sign-in" className="h2">Your sign-in</h2>
        <div className="mt-0.5 flex flex-wrap items-start justify-between gap-x-6 gap-y-4">
          <p className="max-w-xl flex-1 basis-72 text-muted" data-testid="facebook-state">
            {linked ? <>Facebook is linked to <strong className="font-semibold text-ink">{session.user.email}</strong>. {only ? "It is how you sign in to PublishFlow." : "Your password keeps working as a backup."}</>
              : available ? "Link your Facebook account to sign in with one click. Your password keeps working as a backup."
              : "You sign in with your email and password. Facebook sign-in becomes available here once the Meta app is set up on this server."}
          </p>
          {linked && !only && (
            <button type="button" className="btn" disabled={busy !== null} onClick={() => void run("unlink", async () => {
              await api<Session>("/auth/facebook/unlink", { method: "POST" });
              await refresh();
              return "Facebook is no longer linked. Sign in with your password.";
            })}>Unlink Facebook</button>
          )}
          {!linked && available && (
            <div className="w-full max-w-60"><FacebookButton busy={busy === "link"} disabled={busy !== null}
              onClick={() => void run("link", async () => { await goToFacebook("/auth/facebook/link"); return null; })}>Link Facebook</FacebookButton></div>
          )}
        </div>
      </section>

      {confirming && (
        <ConfirmDialog title={`Remove ${confirming.display_name}?`} confirm="Remove access" cancel="Keep" busy={busy !== null}
          onConfirm={() => void remove(confirming).then(() => setConfirming(null))} onCancel={() => setConfirming(null)}>
          They can no longer open {client.name}. Their posts are kept.
        </ConfirmDialog>
      )}
    </div>
  );
}
