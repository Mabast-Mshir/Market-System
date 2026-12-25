import { useEffect, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { StackTable } from "./StackTable";

export type Difference = { key: string; field: string; stored: string; mine: string };

/**
 * What someone else stored meanwhile beside what the user typed; the user decides. A choice
 * without its handler is not offered.
 */
export function Changed({ note, differences, children, busy, useStoredLabel, saveMineLabel, onUseStored, onSaveMine, onClose }: {
  note: string;
  differences: Difference[];
  children?: ReactNode;
  busy: boolean;
  useStoredLabel?: string;
  saveMineLabel?: string;
  onUseStored?: () => void;
  onSaveMine?: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const text = useRef<HTMLParagraphElement>(null);
  useEffect(() => text.current?.focus(), []);
  return (
    <>
      <p ref={text} role="alert" tabIndex={-1} className="form-error">{note}</p>
      {differences.length > 0 && (
        <StackTable
          columns={[{ label: t("changed.field") }, { label: t("changed.stored") }, { label: t("changed.mine") }]}
          rows={differences.map((d) => ({
            key: d.key,
            cells: [<strong dir="auto">{d.field}</strong>, <bdi>{d.stored}</bdi>, <bdi>{d.mine}</bdi>],
          }))}
        />
      )}
      {children}
      <div className="toolbar">
        {onUseStored && (
          <button type="button" className="btn btn--primary" disabled={busy} onClick={onUseStored}>{useStoredLabel ?? t("changed.useStored")}</button>
        )}
        {onSaveMine && (
          <button type="button" className="btn" disabled={busy} onClick={onSaveMine}>{saveMineLabel ?? t("changed.saveMine")}</button>
        )}
        <button type="button" className="btn" onClick={onClose}>{t("app.back")}</button>
      </div>
    </>
  );
}
