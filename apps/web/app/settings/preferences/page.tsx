"use client";

// Interface preferences. They belong to this browser, not to the account: the API has nowhere to keep them.

import AppShell from "@/components/AppShell";
import { THEMES } from "@/components/ThemeMenu";
import { Icon } from "@/components/ui";
import type { NavChoice, ThemeChoice } from "@/lib/theme";
import { usePrefs } from "@/lib/usePrefs";

// Drawn with fixed colours: each card shows its own theme, whichever one the page is using.
const LOOK = {
  light: { shell: "#f1f0f5", sheet: "#ffffff", line: "#d2cfdc", ink: "#1c1a24", tile: "#eeecf3", soft: "#d9d1fa", brand: "#5a3fd0" },
  dark: { shell: "#0e0d12", sheet: "#1e1c25", line: "#3d3949", ink: "#f1f0f5", tile: "#33303d", soft: "#3a3268", brand: "#6f55e3" },
};
function Sample({ scheme }: { scheme: keyof typeof LOOK }) {
  const c = LOOK[scheme];
  return (
    <>
      <rect width="240" height="110" fill={c.shell} /><rect x="60" y="10" width="172" height="110" rx="8" fill={c.sheet} stroke={c.line} />
      <rect x="10" y="14" width="11" height="11" rx="3.5" fill={c.brand} /><path d="M12 38h34M12 48h24M12 58h30" stroke={c.line} strokeWidth="5" strokeLinecap="round" />
      <path d="M73 26h60" stroke={c.ink} strokeWidth="6" strokeLinecap="round" />
      <rect x="70" y="40" width="46" height="46" rx="6" fill={c.brand} /><rect x="123" y="40" width="46" height="46" rx="6" fill={c.tile} /><rect x="176" y="40" width="46" height="46" rx="6" fill={c.soft} />
    </>
  );
}

function Preferences() {
  const { theme, nav, setTheme, setNav } = usePrefs();
  const widths: { value: NavChoice; label: string; hint: string }[] = [
    { value: "full", label: "Full", hint: "Icons with their names" }, { value: "rail", label: "Compact", hint: "Icons only, more room for the calendar" },
  ];
  return (
    <div className="page max-w-[64rem]">
      <h1 className="h1">Preferences</h1>
      <p className="mt-1 text-muted">How PublishFlow looks in this browser. Other people and other devices are not affected.</p>
      <fieldset className="mt-7">
        <legend className="h2">Theme</legend>
        <p className="text-[13px] text-muted">Your images and videos always keep their own colours.</p>
        <div className="mt-3.5 grid gap-4 sm:grid-cols-3">
          {THEMES.map((t) => (
            <label key={t.value} className="group block rounded-2xl border border-line-strong p-2 transition-colors duration-150 hover:bg-hover has-checked:border-brand has-checked:bg-selected has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-focus">
              <svg viewBox="0 0 240 110" aria-hidden="true" className="block w-full rounded-xl border border-line">
                <Sample scheme={t.value === "dark" ? "dark" : "light"} />
                {t.value === "system" && <><clipPath id="half"><path d="M140 0h100v110H96z" /></clipPath><g clipPath="url(#half)"><Sample scheme="dark" /></g></>}
              </svg>
              <span className="flex items-center gap-2.5 px-1.5 pt-3 pb-1.5">
                <input type="radio" name="theme" value={t.value} checked={theme === t.value} onChange={() => setTheme(t.value as ThemeChoice)} data-testid={`pref-theme-${t.value}`} className="focus-visible:outline-none" />
                <span className="flex-1"><span className="block leading-5 font-semibold">{t.label}</span><span className="block text-xs leading-4 text-muted">{t.hint}</span></span>
                <Icon name={t.icon} className="size-[18px] text-muted" />
              </span>
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset className="mt-9 max-lg:hidden">
        <legend className="h2">Sidebar</legend>
        <div className="mt-3 grid gap-4 sm:grid-cols-3">
          {widths.map((w) => (
            <label key={w.value} className="flex items-start gap-2.5 rounded-2xl border border-line-strong p-3.5 transition-colors duration-150 hover:bg-hover has-checked:border-brand has-checked:bg-selected has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-focus">
              <input type="radio" name="nav" value={w.value} checked={nav === w.value} onChange={() => setNav(w.value)} data-testid={`pref-nav-${w.value}`} className="mt-0.5 focus-visible:outline-none" />
              <span><span className="block leading-5 font-semibold">{w.label}</span><span className="block text-xs leading-4 text-muted">{w.hint}</span></span>
            </label>
          ))}
        </div>
      </fieldset>
    </div>
  );
}

export default function PreferencesPage() {
  return <AppShell><Preferences /></AppShell>;
}
