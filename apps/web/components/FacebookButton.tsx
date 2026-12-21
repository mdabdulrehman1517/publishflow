"use client";

export default function FacebookButton({ busy, disabled, onClick, children = "Continue with Facebook" }: {
  busy: boolean; disabled?: boolean; onClick: () => void; children?: React.ReactNode;
}) {
  return (
    <button type="button" onClick={onClick} disabled={busy || disabled} data-testid="facebook-button"
      className="flex min-h-11 w-full items-center justify-center gap-2.5 rounded-[10px] bg-[#0866ff] px-4 font-semibold text-white transition-colors duration-150 hover:bg-[#0757d8] disabled:cursor-not-allowed disabled:opacity-60">
      <svg viewBox="0 0 24 24" aria-hidden="true" className="size-5 flex-none" fill="currentColor">
        <path d="M24 12a12 12 0 1 0-13.875 11.854v-8.385H7.078V12h3.047V9.356c0-3.007 1.792-4.669 4.533-4.669 1.312 0 2.686.235 2.686.235v2.953H15.83c-1.491 0-1.956.925-1.956 1.874V12h3.328l-.532 3.469h-2.796v8.385A12 12 0 0 0 24 12" />
      </svg>
      {busy ? "Opening Facebook…" : children}
    </button>
  );
}
