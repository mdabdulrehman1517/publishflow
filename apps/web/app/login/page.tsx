"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { api, ApiError, setCsrf, type Session } from "@/lib/api";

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
      router.replace("/drafts");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Cannot reach the API.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto mt-24 max-w-sm rounded-lg border border-stone-200 bg-white p-6 shadow-sm">
      <h1 className="text-lg font-semibold">Sign in</h1>
      <p className="mt-1 text-sm text-stone-600">Local development account. No Instagram access.</p>
      <form onSubmit={submit} className="mt-4 space-y-3">
        <label className="block text-sm">
          Email
          <input name="email" type="email" required autoComplete="username" value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="mt-1 w-full rounded border border-stone-300 px-2 py-1.5" />
        </label>
        <label className="block text-sm">
          Password
          <input name="password" type="password" required autoComplete="current-password" value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="mt-1 w-full rounded border border-stone-300 px-2 py-1.5" />
        </label>
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        <button disabled={busy} className="w-full rounded bg-stone-900 py-2 text-white disabled:opacity-50">
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </main>
  );
}
