"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import AuthLayout from "@/components/AuthLayout";
import FacebookButton from "@/components/FacebookButton";
import { Alert, IconButton } from "@/components/ui";
import { api, errorText, setCsrf, takeReturnPath, type Session } from "@/lib/api";
import { facebookMessage, goToFacebook } from "@/lib/signin";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"password" | "facebook" | null>(null);
  const [facebook, setFacebook] = useState(false);

  useEffect(() => {
    document.title = "Sign in · PublishFlow";
    setError(facebookMessage(window.location.search));
    // Without an answer the password form alone is still a complete sign-in page.
    api<{ facebook: boolean }>("/auth/options").then((o) => setFacebook(o.facebook), () => {});
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy("password");
    setError(null);
    try {
      const s = await api<Session>("/auth/login", { method: "POST", body: { email, password } });
      setCsrf(s.csrf_token);
      router.replace(takeReturnPath());  // stays busy until the next page is there, so it cannot be sent twice
    } catch (err) {
      setError(errorText(err, "Cannot reach the API."));
      setBusy(null);
    }
  }

  async function withFacebook() {
    if (busy) return;
    setBusy("facebook");
    setError(null);
    try {
      await goToFacebook("/auth/facebook/start");
    } catch (err) {
      setError(errorText(err, "Cannot reach the API."));
      setBusy(null);
    }
  }

  return (
    <AuthLayout title="Sign in to your workspace" intro={facebook ? "Use the Facebook account linked to your workspace." : "Use the account your administrator gave you."}>
      {error && <Alert tone="error" className="mt-6">{error}</Alert>}
      {facebook && (
        <>
          <div className="mt-6"><FacebookButton busy={busy === "facebook"} disabled={busy !== null} onClick={() => void withFacebook()} /></div>
          <div className="mt-6 flex items-center gap-3 text-xs text-subtle">
            <span className="h-px flex-1 bg-line" />or use your password<span className="h-px flex-1 bg-line" />
          </div>
        </>
      )}
      <form onSubmit={submit} className={`space-y-4 ${facebook ? "mt-5" : "mt-7"}`} aria-busy={busy !== null}>
        <label className="field">Email
          <input name="email" type="email" required autoComplete="username" autoCapitalize="none" spellCheck={false} value={email} onChange={(e) => setEmail(e.target.value)} className="input min-h-11 font-normal" />
        </label>
        <div className="field">
          <label htmlFor="password">Password</label>
          <span className="relative block">
            <input id="password" name="password" type={visible ? "text" : "password"} required autoComplete="current-password" autoCapitalize="none" spellCheck={false} value={password}
              onChange={(e) => setPassword(e.target.value)} className="input min-h-11 w-full pr-12 font-normal" />
            <IconButton icon={visible ? "eyeoff" : "eye"} label={visible ? "Hide password" : "Show password"} tip={null} data-testid="toggle-password"
              className="btn-ghost absolute! top-1/2 right-1 -translate-y-1/2" iconClass="size-[18px]" onClick={() => setVisible(!visible)} />
          </span>
        </div>
        <button disabled={busy !== null} className={`btn mt-2 min-h-11 w-full ${facebook ? "" : "btn-primary"}`}>{busy === "password" ? "Signing in…" : "Sign in"}</button>
      </form>
    </AuthLayout>
  );
}
