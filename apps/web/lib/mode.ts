// How this server is running, set once from the session before any page renders (AppShell). It only chooses
// wording: every rule about what may be scheduled or published is enforced by the server.

import { SIM_BADGE } from "./schedule";

export type ProviderMode = "disabled" | "simulated" | "live";
let provider: ProviderMode = "simulated";
let publishing = false;

export function setServerMode(s: { instagram_provider_mode: ProviderMode; live_publishing_enabled: boolean }): void {
  provider = s.instagram_provider_mode;
  publishing = provider === "live" && s.live_publishing_enabled;
}
export const isLiveMode = () => provider === "live";
/** A server for real use, also before Instagram is set up on it: no simulator wording. */
export const isRealServer = () => provider !== "simulated";
export const livePublishing = () => publishing;

export function modeBadge(): string {
  if (publishing) return "Scheduled posts are published on Instagram";
  if (provider === "live") return "Posts can be planned; nothing is published yet";
  return provider === "simulated" ? SIM_BADGE : "Instagram is not set up yet";
}
/** "Published in simulation" on a server without a real provider, "Published" on a live one. */
export const inMode = (label: string): string => (isRealServer() ? label.replace(" in simulation", "") : label);
