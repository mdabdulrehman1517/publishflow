import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";
import { PREFS_SCRIPT } from "@/lib/theme";
import "./globals.css";

// Hanken Grotesk (SIL Open Font License, app/fonts/OFL.txt), served from this origin: no request to a font service.
const latin = localFont({ src: "./fonts/hanken-grotesk-latin.woff2", weight: "100 900", variable: "--font-hanken", display: "swap" });
const latinExt = localFont({ src: "./fonts/hanken-grotesk-latin-ext.woff2", weight: "100 900", variable: "--font-hanken-ext", display: "swap", preload: false });

export const metadata: Metadata = { title: { default: "PublishFlow", template: "%s · PublishFlow" }, description: "Plan, approve and schedule Instagram content for every client." };
export const viewport: Viewport = {
  themeColor: [{ media: "(prefers-color-scheme: light)", color: "#f1f0f5" }, { media: "(prefers-color-scheme: dark)", color: "#0e0d12" }],
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    // The script below may add data-theme / data-nav before React hydrates.
    <html lang="en" className={`${latin.variable} ${latinExt.variable}`} suppressHydrationWarning>
      <head><script dangerouslySetInnerHTML={{ __html: PREFS_SCRIPT }} /></head>
      <body>{children}</body>
    </html>
  );
}
