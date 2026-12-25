import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { apiErrorText } from "../../lib/errors";
import { displayQuantity } from "./display";
import { AdjustmentForm } from "./AdjustmentForm";
import type { Balance, MovementPage } from "./types";

export function MovementsDrawer({ product, onClose }: { product: Balance; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const { me } = useAuth();
  const lang = i18n.resolvedLanguage ?? "en";
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => closeRef.current?.focus(), []);

  const query = useInfiniteQuery({
    queryKey: ["stock", "movements", product.product_id],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ limit: "50" });
      if (pageParam) params.set("cursor", pageParam);
      return apiFetch<MovementPage>(`/api/stock/${product.product_id}/movements?${params}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = query.data?.pages.flatMap((p) => p.items) ?? [];
  const time = new Intl.DateTimeFormat(lang, { dateStyle: "short", timeStyle: "short", timeZone: me?.store.timezone });

  return (
    <aside
      role="region"
      aria-labelledby="movements-title"
      className="drawer"
      onKeyDown={(e) => e.key === "Escape" && onClose()}
    >
      <div className="toolbar">
        <h2 id="movements-title">
          <span dir="ltr">{product.sku}</span> <span dir="auto">{product.name}</span>
        </h2>
        <button ref={closeRef} type="button" className="btn" onClick={onClose}>{t("stock.drawer.close")}</button>
      </div>
      <AdjustmentForm product={product} />
      <h3>{t("stock.drawer.title")}</h3>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      <table className="table">
        <thead>
          <tr>
            <th>{t("stock.drawer.col.type")}</th>
            <th className="num">{t("stock.drawer.col.delta")}</th>
            <th>{t("stock.drawer.col.reason")}</th>
            <th>{t("stock.drawer.col.user")}</th>
            <th>{t("stock.drawer.col.time")}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((m) => (
            <tr key={m.id}>
              <td>{t(`stock.type.${m.movement_type}`, { defaultValue: m.movement_type })}</td>
              {m.quantity_delta === null ? (
                <td className="num">{t("stock.beingCounted")}</td>
              ) : (
                <td className={`num${m.quantity_delta < 0 ? " qty--negative" : ""}`} dir="ltr">
                  {(m.quantity_delta > 0 ? "+" : "") + displayQuantity(m.quantity_delta, product.unit_type, lang)}
                </td>
              )}
              <td dir="auto">{m.reason ?? "—"}</td>
              <td dir="auto">{m.created_by_username ?? "—"}</td>
              <td dir="ltr">{time.format(new Date(m.occurred_at))}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {query.isPending && <p className="center-note" role="status">{t("stock.loading")}</p>}
      {query.isSuccess && items.length === 0 && <p className="center-note">{t("stock.drawer.empty")}</p>}
      {query.hasNextPage && (
        <p className="center-note">
          <button type="button" className="btn" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
            {t("stock.loadMore")}
          </button>
        </p>
      )}
    </aside>
  );
}
