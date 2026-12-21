"use client";

import { EmptyState, Logo, type IconName } from "@/components/ui";

/** A whole page with one message: not found, and errors that no screen could handle itself. */
export default function Notice({ icon, title, children, action, alert = false }: {
  icon: IconName; title: string; children: React.ReactNode; action: React.ReactNode; alert?: boolean;
}) {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-6 px-4 py-10">
      <span className="flex items-center gap-2.5"><Logo className="size-8" /><span className="text-base font-bold tracking-[-0.01em]">PublishFlow</span></span>
      <div className="panel w-full max-w-md" role={alert ? "alert" : undefined}>
        <EmptyState icon={icon} title={title} action={action} heading>{children}</EmptyState>
      </div>
    </main>
  );
}
