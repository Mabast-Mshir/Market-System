import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "react-router-dom";
import { onSessionExpired } from "../api/queryClient";
import { Dialog } from "../components/Dialog";
import { holdLeaving, type Go } from "../components/LeaveGuard";
import { refreshCount, takeConfirmedEntry } from "../features/counts/countData";
import { receiptKey, takeConfirmed } from "../features/goods-in/receiptData";
import { allPending, startSending, subscribePending } from "../lib/pendingLines";
import { useAuth } from "./auth";

/**
 * Keeps sending the lines of deliveries and stock counts that the server has not confirmed, on whatever page the user
 * is, and says so there. Signing out, or closing the page, asks first while there are any.
 */
export function PendingLinesHost() {
  const { t } = useTranslation();
  const userId = useAuth().me!.id;
  const queryClient = useQueryClient();
  const { pathname } = useLocation();
  const pending = useSyncExternalStore(subscribePending, allPending);
  const [waiting, setWaiting] = useState<{ go: Go } | null>(null);
  const some = pending.length > 0;

  useEffect(
    () =>
      startSending({
        userId,
        onConfirmed: (receiptId, lineId, line) => void takeConfirmed(queryClient, receiptId, lineId, line),
        onRefused: (receiptId) => void queryClient.invalidateQueries({ queryKey: receiptKey(receiptId) }),
        onSignedOut: onSessionExpired,
        counts: {
          onConfirmed: (countId, entryId, entry, replaces) => void takeConfirmedEntry(queryClient, countId, entryId, entry, replaces),
          onRefused: (countId) => void refreshCount(queryClient, countId),
        },
      }),
    [userId, queryClient],
  );
  useEffect(() => {
    if (!some) return setWaiting(null);
    const unload = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", unload);
    const letGo = holdLeaving((go) => setWaiting({ go }));
    return () => {
      window.removeEventListener("beforeunload", unload);
      letGo();
    };
  }, [some]);

  // The pages of the delivery, or of the count, show its lines themselves.
  const elsewhere = pending.filter((l) => l.state !== "saving" && !pathname.startsWith(l.page));
  return (
    <>
      {elsewhere.length > 0 && (
        <div role="status" className="banner banner--warning banner__line">
          <strong>{t("pending.count", { count: elsewhere.length })}</strong>
          <Link className="btn" to={elsewhere[0].page}>{t(elsewhere[0].of === "count" ? "pending.openCount" : "pending.open")}</Link>
        </div>
      )}
      {waiting && (
        <Dialog title={t("pending.leaveTitle")} onClose={() => setWaiting(null)}>
          <p>{t("pending.count", { count: pending.length })}. {t("pending.leaveText")}</p>
          <div className="toolbar">
            <button type="button" className="btn btn--primary" data-autofocus onClick={() => setWaiting(null)}>{t("pending.stay")}</button>
            <button type="button" className="btn" onClick={waiting.go}>{t("pending.signOut")}</button>
          </div>
        </Dialog>
      )}
    </>
  );
}
