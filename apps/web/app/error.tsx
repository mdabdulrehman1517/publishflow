"use client";

import { useEffect } from "react";
import Notice from "@/components/Notice";

export default function ErrorPage({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => { console.error(error); }, [error]);
  const digest = error instanceof Error && "digest" in error ? String(error.digest) : null;
  return (
    // A full page load for the way out: the broken client state is not carried along.
    <Notice alert icon="alert" title="This page stopped working" action={<><button type="button" className="btn btn-primary" onClick={() => retry()}>Try again</button><a href="/dashboard" className="btn">Go to the overview</a></>}>
      Nothing was scheduled or published by this error. Everything you saved is still there.{digest && <span className="mt-2 block text-xs text-subtle">Error reference: {digest}</span>}
    </Notice>
  );
}
