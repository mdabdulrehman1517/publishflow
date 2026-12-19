import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = { title: "FlipOS Instagram Scheduler (local)" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
