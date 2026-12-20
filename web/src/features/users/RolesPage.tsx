import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { apiErrorText } from "../../lib/errors";
import type { AdminRole } from "./types";

/** The admin role must always keep these (the API refuses otherwise: admin_role_protected). */
const PROTECTED_ON_ADMIN = ["users.manage", "roles.manage"];

const sameSet = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x));

export function RolesPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const roles = useQuery({ queryKey: ["roles"], queryFn: () => apiFetch<AdminRole[]>("/api/roles") });
  const permissions = useQuery({ queryKey: ["permissions"], queryFn: () => apiFetch<string[]>("/api/permissions") });
  // Role code -> edited permission list; a role is absent until the user touches it.
  const [draft, setDraft] = useState<Record<string, string[]>>({});
  const [saved, setSaved] = useState(false);

  const save = useMutation({
    mutationFn: async (changes: { code: string; permissions: string[] }[]) => {
      try {
        for (const c of changes) {
          await apiFetch(`/api/roles/${c.code}/permissions`, { method: "PUT", json: { permissions: c.permissions } });
        }
      } finally {
        // Saved roles now match the server; a role that failed stays edited and still counts as changed.
        await qc.invalidateQueries({ queryKey: ["roles"] });
      }
    },
    onSuccess: () => {
      setDraft({});
      setSaved(true);
    },
  });

  const roleList = roles.data ?? [];
  const current = (r: AdminRole) => draft[r.code] ?? r.permissions;
  const changes = roleList
    .filter((r) => !sameSet(current(r), r.permissions))
    .map((r) => ({ code: r.code, permissions: [...current(r)].sort() }));

  function toggle(role: AdminRole, permission: string, on: boolean) {
    setSaved(false);
    const base = current(role);
    setDraft({ ...draft, [role.code]: on ? [...base, permission] : base.filter((p) => p !== permission) });
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    setSaved(false);
    save.mutate(changes);
  }

  const loading = roles.isPending || permissions.isPending;
  const failed = roles.error ?? permissions.error;

  return (
    <section aria-labelledby="roles-title">
      <h1 id="roles-title">{t("roles.title")}</h1>
      {loading && !failed && <p role="status">{t("roles.loading")}</p>}
      {failed && <p role="alert" className="form-error">{apiErrorText(failed)}</p>}
      {roles.isSuccess && permissions.isSuccess && (
        <form onSubmit={submit}>
          <div className="table-scroll">
            <table className="table matrix">
              <thead>
                <tr>
                  <th scope="col">{t("roles.role")}</th>
                  {permissions.data.map((p) => (
                    <th key={p} scope="col" title={p}>{t(`permissions.${p}`, { defaultValue: p })}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {roleList.map((r) => (
                  <tr key={r.code}>
                    <th scope="row" dir="auto">{r.name}</th>
                    {permissions.data.map((p) => (
                      <td key={p}>
                        <input
                          type="checkbox"
                          aria-label={t("roles.cell", { role: r.name, permission: t(`permissions.${p}`, { defaultValue: p }) })}
                          checked={current(r).includes(p)}
                          disabled={r.code === "admin" && PROTECTED_ON_ADMIN.includes(p)}
                          onChange={(e) => toggle(r, p, e.target.checked)}
                        />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {save.isError && <p role="alert" className="form-error">{apiErrorText(save.error)}</p>}
          {saved && changes.length === 0 && <p role="status" className="form-note">{t("roles.saved")}</p>}
          {changes.length > 0 && <p className="form-note">{t("roles.pending", { count: changes.length })}</p>}
          <button type="submit" className="btn btn--primary" disabled={changes.length === 0 || save.isPending}>
            {save.isPending ? t("roles.saving") : t("roles.save")}
          </button>
        </form>
      )}
    </section>
  );
}
