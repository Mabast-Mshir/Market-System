import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../../lib/outcome";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { ALWAYS, READ_MS } from "../goods-in/receiptData";
import { countKey, LIST, URL } from "./countData";
import type { Count } from "./types";

/** Opens a count that is being reviewed for counting again. */
export function Reopen({ id, primary = false }: { id: string; primary?: boolean }) {
  const { t } = useTranslation();
  const client = useQueryClient();
  const reopen = useMutation({
    ...ALWAYS,
    mutationFn: () => apiFetch<Count>(`${URL}/${id}/reopen`, { method: "POST", signal: timeoutSignal(READ_MS) }),
    onSuccess: (now) => {
      client.setQueryData(countKey(id), now);
      void client.invalidateQueries({ queryKey: LIST });
    },
    onError: () => void client.invalidateQueries({ queryKey: countKey(id) }),
  });
  return (
    <>
      <button type="button" className={primary ? "btn btn--primary" : "btn"} disabled={reopen.isPending} onClick={() => reopen.mutate()}>{t("counts.reopen")}</button>
      {reopen.isError && !reopen.isPending && <p role="alert" className="form-error">{isUnknownOutcome(reopen.error) ? t("counts.noAnswer") : apiErrorText(reopen.error)}</p>}
    </>
  );
}

/** Gives the whole count up, until posting begins. */
export function useCancel(id: string) {
  const client = useQueryClient();
  return useMutation({
    ...ALWAYS,
    mutationFn: () => apiFetch<Count>(`${URL}/${id}/cancel`, { method: "POST", signal: timeoutSignal(READ_MS) }),
    onSuccess: (now) => {
      client.setQueryData(countKey(id), now);
      void client.invalidateQueries({ queryKey: LIST });
    },
    onError: () => void client.invalidateQueries({ queryKey: countKey(id) }),
  });
}
