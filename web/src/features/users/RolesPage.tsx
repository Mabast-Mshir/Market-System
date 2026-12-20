import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { apiErrorText } from "../../lib/errors";
import { roleLabel, type AdminRole } from "./types";

/** The admin role always holds every permission; the API refuses any change (admin_role_protected). */
const ADMIN_ROLE = "admin";

const sameSet = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x));

type Change = { code: string; permissions: string[] };

class RoleSaveError extends Error {
  constructor(readonly code: string, readonly cause: unknown) {
    super(`saving role ${code} failed`);
  }
}

export function RolesPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const { me } = useAuth();
  const own = me?.permissions ?? [];
  const roles = useQuery({ queryKey: ["roles"], queryFn: () => apiFetch<AdminRole[]>("/api/roles") });
  const permissions = useQuery({ queryKey: ["permissions"], queryFn: () => apiFetch<string[]>("/api/permissions") });
  // Role code -> edited permission list; a role is absent until the user touches it.
  const [draft, setDraft] = useState<Record<string, string[]>>({});
  const [saved, setSaved] = useState(false);

  const save = useMutation({
    mutationFn: async (changes: Change[]) => {
      const saved: Change[] = [];
      try {
        for (const c of changes) {
          try {
            await apiFetch(`/api/roles/${c.code}/permissions`, { method: "PUT", json: { permissions: c.permissions } });
          } catch (cause) {
            // A 401 must reach the central handler (sign-out) unwrapped.
            if (cause instanceof ApiError && cause.status === 401) throw cause;
            throw new RoleSaveError(c.code, cause);
          }
          saved.push(c);
        }
      } finally {
        // Refetch first, then drop the drafts of roles that saved (and still hold what was
        // sent), so the checkboxes never flicker back to the old server state in between.
        await qc.invalidateQueries({ queryKey: ["roles"] });
        setDraft((d) => {
          const next = { ...d };
          for (const c of saved) if (next[c.code] && sameSet(next[c.code], c.permissions)) delete next[c.code];
          return next;
        });
      }
    },
    onSuccess: () => setSaved(true),
  });

  const roleList = roles.data ?? [];
  const current = (r: AdminRole) => draft[r.code] ?? r.permissions;
  const changes = roleList
    .filter((r) => !sameSet(current(r), r.permissions))
    .map((r): Change => ({ code: r.code, permissions: [...current(r)].sort() }));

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

  function saveErrorText(e: unknown) {
    if (!(e instanceof RoleSaveError)) return apiErrorText(e);
    const role = roleList.find((r) => r.code === e.code);
    return t("roles.saveFailed", { role: roleLabel(t, e.code, role?.name), reason: apiErrorText(e.cause) });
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
                {roleList.map((r) => {
                  // R33 mirror: a role that outranks you cannot be edited, and you cannot grant what you lack.
                  // R37b: the admin role is never editable (it always holds every permission).
                  const isAdmin = r.code === ADMIN_ROLE;
                  const outranks = !r.permissions.every((p) => own.includes(p));
                  const locked = isAdmin || outranks;
                  const lockedTitle = isAdmin ? t("roles.adminLocked") : outranks ? t("roles.notEditable") : undefined;
                  return (
                  <tr key={r.code} title={lockedTitle}>
                    <th scope="row" dir="auto">{roleLabel(t, r.code, r.name)}</th>
                    {permissions.data.map((p) => (
                      <td key={p}>
                        <input
                          type="checkbox"
                          aria-label={t("roles.cell", { role: roleLabel(t, r.code, r.name), permission: t(`permissions.${p}`, { defaultValue: p }) })}
                          checked={current(r).includes(p)}
                          disabled={save.isPending || locked || !own.includes(p)}
                          onChange={(e) => toggle(r, p, e.target.checked)}
                        />
                      </td>
                    ))}
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {save.isError && <p role="alert" className="form-error">{saveErrorText(save.error)}</p>}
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
