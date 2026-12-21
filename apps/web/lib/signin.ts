// Sign-in with Facebook: starting the round trip and the fixed result codes the server returns in ?facebook=...

import { api } from "./api";

const MESSAGES: Record<string, string> = {
  no_access: "This Facebook account isn't linked to PublishFlow yet. Ask your admin for an invite link, or sign in with your password and link Facebook on the Team page.",
  expired: "That sign-in took too long or was opened in another browser. Please try again.",
  cancelled: "Facebook sign-in was cancelled.",
  unavailable: "Facebook can't be reached right now. Please try again in a few minutes.",
  failed: "Facebook could not confirm who you are. Please try again.",
  in_use: "This Facebook account is already linked to another PublishFlow user.",
  invite_invalid: "This invite was already used, was cancelled or has expired. Ask for a new one.",
  email_exists: "This email address already has a PublishFlow account. Sign in with your password, link Facebook on the Team page, then open the invite again.",
};

/** The message for a result code, or null when there is nothing to report. Unknown codes get a general message. */
export function facebookMessage(search: string): string | null {
  const code = new URLSearchParams(search).get("facebook");
  if (!code || code === "linked") return null;
  return Object.hasOwn(MESSAGES, code) ? MESSAGES[code] : MESSAGES.failed;
}

export async function goToFacebook(path: "/auth/facebook/start" | "/auth/facebook/link", body: object = {}): Promise<void> {
  const { authorize_url } = await api<{ authorize_url: string }>(path, { method: "POST", body });
  window.location.assign(authorize_url);
}
