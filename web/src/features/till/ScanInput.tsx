import { useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

const dialogOpen = () => document.querySelector('[role="dialog"]') !== null;

/**
 * The barcode box. It holds focus whenever no dialog is open (also after one closes) so the
 * scanner's keystrokes always land here; the scanner's Enter suffix submits.
 */
export function ScanInput({ onScan }: { onScan: (code: string) => void }) {
  const { t } = useTranslation();
  const ref = useRef<HTMLInputElement>(null);
  const [value, setValue] = useState("");

  useEffect(() => {
    const take = () => {
      const el = ref.current;
      if (el && !dialogOpen() && document.activeElement !== el) el.focus();
    };
    take();
    // Dialogs live in portals on <body>: whatever closes one, focus comes back here afterwards
    // (after the dialog's own "return focus to the opener" has run).
    const observer = new MutationObserver(take);
    observer.observe(document.body, { childList: true });
    return () => observer.disconnect();
  }, []);

  function submit(e: FormEvent) {
    e.preventDefault();
    const code = value.trim();
    setValue("");
    if (code) onScan(code);
  }

  return (
    <form onSubmit={submit} className="scan">
      <label htmlFor="scan-input">{t("till.sell.scan")}</label>
      <input
        id="scan-input" ref={ref} type="text" dir="ltr" autoComplete="off" autoCapitalize="none" spellCheck={false}
        value={value} onChange={(e) => setValue(e.target.value)}
        onBlur={() => setTimeout(() => {
          const el = ref.current;
          if (el && el.isConnected && !dialogOpen() && !(document.activeElement instanceof HTMLInputElement)) el.focus();
        }, 0)}
      />
    </form>
  );
}
