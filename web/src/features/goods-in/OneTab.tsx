import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { TabState } from "../../lib/tabLock";
import { usePending, usePendingEntries } from "../../lib/usePending";

/** One tab at a time: two would work with different copies of what is not saved yet. */
export function OneTab({ id, children }: { id: string; children: ReactNode }) {
  const { tab, queue } = usePending(id, true);
  return <Tab tab={tab} takeOver={() => queue.takeOver()} what="goodsIn">{children}</Tab>;
}
/** The same for counting stock. */
export function OneCountTab({ id, children }: { id: string; children: ReactNode }) {
  const { tab, queue } = usePendingEntries(id, true);
  return <Tab tab={tab} takeOver={() => queue.takeOver()} what="counts">{children}</Tab>;
}

function Tab({ tab, takeOver, what, children }: { tab: TabState; takeOver: () => void; what: "goodsIn" | "counts"; children: ReactNode }) {
  const { t } = useTranslation();
  if (tab === "mine") return children;
  const unsure = tab === "unsure";
  if (tab !== "elsewhere" && !unsure) return <p role="status" className="center-note">{t("app.loading")}</p>;
  return (
    <div role="status" className="banner banner--warning">
      <p>{t(`${what}.${unsure ? "maybeElsewhere" : "elsewhere"}`)}</p>
      <button type="button" className="btn btn--primary" onClick={takeOver}>{t(unsure ? "goodsIn.useHere" : "goodsIn.goOnHere")}</button>
    </div>
  );
}
