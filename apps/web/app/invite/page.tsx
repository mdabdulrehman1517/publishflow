"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import AuthLayout from "@/components/AuthLayout";
import FacebookButton from "@/components/FacebookButton";
import { Alert } from "@/components/ui";
import { api, errorText } from "@/lib/api";
import { goToFacebook } from "@/lib/signin";

type Invite = { client_name: string; role: string };

export default function InvitePage() {
  const [token, setToken] = useState("");
  const [invite, setInvite] = useState<Invite | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    document.title = "Workspace invite · PublishFlow";
    // The token is in the fragment, which browsers never send to a server.
    const t = window.location.hash.slice(1);
    setToken(t);
    api<Invite>("/auth/invite", { method: "POST", body: { token: t } })
      .then(setInvite, (e) => setError(t.length < 20 ? "This invite link is incomplete. Copy the whole link." : errorText(e, "Cannot reach PublishFlow. Try again.")));
  }, []);

  async function accept() {
    if (busy) return;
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
    <AuthLayout title={invite ? `Join ${invite.client_name}` : "Workspace invite"}
      intro={invite && <>You&apos;ve been invited as <strong className="font-semibold text-ink capitalize">{invite.role}</strong>. Use your Facebook account to join. PublishFlow only sees your name and profile picture.</>}>
      {error && <Alert tone="error" className="mt-6">{error}</Alert>}
      {invite && <div className="mt-7"><FacebookButton busy={busy} onClick={() => void accept()} /></div>}
      {!invite && !error && <div className="skeleton mt-7 h-11 w-full" role="status" aria-label="Loading the invite" />}
      <p className="mt-6"><Link href="/login" className="link inline-flex min-h-6 items-center">Go to sign in</Link></p>
    </AuthLayout>
  );
}
