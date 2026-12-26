import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { isUnknownOutcome } from "../../lib/outcome";
import { useFormKeys } from "../../lib/requestKeys";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { useMounted } from "../../lib/useMounted";
import { ALWAYS, READ_MS, WRITE_MS } from "../goods-in/receiptData";
import { categoryLabel, type Category } from "../products/types";
import { sendKeyed } from "../purchasing/orderKeys";
import { COUNTS } from "../stock/StockPage";
import { countKey, LIST, URL } from "./countData";
import { countKeys } from "./countKeys";
import type { Count, Scope } from "./types";

const SCOPES: readonly Scope[] = ["all", "category", "negative", "scanned"];
type Body = { scope: Scope; category_id?: string };

/** What to count. The stock page can choose for the user: `?scope=negative`. */
export function NewCountPage() {
  const { t } = useTranslation();
  const { me, can } = useAuth();
  const store = me!.store;
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const mounted = useMounted();
  const keys = useFormKeys(countKeys);
  const [params] = useSearchParams();
  const categories = can("catalogue.view");
  const scopes = SCOPES.filter((s) => s !== "category" || categories);
  const [scope, setScope] = useState<Scope | null>(scopes.find((s) => s === params.get("scope")) ?? null);
  const [category, setCategory] = useState("");
  const tree = useQuery({
    queryKey: ["products", "categories"],
    queryFn: () => apiFetch<Category[]>("/api/categories", { signal: timeoutSignal(READ_MS) }),
    enabled: categories && scope === "category",
    ...ALWAYS,
  });
  const byId = new Map((tree.data ?? []).map((c) => [c.id, c]));

  const start = useMutation({
    ...ALWAYS,
    // The count's own id is the key: a second try after a lost answer finds the first one.
    mutationFn: (body: Body) =>
      sendKeyed(keys, JSON.stringify([store.id, body]), (id) => apiFetch<Count>(`${URL}/${id}`, { method: "PUT", json: body, signal: timeoutSignal(WRITE_MS) })),
    onSuccess: (count) => {
      void queryClient.invalidateQueries({ queryKey: LIST });
      if (!mounted.current) return;
      queryClient.setQueryData(countKey(count.id), count);
      void navigate(`${COUNTS}/${count.id}`, { replace: true });
    },
  });
  /** Nobody knows whether it was started: only the same one can be tried until there is an answer. */
  const unsure = start.isError && isUnknownOutcome(start.error);
  const body: Body | null = scope === null || (scope === "category" && category === "") ? null : { scope, ...(scope === "category" ? { category_id: category } : {}) };

  return (
    <section aria-labelledby="new-count" className="receive">
      <p><Link to={COUNTS} className="row-link">{t("counts.back")}</Link></p>
      <h1 id="new-count">{t("counts.newTitle")}</h1>
      <p className="banner">{t("counts.tip")}</p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (body) start.mutate(unsure ? start.variables! : body);
        }}
      >
        <fieldset className="plain choice choice--list" disabled={unsure || start.isPending}>
          <legend>{t("counts.what")}</legend>
          {scopes.map((s) => (
            <label key={s} className="choice__option">
              <input type="radio" name="scope" checked={scope === s} onChange={() => setScope(s)} />
              <span><strong>{t(`counts.scopes.${s}`)}</strong><small className="line-note">{t(`counts.scopeHints.${s}`)}</small></span>
            </label>
          ))}
          {scope === "category" && (
            <Field label={t("labels.shelf.category")} error={tree.isError ? apiErrorText(tree.error) : undefined}>
              {(p) => (
                <select {...p} value={category} onChange={(e) => setCategory(e.target.value)}>
                  <option value="">{t("counts.chooseCategory")}</option>
                  {tree.data?.map((c) => <option key={c.id} value={c.id}>{categoryLabel(c, byId, store.default_locale)}</option>)}
                </select>
              )}
            </Field>
          )}
        </fieldset>
        {start.isError && !start.isPending && <p role="alert" className="form-error">{unsure ? t("counts.startMaybe") : apiErrorText(start.error)}</p>}
        <button type="submit" className="btn btn--primary btn--tall" disabled={body === null || start.isPending}>
          {t(start.isPending ? "counts.starting" : unsure ? "orders.tryAgain" : "counts.start")}
        </button>
      </form>
    </section>
  );
}
