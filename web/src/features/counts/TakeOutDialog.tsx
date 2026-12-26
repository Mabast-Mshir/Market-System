import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../../lib/outcome";
import type { LineProduct } from "../../lib/pendingLines";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { usePendingEntries } from "../../lib/usePending";
import { ALWAYS, READ_MS } from "../goods-in/receiptData";
import { useWords } from "../goods-in/words";
import { askOfProduct, refreshCount, refreshEntries, URL } from "./countData";

/** A product that was scanned by mistake leaves the count, with everything counted of it. */
export function TakeOutDialog({ countId, product, onDone, onClose }: {
  countId: string;
  product: Pick<LineProduct, "id" | "name">;
  onDone: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const words = useWords();
  const client = useQueryClient();
  const { queue, lines, checks } = usePendingEntries(countId);
  const name = words.name(product);
  const mine = lines.filter((l) => l.product.id === product.id);
  const take = useMutation({
    ...ALWAYS,
    mutationFn: async () => {
      const there = await askOfProduct(client, countId, product.id);
      // Also those on their way: named here, they are refused when they arrive.
      const ids = new Set([...there.map((e) => e.id), ...mine.flatMap((l) => [l.id, ...(l.values.replaces ?? [])])]);
      await apiFetch<undefined>(`${URL}/${countId}/take-out`, { method: "POST", json: { product_id: product.id, entry_ids: [...ids] }, signal: timeoutSignal(READ_MS) });
      return ids;
    },
    onSuccess: (ids) => {
      for (const line of mine) queue.discard(line.id);
      for (const check of checks) if (ids.has(check.lineId)) queue.dropChecks(check.lineId);
      void refreshCount(client, countId);
      void refreshEntries(client, countId);
      onDone();
    },
  });
  const { error, isPending } = take;
  const again = error instanceof ApiError && error.code === "entries_changed";
  return (
    <Dialog title={t("counts.takeOutTitle", { name })} onClose={() => !isPending && onClose()}>
      <p>{t("counts.takeOutText")}</p>
      {error && !isPending && (
        <p role="alert" className="form-error">{isUnknownOutcome(error) ? t("counts.takeOutMaybe") : again ? t("counts.takeOutAgain") : apiErrorText(error)}</p>
      )}
      <div className="toolbar">
        <button type="button" className="btn btn--primary" disabled={isPending} onClick={() => take.mutate()}>{t(isPending ? "counts.takingOut" : "counts.takeOut")}</button>
        <button type="button" className="btn" data-autofocus disabled={isPending} onClick={onClose}>{t("app.back")}</button>
      </div>
    </Dialog>
  );
}
