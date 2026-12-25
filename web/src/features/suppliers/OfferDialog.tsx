import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { StackTable } from "../../components/StackTable";
import { formatUnitCost, unitCostMicro } from "../../lib/cost";
import { apiErrorText } from "../../lib/errors";
import { useFocusInvalid } from "../../lib/focus";
import { amountExample, formatMajor, formatMoney, parseMoney } from "../../lib/format";
import { displayName, type Product } from "../products/types";
import { displayQuantity } from "../stock/display";
import { baseUnitsText, parseBaseUnits, toAscii } from "../stock/quantity";
import type { Offer, OfferIn, Supplier } from "./types";

const MAX_PACK_SIZE = 1_000_000;
const MAX_PACK_COST_MINOR = 10 ** 12;

/** Why a case barcode was refused, as the 409's details tell it; undefined for another error. */
function caseProblem(e: unknown): string | undefined {
  if (!(e instanceof ApiError)) return undefined;
  if (e.code === "invalid_barcode") return "errors.invalid_barcode";
  if (e.code !== "code_in_use") return undefined;
  const { kind, reason } = (e.details ?? {}) as { kind?: string; reason?: string };
  if (kind === "case" && reason === "product") return "suppliers.offer.caseOfOther";
  if (kind === "case" && reason === "pack_size") return "errors.case_pack_size";
  if (kind === "product") return "suppliers.offer.caseIsProduct";
  return "errors.code_in_use";
}

/** The supplier's product as it is now, if someone changed it since it was read (409). */
function changedTo(e: unknown): { current: Offer | null } | null {
  return e instanceof ApiError && e.code === "offer_changed" ? (e.details as { current: Offer | null }) : null;
}

/** Whether the stored row holds all that was sent: then it is saved, by an attempt whose answer
 *  was lost or by someone else. */
const holds = (stored: Offer, sent: OfferIn) =>
  stored.pack_size === sent.pack_size &&
  stored.supplier_sku === sent.supplier_sku &&
  stored.case_barcode === sent.case_barcode &&
  (sent.pack_cost_minor === undefined || stored.pack_cost_minor === sent.pack_cost_minor) &&
  (sent.is_preferred === undefined || stored.is_preferred === sent.is_preferred);

type Difference = { field: string; stored: string; mine: string };

/** What someone else stored meanwhile beside what the user typed; the user decides. */
function Changed({ removed, differences, busy, onUseStored, onSaveMine, onClose }: {
  removed: boolean;
  differences: Difference[];
  busy: boolean;
  onUseStored: () => void;
  onSaveMine: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const note = useRef<HTMLParagraphElement>(null);
  useEffect(() => note.current?.focus(), []);
  return (
    <>
      <p ref={note} role="alert" tabIndex={-1} className="form-error">
        {t(removed ? "suppliers.offer.removedNote" : "suppliers.offer.changedNote")}
      </p>
      {!removed && (
        <StackTable
          columns={[
            { label: t("suppliers.offer.field") },
            { label: t("suppliers.offer.stored") },
            { label: t("suppliers.offer.mine") },
          ]}
          rows={differences.map((d) => ({
            key: d.field,
            cells: [<strong>{d.field}</strong>, <bdi>{d.stored}</bdi>, <bdi>{d.mine}</bdi>],
          }))}
        />
      )}
      <div className="toolbar">
        {!removed && (
          <button type="button" className="btn btn--primary" disabled={busy} onClick={onUseStored}>{t("suppliers.offer.useStored")}</button>
        )}
        <button type="button" className="btn" disabled={busy} onClick={onSaveMine}>
          {t(removed ? "suppliers.offer.addAgain" : "suppliers.offer.saveMine")}
        </button>
        <button type="button" className="btn" onClick={onClose}>{t("app.back")}</button>
      </div>
    </>
  );
}

/** Adds a product to a supplier, or edits how that supplier sells it (`offer`). */
export function OfferDialog({ supplier, product, offer, onClose }: {
  supplier: Pick<Supplier, "id" | "name" | "active">;
  product: Pick<Product, "id" | "sku" | "name" | "unit_type">;
  offer: Offer | null;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { me, can } = useAuth();
  const queryClient = useQueryClient();
  const store = me!.store;
  const unit = product.unit_type;
  const lang = i18n.resolvedLanguage ?? "en";
  const costs = can("costs.view");
  // The server refuses a new pack size where a cost is known, and only costs.view tells where.
  const mayResize = (row: Offer | null) => row === null || costs;

  /** The stored row this edit is for (null: there is none), as last read. */
  const [base, setBase] = useState(offer);
  const [conflict, setConflict] = useState<{ current: Offer | null } | null>(null);
  const met = useRef(false); // a conflict: the page behind shows old values
  function costText(row: Offer | null): string {
    const minor = row?.pack_cost_minor ?? null;
    return minor === null ? "" : formatMajor(minor, store.currency_exponent);
  }
  const [pack, setPack] = useState(offer ? baseUnitsText(offer.pack_size, unit) : "");
  const [cost, setCost] = useState(costText(offer));
  const [sku, setSku] = useState(offer?.supplier_sku ?? "");
  const [caseCode, setCaseCode] = useState(offer?.case_barcode ?? "");
  const [preferred, setPreferred] = useState(offer?.is_preferred ?? false);
  const [invalid, setInvalid] = useState<{ field: "pack" | "cost" } | null>(null);
  const form = useRef<HTMLFormElement>(null);

  const units = parseBaseUnits(pack, unit);
  const packSize = units !== null && units >= 1 && units <= MAX_PACK_SIZE ? units : null;
  const typed = cost.trim() === "" ? null : parseMoney(toAscii(cost), store.currency_exponent);
  const packCost = typed !== null && typed <= MAX_PACK_COST_MINOR ? typed : null;

  const refresh = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ["suppliers"] }),
      queryClient.invalidateQueries({ queryKey: ["products"] }),
    ]);
  function close() {
    if (met.current) void refresh();
    onClose();
  }

  const save = useMutation({
    mutationFn: async (body: OfferIn): Promise<{ current: Offer | null } | null> => {
      try {
        await apiFetch<Offer>(`/api/suppliers/${supplier.id}/products/${product.id}`, { method: "PUT", json: body });
      } catch (e) {
        const changed = changedTo(e);
        if (changed === null) throw e;
        if (changed.current === null || !holds(changed.current, body)) return changed;
      }
      return null;
    },
    onSuccess: async (changed) => {
      setConflict(changed);
      if (changed) {
        met.current = true;
        return;
      }
      await refresh();
      onClose();
    },
    onError: () => setConflict(null),
  });
  const refusedCase = caseProblem(save.error);
  useFocusInvalid(form, invalid ?? save.error);

  /** What to send to turn `from` into what the form says. */
  function bodyFrom(from: Offer | null, size: number): OfferIn {
    const body: OfferIn = {
      supplier_sku: sku.trim() || null,
      pack_size: mayResize(from) ? size : from!.pack_size,
      case_barcode: caseCode.trim() || null,
      expected_updated_at: from?.updated_at ?? null,
    };
    if (costs && packCost !== (from?.pack_cost_minor ?? null)) body.pack_cost_minor = packCost;
    if (preferred !== (from?.is_preferred ?? false)) body.is_preferred = preferred;
    return body;
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (save.isPending) return;
    if (packSize === null) return setInvalid({ field: "pack" });
    if (costs && cost.trim() !== "" && packCost === null) return setInvalid({ field: "cost" });
    setInvalid(null);
    save.mutate(bodyFrom(base, packSize));
  }

  // Both leave the form as it is or fill it anew, now for the row as it is stored.
  function saveMine({ current }: { current: Offer | null }) {
    setBase(current);
    save.mutate(bodyFrom(current, packSize!)); // it was sent before, so it is valid
  }
  function useStored(current: Offer) {
    setBase(current);
    setPack(baseUnitsText(current.pack_size, unit));
    setCost(costText(current));
    setSku(current.supplier_sku ?? "");
    setCaseCode(current.case_barcode ?? "");
    setPreferred(current.is_preferred);
    save.reset();
    setConflict(null);
  }
  // The buttons of the choice are gone: on to the form.
  const chosen = met.current && conflict === null;
  useEffect(() => {
    if (chosen) form.current?.querySelector<HTMLElement>('[aria-invalid="true"], input')?.focus();
  }, [chosen]);

  function differences(current: Offer): Difference[] {
    const money = (minor: number | null) =>
      minor === null ? "—" : formatMoney(minor, store.currency_exponent, store.currency_code, lang);
    const size = (n: number) => displayQuantity(n, unit, lang);
    const yes = (on: boolean) => t(on ? "supply.yes" : "supply.no");
    const rows: [string, string, string][] = [
      ["supplierSku", current.supplier_sku ?? "—", sku.trim() || "—"],
      ["caseBarcode", current.case_barcode ?? "—", caseCode.trim() || "—"],
      ["preferred", yes(current.is_preferred), yes(preferred)],
    ];
    if (costs) rows.unshift(["packCost", money(current.pack_cost_minor), money(packCost)]);
    if (mayResize(current)) rows.unshift(["packSize", size(current.pack_size), size(packSize!)]);
    return rows
      .filter(([, stored, mine]) => stored !== mine)
      .map(([field, stored, mine]) => ({ field: t(`suppliers.offer.${field}`), stored, mine }));
  }

  return (
    <Dialog title={t(base ? "suppliers.offer.editTitle" : "suppliers.offer.addTitle")} onClose={close}>
      <p>
        <bdi>{displayName(product.name, store.default_locale)}</bdi> · <span dir="ltr">{product.sku}</span>
        <br />
        <bdi>{supplier.name}</bdi>
      </p>
      {conflict && (
        <Changed
          key={conflict.current?.updated_at ?? "removed"}
          removed={conflict.current === null}
          differences={conflict.current ? differences(conflict.current) : []}
          busy={save.isPending}
          onUseStored={() => conflict.current && useStored(conflict.current)}
          onSaveMine={() => saveMine(conflict)}
          onClose={close}
        />
      )}
      {!conflict && (
        <form ref={form} onSubmit={submit} noValidate>
          {mayResize(base) ? (
            <Field
              label={t(`suppliers.offer.packLabel.${unit}`)}
              hint={t(`suppliers.offer.packHint.${unit}`)}
              invalid={invalid?.field === "pack"}
            >
              {(p) => (
                <input {...p} dir="ltr" inputMode={unit === "weight" ? "decimal" : "numeric"} autoComplete="off" value={pack} onChange={(e) => setPack(e.target.value)} />
              )}
            </Field>
          ) : (
            <p>{t(`suppliers.offer.packLabel.${unit}`)}: <span dir="ltr">{pack}</span></p>
          )}
          {costs && (
            <>
              <Field
                label={t("suppliers.offer.costLabel", { currency: store.currency_code })}
                hint={t("suppliers.offer.costHint", { example: amountExample(store.currency_exponent) })}
                invalid={invalid?.field === "cost"}
              >
                {(p) => <input {...p} dir="ltr" inputMode="decimal" autoComplete="off" value={cost} onChange={(e) => setCost(e.target.value)} />}
              </Field>
              <p aria-live="polite">
                {packSize !== null && packCost !== null &&
                  t(`suppliers.offer.costPer.${unit}`, {
                    cost: formatUnitCost(unitCostMicro(packCost, packSize), unit, store, lang),
                  })}
              </p>
            </>
          )}
          <Field label={t("suppliers.offer.supplierSkuLabel")}>
            {(p) => <input {...p} dir="ltr" maxLength={60} autoComplete="off" value={sku} onChange={(e) => setSku(e.target.value)} />}
          </Field>
          <Field label={t("suppliers.offer.caseLabel")} hint={t("suppliers.offer.caseHint")} invalid={refusedCase !== undefined}>
            {(p) => (
              <input
                {...p}
                dir="ltr"
                autoComplete="off"
                value={caseCode}
                onChange={(e) => setCaseCode(e.target.value)}
                // A scanner ends a code with Enter; the rest of the form may not be filled in yet.
                onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
              />
            )}
          </Field>
          <label className="check">
            <input type="checkbox" checked={preferred} disabled={!supplier.active} onChange={(e) => setPreferred(e.target.checked)} />
            {t("suppliers.offer.preferredLabel")}
          </label>
          {!supplier.active && <p className="form-note">{t("suppliers.offer.inactiveNote")}</p>}
          {(invalid || save.isError) && (
            <p role="alert" className="form-error">
              {invalid?.field === "pack"
                ? t(`suppliers.offer.packInvalid.${unit}`)
                : invalid?.field === "cost"
                  ? t("errors.pack_cost_invalid")
                  : refusedCase
                    ? t(refusedCase)
                    : apiErrorText(save.error)}
            </p>
          )}
          <div className="toolbar">
            <button type="submit" className="btn btn--primary" disabled={save.isPending}>{t("suppliers.save")}</button>
            <button type="button" className="btn" onClick={close}>{t("app.back")}</button>
          </div>
        </form>
      )}
    </Dialog>
  );
}
