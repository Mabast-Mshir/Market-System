import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";

export function BarcodeEditor({ productId, barcodes, canEdit }: { productId: string; barcodes: string[]; canEdit: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["products"] });
  const add = useMutation({
    mutationFn: (value: string) =>
      apiFetch(`/api/products/${productId}/barcodes`, { method: "POST", json: { code: value } }),
    onSuccess: () => {
      setCode("");
      setError(null);
      return refresh();
    },
    onError: (e) => setError(apiErrorText(e)),
  });
  const remove = useMutation({
    mutationFn: (value: string) =>
      apiFetch(`/api/products/${productId}/barcodes/${encodeURIComponent(value)}`, { method: "DELETE" }),
    onSuccess: () => {
      setError(null);
      return refresh();
    },
    onError: (e) => setError(apiErrorText(e)),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (code.trim()) add.mutate(code.trim());
  };

  return (
    <section className="card section" aria-labelledby="barcodes-title">
      <h2 id="barcodes-title">{t("products.barcodes.title")}</h2>
      {barcodes.length === 0 ? (
        <p>{t("products.barcodes.none")}</p>
      ) : (
        <ul className="chips">
          {barcodes.map((b) => (
            <li key={b}>
              <span dir="ltr">{b}</span>
              {canEdit && (
                <button
                  type="button"
                  className="btn btn--quiet"
                  aria-label={t("products.barcodes.removeNamed", { code: b })}
                  disabled={remove.isPending}
                  onClick={() => remove.mutate(b)}
                >
                  {t("products.barcodes.remove")}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {canEdit && (
        <form onSubmit={submit} noValidate>
          <Field label={t("products.barcodes.code")} invalid={error !== null}>
            {(p) => (
              <input {...p} dir="ltr" inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} />
            )}
          </Field>
          <button type="submit" className="btn" disabled={add.isPending || code.trim() === ""}>
            {t("products.barcodes.add")}
          </button>
        </form>
      )}
      {error && <p role="alert" className="form-error">{error}</p>}
    </section>
  );
}
