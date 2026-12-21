"use client";

import ThemeMenu from "@/components/ThemeMenu";
import { Logo } from "@/components/ui";

// Decoration only: a planned week as abstract squares. It shows no post, client, time or number.
const VIOLET = "#5a3fd0", LILAC = "#cbc1f6", INK = "#26232f", AMBER = "#e2a43f", CREAM = "#efe8db";
const ART = [
  <><rect width="100" height="100" fill={VIOLET} /><circle cx="50" cy="100" r="46" fill={LILAC} /></>,
  <><rect width="100" height="100" fill={CREAM} /><circle cx="50" cy="50" r="25" fill={AMBER} /></>,
  null,
  <><rect width="100" height="100" fill={INK} /><path d="M0 76C30 76 30 32 62 32c20 0 20 16 38 16" fill="none" stroke={LILAC} strokeWidth="9" /></>,
  <><rect width="100" height="100" fill={LILAC} /><path d="M0 100V52l28-22 26 26 20-14 26 22v36z" fill={VIOLET} /></>,
  null,
  <><rect width="100" height="100" fill={AMBER} /><path d="M50 0h50v50A50 50 0 0 1 50 0M0 50a50 50 0 0 1 50 50H0z" fill={INK} /></>,
  <><rect width="100" height="100" fill={VIOLET} /><path d="M22 22h56v56H22z" fill="none" stroke={CREAM} strokeWidth="7" /></>,
  null,
  <><rect width="100" height="100" fill={INK} /><circle cx="36" cy="42" r="19" fill={VIOLET} /><circle cx="64" cy="58" r="19" fill={AMBER} /></>,
  <><rect width="100" height="100" fill={CREAM} /><path d="M0 100 100 0v100z" fill={LILAC} /></>,
  null,
];

export default function AuthLayout({ title, intro, children }: { title: string; intro?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="grid min-h-dvh bg-surface lg:grid-cols-[minmax(27rem,35rem)_minmax(0,1fr)]">
      <div className="flex min-w-0 flex-col px-5 py-5 sm:px-10 lg:px-18 lg:py-8">
        <header className="flex items-center gap-2.5"><Logo className="size-8" /><span className="flex-1 text-base font-bold tracking-[-0.01em]">PublishFlow</span><ThemeMenu /></header>
        <main className="mx-auto flex w-full max-w-90 flex-1 flex-col justify-center py-10 lg:mx-0">
          <h1 className="text-[28px] leading-9 font-[650] tracking-[-0.02em]">{title}</h1>
          {intro && <p className="mt-2 text-muted">{intro}</p>}
          {children}
        </main>
      </div>
      <aside aria-hidden="true" className="hidden flex-col justify-center border-l border-line bg-shell px-16 py-12 lg:flex">
        <div className="mx-auto w-full max-w-[min(42rem,78vh)]">
          <div className="grid grid-cols-4 gap-3.5">
            {["Mon", "Tue", "Wed", "Thu"].map((d) => <span key={d} className="text-[13px] font-semibold text-subtle">{d}</span>)}
            {ART.map((art, i) => art
              ? <svg key={i} viewBox="0 0 100 100" className="aspect-square w-full rounded-2xl">{art}</svg>
              : <span key={i} className="aspect-square rounded-2xl border border-dashed border-line-strong" />)}
          </div>
          <p className="mt-8 text-[22px] leading-8 font-[650] tracking-[-0.01em]">Every client&apos;s month, planned, approved and on time.</p>
        </div>
      </aside>
    </div>
  );
}
