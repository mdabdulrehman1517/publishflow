import type { Metadata } from "next";
import Link from "next/link";
import Notice from "@/components/Notice";

export const metadata: Metadata = { title: "Page not found" };

export default function NotFound() {
  return (
    <Notice icon="search" title="This page does not exist" action={<><Link href="/dashboard" className="btn btn-primary">Go to the overview</Link><Link href="/drafts" className="btn">All posts</Link></>}>
      The address may be mistyped, or the page was moved. Your posts are not affected.
    </Notice>
  );
}
