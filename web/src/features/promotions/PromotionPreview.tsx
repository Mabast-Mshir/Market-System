import { useMutation } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { formatMoney, formatQuantity } from "../../lib/format";
import { displayName, type Product } from "../products/types";
import { parseQuantity } from "../stock/quantity";
import { ProductPicker } from "./ProductPicker";
import type { Preview } from "./types";

type Line = { product: Product; quantity: string };
type Body = { lines: { product_id: string; quantity: number }[]; is_member: boolean; at?: string };

/**
 * Prices a trial basket with the saved promotions (POST /api/promotions/preview), at the
 * moment `at` or now. Nothing is written. A new `revision` (the saved promotions changed)
 * drops the result and keeps the basket.
 */
export function PromotionPreview({ at, revision = 0 }: { at?: string; revision?: number }) {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const [lines, setLines] = useState<Line[]>([]);
  const [member, setMember] = useState(false);
  const [bad, setBad] = useState<string | null>(null);
  const preview = useMutation({
    mutationFn: (json: Body) => apiFetch<Preview>("/api/promotions/preview", { method: "POST", json }),
  });
  const { reset } = preview;
  useEffect(() => reset(), [revision, reset]);
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, i18n.language);

  // A result on screen always belongs to the basket on screen.
  function change(next: Line[]) {
    setLines(next);
    setBad(null);
    preview.reset();
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const out: Body["lines"] = [];
    for (const { product, quantity } of lines) {
      const parsed = parseQuantity(quantity, product.unit_type, "received"); // positive only
      if (!parsed.ok) return setBad(product.id);
      out.push({ product_id: product.id, quantity: parsed.delta });
    }
    setBad(null);
    preview.mutate({ lines: out, is_member: member, ...(at ? { at } : {}) });
  }

  const result = preview.data;
  return (
    <section className="card section" aria-labelledby="preview-title">
      <h2 id="preview-title">{t("promotions.preview.title")}</h2>
      <p className="form-note">{t("promotions.preview.note")}</p>
      <ProductPicker
        label={t("promotions.preview.add")}
        onPick={(product) => {
          if (!lines.some((l) => l.product.id === product.id)) change([...lines, { product, quantity: "1" }]);
        }}
      />
      <form onSubmit={submit} noValidate>
        {lines.map((line, i) => {
          const name = displayName(line.product.name, i18n.language);
          return (
            <div className="toolbar" key={line.product.id}>
              <Field
                label={t("promotions.preview.quantityOf", { name })}
                hint={line.product.unit_type === "weight" ? t("promotions.preview.kg") : undefined}
                error={bad === line.product.id ? t("promotions.preview.badQuantity") : undefined}
              >
                {(p) => (
                  <input
                    {...p}
                    dir="ltr"
                    inputMode="decimal"
                    value={line.quantity}
                    onChange={(e) => change(lines.map((l, j) => (j === i ? { ...l, quantity: e.target.value } : l)))}
                  />
                )}
              </Field>
              <button type="button" className="btn" onClick={() => change(lines.filter((_, j) => j !== i))}>
                {t("promotions.remove", { name })}
              </button>
            </div>
          );
        })}
        <label className="check">
          <input
            type="checkbox"
            checked={member}
            onChange={(e) => {
              setMember(e.target.checked);
              preview.reset();
            }}
          />
          {t("promotions.preview.member")}
        </label>
        <button type="submit" className="btn" disabled={lines.length === 0 || preview.isPending}>
          {t("promotions.preview.calculate")}
        </button>
      </form>
      {preview.isError && <p role="alert" className="form-error">{apiErrorText(preview.error)}</p>}
      {result && (
        <div aria-live="polite">
          <div className="table-scroll">
            <table className="table">
              <thead>
                <tr>
                  <th>{t("promotions.preview.product")}</th>
                  <th className="num">{t("promotions.preview.quantity")}</th>
                  <th className="num">{t("promotions.preview.amount")}</th>
                  <th className="num">{t("promotions.preview.discount")}</th>
                  <th className="num">{t("promotions.preview.net")}</th>
                </tr>
              </thead>
              <tbody>
                {result.lines.map((l) => (
                  <tr key={l.position}>
                    <td dir="auto">{displayName(l.name, i18n.language)}</td>
                    <td className="num">
                      {formatQuantity(l.unit_type === "weight" ? l.quantity / 1000 : l.quantity, l.unit_type, i18n.language)}
                    </td>
                    <td className="num">{money(l.amount_minor)}</td>
                    <td className="num">{money(l.discount_minor)}</td>
                    <td className="num">{money(l.net_minor)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {result.applied.length === 0 ? (
            <p>{t("promotions.preview.none")}</p>
          ) : (
            <ul>
              {result.applied.map((a) => (
                <li key={a.promotion_id}>
                  <span dir="auto">{displayName(a.name, i18n.language)}</span>: <bdi dir="ltr">{money(a.saving_minor)}</bdi>
                </li>
              ))}
            </ul>
          )}
          <dl className="counts">
            <div><dt>{t("promotions.preview.subtotal")}</dt><dd>{money(result.subtotal_minor)}</dd></div>
            <div><dt>{t("promotions.preview.savings")}</dt><dd>{money(result.discount_minor)}</dd></div>
            <div><dt>{t("promotions.preview.tax")}</dt><dd>{money(result.tax_minor)}</dd></div>
            <div><dt>{t("promotions.preview.total")}</dt><dd>{money(result.total_minor)}</dd></div>
          </dl>
        </div>
      )}
    </section>
  );
}
