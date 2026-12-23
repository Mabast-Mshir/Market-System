import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { amountExample, formatMoney } from "../../lib/format";
import { categoryLabel, displayName, type Category } from "../products/types";
import { draftOf, fieldError, KIND_FIELDS, toBody, type Draft, type FieldError, type FieldKey, type Target } from "./promotionForm";
import { ProductPicker } from "./ProductPicker";
import { PromotionPreview } from "./PromotionPreview";
import { promotionText } from "./promotionText";
import { KINDS, type Kind, type Promotion, type PromotionIn } from "./types";

const EXTRA_LOCALES = ["en", "ar"];

/** A promotion can be changed only until it starts; a running one can be ended. */
function PromotionForm({ promotion, onChanged }: { promotion: Promotion | null; onChanged: () => void }) {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const locale = store.default_locale;
  const [draft, setDraft] = useState(() => draftOf(promotion, store.timezone, store.currency_exponent, locale));
  const [problem, setProblem] = useState<(FieldError & { text: string }) | null>(null);
  const [saved, setSaved] = useState(false);
  const [confirming, setConfirming] = useState<"end" | "cancel" | null>(null);
  const editable = promotion === null || promotion.status === "upcoming";

  const categories = useQuery({ queryKey: ["products", "categories"], queryFn: () => apiFetch<Category[]>("/api/categories") });
  const byId = new Map((categories.data ?? []).map((c) => [c.id, c]));

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => {
    setProblem(null);
    setSaved(false);
    setDraft((d) => ({ ...d, [key]: value }));
  };
  const addTarget = (target: Target) => {
    if (!draft.targets.some((x) => x.id === target.id)) set("targets", [...draft.targets, target]);
  };

  const done = async (p: Promotion) => {
    onChanged();
    queryClient.setQueryData(["promotions", "one", p.id], p);
    await queryClient.invalidateQueries({ queryKey: ["promotions"] });
  };
  const failed = (e: unknown) => {
    setProblem({ field: null, code: "", text: apiErrorText(e) });
    void queryClient.invalidateQueries({ queryKey: ["promotions"] });
  };

  const save = useMutation({
    mutationFn: (json: PromotionIn) =>
      apiFetch<Promotion>(promotion ? `/api/promotions/${promotion.id}` : "/api/promotions", {
        method: promotion ? "PUT" : "POST",
        json,
      }),
    onSuccess: async (p) => {
      await done(p);
      if (promotion) setSaved(true);
      else navigate(`/promotions/${p.id}`, { replace: true });
    },
    onError: (e, body) => {
      if (!(e instanceof ApiError)) return failed(e);
      const found = fieldError(e, body, locale);
      if (found.field === null) return failed(e);
      setProblem({ ...found, text: apiErrorText(e) });
    },
  });
  const stop = useMutation({
    mutationFn: (action: "end" | "cancel") =>
      apiFetch<Promotion>(`/api/promotions/${promotion!.id}/${action}`, { method: "POST" }),
    onSuccess: done,
    onError: failed,
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    setSaved(false);
    const out = toBody(draft, store.timezone, store.currency_exponent, promotion);
    if ("error" in out) return setProblem({ ...out.error, text: t(`errors.${out.error.code}`) });
    setProblem(null);
    save.mutate(out.body);
  }

  const errorOf = (field: FieldKey) => (problem?.field === field ? problem.text : undefined);
  const fields = KIND_FIELDS[draft.kind];
  // An error for a field this kind does not show is still shown, under the form.
  const hidden =
    problem?.field != null &&
    ["x", "y", "percent", "amount", "price", "minSpend"].includes(problem.field) &&
    !(fields as readonly string[]).includes(problem.field);
  const moneyHint = t("promotions.editor.moneyHint", { example: amountExample(store.currency_exponent) });
  const zoneHint = t("promotions.editor.zoneHint", { zone: store.timezone });
  const locales = [...new Set([locale, ...EXTRA_LOCALES, ...Object.keys(draft.names)])];

  const text = (key: "x" | "y" | "percent" | "getPercent" | "amount" | "price" | "minSpend", field: FieldKey, label: string, hint?: string) => (
    <Field label={label} hint={hint} error={errorOf(field)}>
      {(p) => <input {...p} dir="ltr" inputMode="decimal" value={draft[key]} onChange={(e) => set(key, e.target.value)} />}
    </Field>
  );

  return (
    <>
      {promotion && (
        <p>
          <span className="badge">{t(`promotions.status.${promotion.status}`)}</span>{" "}
          <span dir="auto">
            {promotionText(promotion.summary, t, (m) => formatMoney(m, store.currency_exponent, store.currency_code, i18n.language))}
          </span>
        </p>
      )}
      <form onSubmit={submit} noValidate className="card section">
        {!editable && <p className="form-note">{t("promotions.editor.readOnly")}</p>}
        <fieldset disabled={!editable} className="plain">
          <fieldset className="plain">
            <legend>{t("promotions.editor.name")}</legend>
            {locales.map((loc) => (
              <Field key={loc} label={t("promotions.editor.nameIn", { locale: loc })} error={errorOf(`name:${loc}`)}>
                {(p) => (
                  <input
                    {...p}
                    dir="auto"
                    lang={loc}
                    required={loc === locale}
                    value={draft.names[loc] ?? ""}
                    onChange={(e) => set("names", { ...draft.names, [loc]: e.target.value })}
                  />
                )}
              </Field>
            ))}
          </fieldset>

          <Field label={t("promotions.editor.kind")}>
            {(p) => (
              <select
                {...p}
                value={draft.kind}
                onChange={(e) => {
                  set("kind", e.target.value as Kind);
                  set("stackable", false);
                }}
              >
                {KINDS.map((k) => (
                  <option key={k} value={k}>{t(`promotions.kind.${k}`)}</option>
                ))}
              </select>
            )}
          </Field>

          {draft.kind === "basket_threshold" && (
            <>
              {text("minSpend", "minSpend", t("promotions.editor.minSpend"), moneyHint)}
              <p className="form-note">{t("promotions.editor.oneOf")}</p>
            </>
          )}
          {fields.includes("x") && text("x", "x", t("promotions.editor.x"))}
          {fields.includes("y") && text("y", "y", t("promotions.editor.y"))}
          {draft.kind === "buy_x_get_y" && text("getPercent", "percent", t("promotions.editor.percent"), t("promotions.editor.freeHint"))}
          {draft.kind !== "buy_x_get_y" && fields.includes("percent") && text("percent", "percent", t("promotions.editor.percent"))}
          {fields.includes("amount") && text("amount", "amount", t("promotions.editor.amount"), moneyHint)}
          {fields.includes("price") && text("price", "price", t("promotions.editor.price"), moneyHint)}

          {draft.kind !== "basket_threshold" && (
            <fieldset className="plain">
              <legend>{t("promotions.editor.targets")}</legend>
              <ul className="chips">
                {draft.targets.map((target) => (
                  <li key={target.id}>
                    <span dir="auto">{target.label}</span>
                    <span className="badge">{t(`promotions.editor.${target.type}`)}</span>
                    <button
                      type="button"
                      className="btn btn--quiet"
                      aria-label={t("promotions.remove", { name: target.label })}
                      onClick={() => set("targets", draft.targets.filter((x) => x.id !== target.id))}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
              {errorOf("targets") && <p role="alert" className="field__error">{errorOf("targets")}</p>}
              <ProductPicker
                label={t("promotions.editor.addProduct")}
                onPick={(product) =>
                  addTarget({ type: "product", id: product.id, label: displayName(product.name, locale) })
                }
              />
              <Field label={t("promotions.editor.addCategory")}>
                {(p) => (
                  <select
                    {...p}
                    value=""
                    onChange={(e) => {
                      const c = byId.get(e.target.value);
                      if (c) addTarget({ type: "category", id: c.id, label: categoryLabel(c, byId, locale) });
                    }}
                  >
                    <option value="">{t("promotions.editor.chooseCategory")}</option>
                    {(categories.data ?? []).map((c) => (
                      <option key={c.id} value={c.id}>{categoryLabel(c, byId, locale)}</option>
                    ))}
                  </select>
                )}
              </Field>
            </fieldset>
          )}

          <Field label={t("promotions.editor.starts")} hint={`${t("promotions.editor.startsHint")} ${zoneHint}`} error={errorOf("starts")}>
            {(p) => <input {...p} type="datetime-local" value={draft.starts} onChange={(e) => set("starts", e.target.value)} />}
          </Field>
          <Field label={t("promotions.editor.ends")} hint={zoneHint} error={errorOf("ends")}>
            {(p) => <input {...p} type="datetime-local" value={draft.ends} onChange={(e) => set("ends", e.target.value)} />}
          </Field>
          <Field label={t("promotions.editor.priority")} hint={t("promotions.editor.priorityHint")} error={errorOf("priority")}>
            {(p) => <input {...p} dir="ltr" inputMode="numeric" value={draft.priority} onChange={(e) => set("priority", e.target.value)} />}
          </Field>
          <label className="check">
            <input
              type="checkbox"
              checked={draft.stackable}
              disabled={draft.kind !== "percent_off"}
              onChange={(e) => set("stackable", e.target.checked)}
            />
            {t("promotions.editor.stackable")}
          </label>
          {errorOf("stackable") && <p role="alert" className="field__error">{errorOf("stackable")}</p>}
          <label className="check">
            <input type="checkbox" checked={draft.membersOnly} onChange={(e) => set("membersOnly", e.target.checked)} />
            {t("promotions.membersOnly")}
          </label>
        </fieldset>

        {problem && (problem.field === null || hidden) && <p role="alert" className="form-error">{problem.text}</p>}
        {saved && <p role="status">{t("promotions.editor.saved")}</p>}
        {editable && (
          <button type="submit" className="btn btn--primary" disabled={save.isPending}>
            {t(promotion ? "promotions.editor.save" : "promotions.editor.create")}
          </button>
        )}{" "}
        {promotion?.status === "upcoming" && (
          <button type="button" className="btn" disabled={stop.isPending} onClick={() => setConfirming("cancel")}>
            {t("promotions.editor.cancel")}
          </button>
        )}
        {promotion?.status === "active" && (
          <button type="button" className="btn" disabled={stop.isPending} onClick={() => setConfirming("end")}>
            {t("promotions.editor.end")}
          </button>
        )}
      </form>
      {confirming && (
        <ConfirmDialog
          title={t(`promotions.editor.${confirming}`)}
          message={t(`promotions.editor.${confirming}Confirm`)}
          confirm={t(`promotions.editor.${confirming}`)}
          onConfirm={() => stop.mutate(confirming)}
          onClose={() => setConfirming(null)}
        />
      )}
    </>
  );
}

export function PromotionEditor() {
  const { t } = useTranslation();
  const { id } = useParams();
  const [revision, setRevision] = useState(0);
  const changed = () => setRevision((n) => n + 1);
  const query = useQuery({
    queryKey: ["promotions", "one", id],
    enabled: id !== undefined,
    queryFn: () => apiFetch<Promotion>(`/api/promotions/${id}`),
  });
  return (
    <section>
      <p><Link to="/promotions">{t("promotions.editor.backToList")}</Link></p>
      <h1>{t(id ? "promotions.editor.title" : "promotions.new")}</h1>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {id === undefined ? (
        <PromotionForm key="new" promotion={null} onChanged={changed} />
      ) : query.data ? (
        <PromotionForm key={query.data.id} promotion={query.data} onChanged={changed} />
      ) : (
        !query.isError && <p className="center-note" role="status">{t("app.loading")}</p>
      )}
      {/* Outside the form's key, so the trial basket survives a save, also the first one. */}
      <PromotionPreview
        at={query.data?.status === "upcoming" ? query.data.starts_at : undefined}
        revision={revision}
      />
    </section>
  );
}
