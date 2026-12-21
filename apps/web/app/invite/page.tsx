"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import FacebookButton from "@/components/FacebookButton";
import { Alert, Logo } from "@/components/ui";
import { api, errorText } from "@/lib/api";
import { goToFacebook } from "@/lib/signin";

type Invite = { client_name: string; role: string };

export default function InvitePage() {
  const [token, setToken] = useState("");
  const [invite, setInvite] = useState<Invite | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    // The token is in the fragment, which browsers never send to a server.
    const t = window.location.hash.slice(1);
    setToken(t);
    api<Invite>("/auth/invite", { method: "POST", body: { token: t } })
      .then(setInvite, (e) => setError(t.length < 20 ? "This invite link is incomplete. Copy the whole link." : errorText(e, "Cannot reach PublishFlow. Try again.")));
  }, []);

  async function accept() {
    setBusy(true);
    setError(null);
    try {
      await goToFacebook("/auth/facebook/start", { invite: token });
    } catch (e) {
      setError(errorText(e, "Cannot reach PublishFlow. Try again."));
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-dvh flex-col items-center justify-center px-4 py-10">
      <div className="mb-6 flex items-center gap-2.5"><Logo className="h-9 w-9" /><span className="text-xl font-semibold tracking-tight">PublishFlow</span></div>
      <div className="card w-full max-w-sm p-7">
        <h1 className="text-lg font-semibold">{invite ? `Join ${invite.client_name}` : "Workspace invite"}</h1>
        {invite && <p className="mt-1 mb-5 text-sm text-zinc-600">You&apos;ve been invited as <strong className="font-medium capitalize">{invite.role}</strong>. Use your Facebook account to join. PublishFlow only sees your name and profile picture.</p>}
        {error && <Alert tone="error" className="my-4">{error}</Alert>}
        {invite && <FacebookButton busy={busy} onClick={() => void accept()} />}
        {!invite && !error && <div className="skeleton mt-4 h-10 w-full" role="status" aria-label="Loading" />}
        <p className="mt-5 text-center text-sm"><Link href="/login" className="font-medium text-brand-700 hover:underline">Go to sign in</Link></p>
      </div>
    </main>
  );
}
