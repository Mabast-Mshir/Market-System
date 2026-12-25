import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { apiErrorText } from "../../lib/errors";
import { choiceOf, inheritedExpiry, settingOf, type ExpiryChoice } from "./expiry";
import { categoryLabel, type Category } from "./types";

function CategoryRow({ category, label, inherited }: { category: Category; label: string; inherited: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const select = useRef<HTMLSelectElement>(null);
  const [draft, setDraft] = useState<ExpiryChoice | null>(null);
  const stored = choiceOf(category.track_expiry);
  const choice = draft ?? stored;
  const latest = useRef(choice);
  latest.current = choice;
  const save = useMutation({
    mutationFn: (choice: ExpiryChoice) =>
      apiFetch<Category>(`/api/categories/${category.id}`, { method: "PATCH", json: { track_expiry: settingOf(choice) } }),
    onSuccess: async (_, saved) => {
      await queryClient.invalidateQueries({ queryKey: ["products"] });
      // Something else may have been chosen while it was being saved: that is still to be saved.
      setDraft((now) => (now === saved ? null : now));
      if (latest.current === saved) select.current?.focus(); // the Save button goes
    },
  });
  const now = t(inherited ? "supply.yes" : "supply.no").toLocaleLowerCase();
  return (
    <li>
      <span dir="auto">{label}</span>
      <div className="category-list__setting">
        <select
          ref={select}
          aria-label={t("supply.trackNamed", { name: label })}
          value={choice}
          onChange={(e) => {
            if (!save.isPending) save.reset(); // a running save goes on, and Save waits for it
            setDraft(e.target.value as ExpiryChoice);
          }}
        >
          <option value="inherit">{t(category.parent_id === null ? "supply.notSet" : "supply.asAbove", { now })}</option>
          <option value="yes">{t("supply.yes")}</option>
          <option value="no">{t("supply.no")}</option>
        </select>
        {choice !== stored && (
          <button
            type="button"
            className="btn btn--primary"
            aria-label={t("supply.saveNamed", { name: label })}
            disabled={save.isPending}
            onClick={() => save.mutate(choice)}
          >
            {t("supply.save")}
          </button>
        )}
      </div>
      {save.isSuccess && choice === stored && <p role="status" className="form-note">{t("supply.saved")}</p>}
      {save.isError && <p role="alert" className="form-error">{apiErrorText(save.error)}</p>}
    </li>
  );
}

/** Whether the products of each category track expiry dates. */
export function CategoriesPage() {
  const { t } = useTranslation();
  const { me } = useAuth();
  const locale = me!.store.default_locale;
  const query = useQuery({ queryKey: ["products", "categories"], queryFn: () => apiFetch<Category[]>("/api/categories") });
  const byId = new Map((query.data ?? []).map((c) => [c.id, c]));
  const rows = (query.data ?? [])
    .map((c) => ({ category: c, label: categoryLabel(c, byId, locale) }))
    .sort((a, b) => a.label.localeCompare(b.label, locale));

  return (
    <section aria-labelledby="categories-title" className="section">
      <h1 id="categories-title">{t("supply.categoriesTitle")}</h1>
      <p className="form-note">{t("supply.categoriesIntro")}</p>
      {query.isError && <p role="alert" className="form-error">{apiErrorText(query.error)}</p>}
      {query.isPending && <p role="status" className="center-note">{t("app.loading")}</p>}
      {query.isSuccess && rows.length === 0 && <p className="center-note">{t("supply.noCategories")}</p>}
      <ul className="category-list">
        {rows.map(({ category, label }) => (
          <CategoryRow key={category.id} category={category} label={label} inherited={inheritedExpiry(category.parent_id, byId)} />
        ))}
      </ul>
    </section>
  );
}
