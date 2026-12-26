import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { StackTable } from "../../components/StackTable";
import { formatUnitCost } from "../../lib/cost";
import { apiErrorText } from "../../lib/errors";
import { displayQuantity } from "./display";
import { AdjustmentForm } from "./AdjustmentForm";
import { WASTE } from "./expiry";
import type { Balance, Movement, MovementPage } from "./types";
import type { WasteProduct } from "./WastePage";

export function MovementsDrawer({ product, onClose }: { product: Balance; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const costs = can("costs.view");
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
  const time = new Intl.DateTimeFormat(lang, { dateStyle: "short", timeStyle: "short", timeZone: store.timezone });

  const perUnit = (price: string) => (product.unit_type === "weight" ? t("labels.print.perKg", { price }) : price);
  /** A correction by a count, by hand, or one that takes a count's back, are told apart. */
  function typeOf(m: Movement): string {
    if (m.offsets_count) return t("stock.countTakenBack");
    if (m.reference_type === "stock_count") return t("stock.byCount");
    if (m.movement_type === "receipt_correction" && m.reference_type === "supplier_return") return t("stock.returnTakenBack");
    return t(`stock.type.${m.movement_type}`, { defaultValue: m.movement_type });
  }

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
      {can("stock.record_waste") && (
        <p>
          <Link className="btn" to={WASTE} state={{ product: { id: product.product_id, sku: product.sku, name: { [store.default_locale]: product.name }, unit_type: product.unit_type } satisfies WasteProduct }}>
            {t("stock.toWaste")}
          </Link>
        </p>
      )}
      <AdjustmentForm product={product} />
      <h3>{t("stock.drawer.title")}</h3>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {items.length > 0 && (
        <StackTable
          columns={[
            { label: t("stock.drawer.col.type") },
            { label: t("stock.drawer.col.delta"), num: true },
            ...(costs ? [{ label: t("stock.drawer.col.cost"), num: true }] : []),
            { label: t("stock.drawer.col.reason") },
            { label: t("stock.drawer.col.user") },
            { label: t("stock.drawer.col.time") },
          ]}
          rows={items.map((m) => ({
            key: m.id,
            cells: [
              typeOf(m),
              m.quantity_delta === null ? t("stock.beingCounted") : (
                <span dir="ltr" className={m.quantity_delta < 0 ? "qty--negative" : undefined}>
                  {(m.quantity_delta > 0 ? "+" : "") + displayQuantity(m.quantity_delta, product.unit_type, lang)}
                </span>
              ),
              ...(costs ? [m.unit_cost_micro === null ? null : perUnit(formatUnitCost(m.unit_cost_micro, product.unit_type, store, lang))] : []),
              m.reason === null ? null : <span dir="auto">{m.reason}</span>,
              m.created_by_username === null ? null : <span dir="auto">{m.created_by_username}</span>,
              <bdi>{time.format(new Date(m.occurred_at))}</bdi>,
            ],
          }))}
        />
      )}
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
