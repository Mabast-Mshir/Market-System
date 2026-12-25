import { useTranslation } from "react-i18next";
import { retryAll, type Snapshot } from "../../lib/pendingLines";

/** How many lines are not safe yet. Lines on their way are not mentioned: they say so themselves,
 *  and a screen reader is not interrupted for each one. */
export function PendingNotice({ pending, children }: { pending: Pick<Snapshot<unknown>, "lines" | "checks" | "notKept">; children?: React.ReactNode }) {
  const { t } = useTranslation();
  const unsaved = pending.lines.filter((l) => l.state === "unsaved").length;
  const decide = new Set([
    ...pending.lines.filter((l) => l.state === "attention").map((l) => l.id),
    ...pending.checks.filter((c) => c.differs).map((c) => c.lineId),
  ]).size;
  return (
    <div role="status">
      {pending.notKept && pending.lines.length > 0 && <p className="banner banner--warning"><strong>{t("goodsIn.notKept")}</strong></p>}
      {(unsaved > 0 || decide > 0) && (
        <div className="banner banner--warning">
          {unsaved > 0 && (
            <div className="banner__line">
              <strong>{t("pending.count", { count: unsaved })}</strong>
              <button type="button" className="btn" onClick={retryAll}>{t("pending.retry")}</button>
            </div>
          )}
          {unsaved > 0 && !pending.notKept && <p>{t("pending.kept")}</p>}
          {decide > 0 && <p><strong>{t("pending.decide", { count: decide })}</strong></p>}
          {children}
        </div>
      )}
    </div>
  );
}
