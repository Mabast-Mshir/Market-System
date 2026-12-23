import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ApiError } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { apiErrorText } from "../../lib/errors";
import { suspendedKey, useSuspended } from "./useBasket";
import { useTillMoney, useTillSession } from "./useTillSession";

/** The baskets on hold (F8), with when they were suspended, how many items, the total and when they expire. */
export function SuspendedList({ onResume, onClose }: { onResume: (id: string) => Promise<unknown>; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const { user } = useTillSession();
  const money = useTillMoney();
  const queryClient = useQueryClient();
  const list = useSuspended();
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const fmt = new Intl.DateTimeFormat(i18n.language, { dateStyle: "short", timeStyle: "short", timeZone: user?.store.timezone });
  const time = (iso: string | null) => (iso ? fmt.format(new Date(iso)) : "—");

  async function resume(id: string) {
    setError(null);
    setPending(true);
    try {
      await onResume(id);
      onClose();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setError(err instanceof ApiError && err.code === "basket_open" ? t("till.sell.resume.basketOpen") : apiErrorText(err));
      if (err instanceof ApiError && (err.code === "basket_taken" || err.code === "basket_expired")) {
        void queryClient.invalidateQueries({ queryKey: suspendedKey });
      }
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog title={t("till.sell.resume.title")} onClose={onClose}>
      <div className="till-dialog">
        {list.isError && <p role="alert" className="form-error">{apiErrorText(list.error)}</p>}
        {error && <p role="alert" className="form-error">{error}</p>}
        {list.isPending && <p role="status">{t("till.loading")}</p>}
        {list.data && list.data.length === 0 && <p>{t("till.sell.resume.none")}</p>}
        {list.data && list.data.length > 0 && (
          <table className="sell-table" aria-label={t("till.sell.resume.title")}>
            <thead>
              <tr>
                <th scope="col">{t("till.sell.resume.suspendedAt")}</th>
                <th scope="col" className="num">{t("till.sell.resume.items")}</th>
                <th scope="col" className="num">{t("till.sell.total")}</th>
                <th scope="col">{t("till.sell.resume.expires")}</th>
                <th scope="col"><span className="sr-only">{t("till.sell.resume.action")}</span></th>
              </tr>
            </thead>
            <tbody>
              {list.data.map((b) => (
                <tr key={b.id}>
                  <td><bdi dir="ltr">{time(b.suspended_at)}</bdi></td>
                  <td className="num">{t("till.sell.resume.itemCount", { count: b.lines.filter((l) => l.voided_at === null).length + b.card_loads.length })}</td>
                  <td className="num"><bdi dir="ltr">{money(b.totals.total_minor)}</bdi></td>
                  <td><bdi dir="ltr">{time(b.expires_at)}</bdi></td>
                  <td>
                    <button type="button" className="btn btn--primary till-btn" disabled={pending} onClick={() => void resume(b.id)}>
                      {t("till.sell.resume.submit")}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <div className="toolbar">
          <button type="button" data-autofocus className="btn till-btn" onClick={onClose}>{t("till.sell.close")}</button>
        </div>
      </div>
    </Dialog>
  );
}
