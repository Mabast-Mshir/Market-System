import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { usePending } from "../../lib/usePending";

/** One tab at a time: two would work with different copies of what is not saved yet. */
export function OneTab({ id, children }: { id: string; children: ReactNode }) {
  const { t } = useTranslation();
  const { tab, queue } = usePending(id, true);
  if (tab === "mine") return children;
  const unsure = tab === "unsure";
  if (tab !== "elsewhere" && !unsure) return <p role="status" className="center-note">{t("app.loading")}</p>;
  return (
    <div role="status" className="banner banner--warning">
      <p>{t(unsure ? "goodsIn.maybeElsewhere" : "goodsIn.elsewhere")}</p>
      <button type="button" className="btn btn--primary" onClick={() => queue.takeOver()}>{t(unsure ? "goodsIn.useHere" : "goodsIn.goOnHere")}</button>
    </div>
  );
}
