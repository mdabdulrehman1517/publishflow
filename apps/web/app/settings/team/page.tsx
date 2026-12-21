"use client";

import AppShell, { useApp } from "@/components/AppShell";
import TeamPanel from "@/components/TeamPanel";

function Keyed() {
  const { client } = useApp();
  return <TeamPanel key={client.client_id} />;
}

export default function TeamPage() {
  return <AppShell><Keyed /></AppShell>;
}
