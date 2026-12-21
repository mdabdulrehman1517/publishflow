// Main navigation, grouped by the job someone came to do (pure; unit-tested in nav.test.ts).

import type { IconName } from "@/components/ui";

export type NavItem = { href: string; label: string; icon: IconName; testId: string };
export const NAV: { group: string | null; items: NavItem[] }[] = [
  { group: null, items: [{ href: "/dashboard", label: "Overview", icon: "home", testId: "nav-dashboard" }] },
  { group: "Plan", items: [
    { href: "/calendar", label: "Calendar", icon: "calendar", testId: "nav-calendar" },
    { href: "/schedule", label: "Schedule", icon: "clock", testId: "nav-schedule" },
  ] },
  { group: "Create", items: [
    { href: "/drafts", label: "Posts and drafts", icon: "posts", testId: "nav-drafts" },
    { href: "/imports", label: "Bulk import", icon: "upload", testId: "nav-imports" },
  ] },
  { group: "Manage", items: [
    { href: "/settings/instagram", label: "Connected accounts", icon: "link", testId: "nav-instagram" },
    { href: "/settings/team", label: "Team", icon: "users", testId: "nav-team" },
    { href: "/settings/preferences", label: "Preferences", icon: "settings", testId: "nav-preferences" },
  ] },
];

export const activeNav = (pathname: string): NavItem | undefined =>
  NAV.flatMap((g) => g.items).find((n) => pathname === n.href || pathname.startsWith(`${n.href}/`));

export const pageTitle = (pathname: string): string =>
  pathname.startsWith("/drafts/") ? "Edit post" : activeNav(pathname)?.label ?? "PublishFlow";

/** Pages that show the new client in place. A single post belongs to one client, so it cannot stay open. */
export const keepsPageOnClientChange = (pathname: string): boolean =>
  ["/dashboard", "/calendar", "/settings", "/schedule", "/imports"].some((p) => pathname.startsWith(p));
