import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { formatMoney } from "../../lib/format";
import { categoryLabel, displayName, type Category, type Product } from "../products/types";
import { ProductPicker } from "../promotions/ProductPicker";
import { storeLocalToIso } from "../reports/storeTime";
import type { LabelContent, LabelContents, LabelPage } from "./api";
import { priced, printShelfLabels } from "./ShelfLabelSheet";
import { sheetOf, SHEETS, type Sheet } from "./sheets";

/** The server's limit for one content or printed request. */
const MAX_ITEMS = 500;
const key = ["shelf-labels", "out-of-date"] as const;
const positions = (sheet: Sheet) => sheet.columns * sheet.rows;
/** The bound for "Start at label" until the server has named the store's sheet. */
const MOST_POSITIONS = Math.max(...Object.values(SHEETS).map(positions));

/**
 * Out-of-date shelf labels: pick, print, then mark as printed. Marking is a separate step so
 * that a print which failed leaves the labels on the list.
 */
export function ShelfLabelsPage() {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const qc = useQueryClient();
  const [day, setDay] = useState("");
  const [category, setCategory] = useState("");
  const [start, setStart] = useState("1");
  const [selected, setSelected] = useState<ReadonlyMap<string, string>>(new Map()); // id -> name
  const [added, setAdded] = useState<{ id: string; name: string }[]>([]);
  const [printed, setPrinted] = useState<LabelContent[] | null>(null);
  const [skipped, setSkipped] = useState<string[]>([]);
  const [printError, setPrintError] = useState(false);
  const [startBeyond, setStartBeyond] = useState<number | null>(null); // the sheet's positions

  // The chosen day's opening; with no day chosen the server picks the next one.
  const at = day ? storeLocalToIso(`${day}T${store.business_day_cutoff ?? "00:00"}`, store.timezone) : null;
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, i18n.language);

  const categories = useQuery({ queryKey: ["products", "categories"], queryFn: () => apiFetch<Category[]>("/api/categories") });
  const byId = new Map((categories.data ?? []).map((c) => [c.id, c]));

  const list = useInfiniteQuery({
    queryKey: [...key, at, category],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({
        ...(at ? { at } : {}),
        ...(category ? { category_id: category } : {}),
        ...(pageParam ? { cursor: pageParam } : {}),
      });
      return apiFetch<LabelPage>(`/api/shelf-labels/out-of-date${params.size ? `?${params}` : ""}`);
    },
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const sheet = list.data?.pages[0].sheet;
  const perSheet = sheet ? positions(sheetOf(sheet)) : MOST_POSITIONS;

  const content = useMutation({
    // `start` travels with the request: it is the value when Print was pressed.
    mutationFn: ({ ids }: { ids: string[]; start: number }) =>
      apiFetch<LabelContents>("/api/shelf-labels/content", { method: "POST", json: { product_ids: ids, ...(at ? { at } : {}) } }),
    onSuccess: ({ sheet, labels }, { start }) => {
      const printable = labels.filter(priced);
      setSkipped(labels.filter((l) => !priced(l)).map((l) => l.name));
      if (printable.length === 0) return;
      // The sheet may have changed since the list was loaded.
      const available = positions(sheetOf(sheet));
      if (start > available) {
        setStartBeyond(available);
        return;
      }
      try {
        printShelfLabels({ labels: printable, sheet, start, store });
        setPrinted(printable);
      } catch {
        setPrintError(true);
      }
    },
  });
  const mark = useMutation({
    mutationFn: (labels: LabelContent[]) =>
      apiFetch<{ count: number }>("/api/shelf-labels/printed", {
        method: "POST",
        json: { items: labels.map((l) => ({ product_id: l.product_id, content_hash: l.content_hash })) },
      }),
    onSuccess: (_, labels) => {
      const marked = new Set(labels.map((l) => l.product_id));
      setPrinted(null);
      setSelected((old) => new Map([...old].filter(([id]) => !marked.has(id))));
      setAdded((old) => old.filter((a) => !marked.has(a.id)));
      void qc.invalidateQueries({ queryKey: key });
    },
  });

  const startValid = /^[0-9]+$/.test(start) && Number(start) >= 1 && Number(start) <= perSheet;
  const tooMany = selected.size > MAX_ITEMS;

  function print() {
    setPrinted(null);
    setSkipped([]);
    setPrintError(false);
    setStartBeyond(null);
    mark.reset();
    content.mutate({ ids: [...selected.keys()], start: Number(start) });
  }

  function toggle(rows: { id: string; name: string }[], on: boolean) {
    setSelected((old) => {
      const next = new Map(old);
      for (const r of rows) {
        if (on) next.set(r.id, r.name);
        else next.delete(r.id);
      }
      return next;
    });
  }

  function add(product: Product) {
    const row = { id: product.id, name: displayName(product.name, store.default_locale) };
    setAdded((all) => (all.some((a) => a.id === row.id) ? all : [...all, row]));
    toggle([row], true);
  }

  const shownRows = items.map((l) => ({ id: l.product_id, name: l.name }));

  return (
    <section aria-labelledby="shelf-title">
      <h1 id="shelf-title">{t("labels.shelf.title")}</h1>
      <div className="toolbar">
        <Field label={t("labels.shelf.at")} hint={t("labels.shelf.atHint")}>
          {(p) => <input {...p} type="date" value={day} onChange={(e) => setDay(e.target.value)} />}
        </Field>
        <Field label={t("labels.shelf.category")}>
          {(p) => (
            <select {...p} value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="">{t("labels.shelf.allCategories")}</option>
              {categories.data?.map((c) => (
                <option key={c.id} value={c.id}>{categoryLabel(c, byId, i18n.language)}</option>
              ))}
            </select>
          )}
        </Field>
        <Field label={t("labels.shelf.start")} hint={t("labels.shelf.startHint", { max: perSheet })}
          error={startValid ? undefined : t("labels.shelf.startInvalid", { max: perSheet })}>
          {(p) => (
            <input {...p} dir="ltr" inputMode="numeric" value={start} disabled={content.isPending}
              onChange={(e) => setStart(e.target.value)} />
          )}
        </Field>
      </div>

      <ProductPicker label={t("labels.shelf.add")} onPick={add} />
      {added.length > 0 && (
        <ul className="chips" aria-label={t("labels.shelf.added")}>
          {added.map((a) => (
            <li key={a.id}>
              <label className="check">
                <input type="checkbox" checked={selected.has(a.id)} onChange={(e) => toggle([a], e.target.checked)} />
                <span dir="auto">{a.name}</span>
              </label>
            </li>
          ))}
        </ul>
      )}

      <div className="toolbar">
        <button type="button" className="btn btn--primary" onClick={print}
          disabled={selected.size === 0 || tooMany || !startValid || content.isPending || mark.isPending}>
          {t("labels.shelf.print", { count: selected.size })}
        </button>
        {selected.size > 0 && (
          <button type="button" className="btn btn--quiet" onClick={() => setSelected(new Map())}>{t("labels.shelf.clear")}</button>
        )}
        {printed && can("catalogue.edit") && (
          <button type="button" className="btn" disabled={mark.isPending} onClick={() => mark.mutate(printed)}>
            {t("labels.shelf.mark", { count: printed.length })}
          </button>
        )}
      </div>
      {printed && can("catalogue.edit") && <p className="form-note">{t("labels.shelf.markHint")}</p>}
      {tooMany && <p role="alert" className="form-error">{t("labels.shelf.tooMany", { max: MAX_ITEMS })}</p>}
      {skipped.length > 0 && <p role="alert" className="form-error">{t("labels.shelf.skipped", { names: skipped.join(", ") })}</p>}
      {startBeyond !== null && <p role="alert" className="form-error">{t("labels.shelf.startInvalid", { max: startBeyond })}</p>}
      {printError && <p role="alert" className="form-error">{t("labels.shelf.printFailed")}</p>}
      {content.isError && <p role="alert" className="form-error">{apiErrorText(content.error)}</p>}
      {mark.isError && <p role="alert" className="form-error">{apiErrorText(mark.error)}</p>}
      {mark.isSuccess && <p role="status" className="form-note">{t("labels.shelf.marked", { count: mark.data.count })}</p>}

      <h2>{t("labels.shelf.outOfDate")}</h2>
      {list.isError && <p role="alert" className="form-error">{apiErrorText(list.error)}</p>}
      {items.length > 0 && (
        <label className="check">
          <input type="checkbox" checked={shownRows.every((r) => selected.has(r.id))}
            onChange={(e) => toggle(shownRows, e.target.checked)} />
          {t("labels.shelf.selectAll")}
        </label>
      )}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th />
              <th>{t("labels.shelf.sku")}</th>
              <th>{t("labels.shelf.product")}</th>
              <th className="num">{t("labels.shelf.price")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((l) => (
              <tr key={l.product_id}>
                <td>
                  <input type="checkbox" aria-label={t("labels.shelf.select", { name: l.name })} checked={selected.has(l.product_id)}
                    onChange={(e) => toggle([{ id: l.product_id, name: l.name }], e.target.checked)} />
                </td>
                <td dir="ltr">{l.sku}</td>
                <td dir="auto">{l.name}</td>
                <td className="num">{l.price_minor === null ? "—" : money(l.price_minor)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {list.isPending && <p className="center-note" role="status">{t("app.loading")}</p>}
      {list.isSuccess && items.length === 0 && <p className="center-note">{t("labels.shelf.none")}</p>}
      {list.hasNextPage && (
        <p className="center-note">
          <button type="button" className="btn" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
            {t("app.loadMore")}
          </button>
        </p>
      )}
    </section>
  );
}
