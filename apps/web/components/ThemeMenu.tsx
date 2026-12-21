"use client";

import { useEffect, useRef, useState } from "react";
import { Icon, type IconName } from "@/components/ui";
import type { ThemeChoice } from "@/lib/theme";
import { usePrefs } from "@/lib/usePrefs";

export const THEMES: { value: ThemeChoice; label: string; icon: IconName; hint: string }[] = [
  { value: "light", label: "Light", icon: "sun", hint: "Always light" },
  { value: "dark", label: "Dark", icon: "moon", hint: "Always dark" },
  { value: "system", label: "System", icon: "monitor", hint: "Follows this device" },
];

/** Quick theme choice in the top bar. Arrow keys move, Escape closes and returns focus to the button. */
export default function ThemeMenu() {
  const { theme, shown, setTheme } = usePrefs();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    box.current?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus();
    const away = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [open]);

  const close = () => { setOpen(false); button.current?.focus(); };
  function keys(e: React.KeyboardEvent) {
    if (e.key === "Escape") { e.preventDefault(); close(); return; }
    if (e.key === "Tab") { setOpen(false); return; }
    const step = e.key === "ArrowDown" ? 1 : e.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const all = [...e.currentTarget.querySelectorAll<HTMLElement>('[role="menuitemradio"]')];
    all[(all.indexOf(document.activeElement as HTMLElement) + step + all.length) % all.length].focus();
  }

  return (
    <div ref={box} className="relative">
      <button ref={button} type="button" className="btn btn-icon btn-ghost" aria-label={`Theme: ${theme}`} aria-haspopup="menu" aria-expanded={open}
        data-testid="theme-menu" onClick={() => setOpen(!open)}><Icon name={shown === "dark" ? "moon" : "sun"} className="size-[18px]" /></button>
      {open && (
        <div role="menu" aria-label="Theme" onKeyDown={keys} className="absolute top-full right-0 z-40 mt-1.5 w-44 rounded-xl border border-line bg-raised p-1 shadow-pop">
          {THEMES.map((t) => (
            <button key={t.value} type="button" role="menuitemradio" aria-checked={theme === t.value} data-testid={`theme-${t.value}`}
              tabIndex={theme === t.value ? 0 : -1} onClick={() => { setTheme(t.value); close(); }}
              className="flex min-h-9 w-full items-center gap-2.5 rounded-lg px-2.5 text-left font-medium hover:bg-hover focus-visible:outline-offset-[-2px] pointer-coarse:min-h-11">
              <Icon name={t.icon} className="size-4 text-muted" /><span className="flex-1">{t.label}</span>
              {theme === t.value && <Icon name="check" className="size-4 text-brand-ink" />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
