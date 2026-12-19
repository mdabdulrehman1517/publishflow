"use client";

import AppShell, { useApp } from "@/components/AppShell";
import InstagramPanel from "@/components/InstagramPanel";

function Keyed() {
  const { client } = useApp();
  // Keyed by client: switching clients discards any pending chooser, confirmation or busy state.
  return <InstagramPanel key={client.client_id} />;
}

export default function InstagramSettingsPage() {
  return <AppShell><Keyed /></AppShell>;
}
