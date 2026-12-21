"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Logo } from "@/components/ui";
import { api, ApiError, setCsrf, takeReturnPath, type Session } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const s = await api<Session>("/auth/login", { method: "POST", body: { email, password } });
      setCsrf(s.csrf_token);
      router.replace(takeReturnPath());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Cannot reach the API.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-dvh flex-col items-center justify-center px-4 py-10">
      <div className="mb-6 flex items-center gap-2.5"><Logo className="h-9 w-9" /><span className="text-xl font-semibold tracking-tight">PublishFlow</span></div>
      <div className="card w-full max-w-sm p-7">
      <h1 className="text-lg font-semibold">Sign in to your workspace</h1>
      <p className="mt-1 text-sm text-zinc-600">Use the account your administrator gave you.</p>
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
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        <button disabled={busy} className="btn btn-primary w-full py-2">
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
      </div>
    </main>
  );
}
