"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import FacebookButton from "@/components/FacebookButton";
import { Logo } from "@/components/ui";
import { api, errorText, setCsrf, takeReturnPath, type Session } from "@/lib/api";
import { facebookMessage, goToFacebook } from "@/lib/signin";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"password" | "facebook" | null>(null);
  const [facebook, setFacebook] = useState(false);

  useEffect(() => {
    setError(facebookMessage(window.location.search));
    // Without an answer the password form alone is still a complete sign-in page.
    api<{ facebook: boolean }>("/auth/options").then((o) => setFacebook(o.facebook), () => {});
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy("password");
    setError(null);
    try {
      const s = await api<Session>("/auth/login", { method: "POST", body: { email, password } });
      setCsrf(s.csrf_token);
      router.replace(takeReturnPath());
    } catch (err) {
      setError(errorText(err, "Cannot reach the API."));
    } finally {
      setBusy(null);
    }
  }

  async function withFacebook() {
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
    <main className="flex min-h-dvh flex-col items-center justify-center px-4 py-10">
      <div className="mb-6 flex items-center gap-2.5"><Logo className="h-9 w-9" /><span className="text-xl font-semibold tracking-tight">PublishFlow</span></div>
      <div className="card w-full max-w-sm p-7">
      <h1 className="text-lg font-semibold">Sign in to your workspace</h1>
      <p className="mt-1 text-sm text-zinc-600">{facebook ? "Use the Facebook account linked to your workspace." : "Use the account your administrator gave you."}</p>
      {error && <p role="alert" className="mt-4 text-sm text-red-700">{error}</p>}
      {facebook && (
        <>
          <div className="mt-5"><FacebookButton busy={busy === "facebook"} disabled={busy !== null} onClick={() => void withFacebook()} /></div>
          <div className="mt-5 flex items-center gap-3 text-xs text-zinc-500">
            <span className="h-px flex-1 bg-zinc-200" />or use your password<span className="h-px flex-1 bg-zinc-200" />
          </div>
        </>
      )}
      <form onSubmit={submit} className="mt-4 space-y-3">
        <label className="block text-sm font-medium">
          Email
          <input name="email" type="email" required autoComplete="username" value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="input mt-1 w-full" />
        </label>
        <label className="block text-sm font-medium">
          Password
          <input name="password" type="password" required autoComplete="current-password" value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="input mt-1 w-full" />
        </label>
        <button disabled={busy !== null} className={`btn w-full py-2 ${facebook ? "" : "btn-primary"}`}>
          {busy === "password" ? "Signing in…" : "Sign in"}
        </button>
      </form>
      </div>
    </main>
  );
}
