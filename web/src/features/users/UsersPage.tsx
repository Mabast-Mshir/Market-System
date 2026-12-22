import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch } from "../../api/client";
import { useAuth } from "../../app/auth";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { PinDialog } from "./PinDialog";
import { MIN_PASSWORD_LENGTH, roleLabel, type AdminRole, type AdminUser } from "./types";

function useRoles() {
  return useQuery({ queryKey: ["roles"], queryFn: () => apiFetch<AdminRole[]>("/api/roles") });
}

function RoleSelect({
  id, value, roles, onChange, extra,
}: { id: string; value: string; roles: AdminRole[]; onChange: (v: string) => void; extra?: string }) {
  const { t } = useTranslation();
  const known = roles.some((r) => r.code === value) || !extra;
  return (
    <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
      {!known && <option value={extra}>{extra}</option>}
      {roles.map((r) => (
        <option key={r.code} value={r.code}>{roleLabel(t, r.code, r.name)}</option>
      ))}
    </select>
  );
}

function CreateUserForm({ roles, onDone }: { roles: AdminRole[]; onDone: () => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [role, setRole] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: (body: { username: string; display_name: string; password: string; role_code: string }) =>
      apiFetch("/api/users", { method: "POST", json: body }),
    gcTime: 0, // reset() only detaches; gcTime 0 drops the mutation (and its password) from the cache
  });
  const roleCode = role || roles[0]?.code || "";
  const ready = username.trim() !== "" && displayName.trim() !== "" && password !== "" && roleCode !== "";

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await mutation.mutateAsync({
        username: username.trim(), display_name: displayName.trim(), password, role_code: roleCode,
      });
      void qc.invalidateQueries({ queryKey: ["users"] });
      onDone();
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      setPassword("");
      mutation.reset(); // never leave the password in retained mutation state
    }
  }

  return (
    <form onSubmit={submit} aria-label={t("users.new")} className="panel">
      <h2>{t("users.new")}</h2>
      <Field label={t("users.username")}>
        {(p) => (
          <input {...p} dir="auto" autoComplete="off" autoCapitalize="none" value={username}
            onChange={(e) => setUsername(e.target.value)} />
        )}
      </Field>
      <Field label={t("users.displayName")}>
        {(p) => <input {...p} dir="auto" autoComplete="off" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />}
      </Field>
      <Field label={t("users.role")}>
        {(p) => <RoleSelect id={p.id} value={roleCode} roles={roles} onChange={setRole} />}
      </Field>
      <Field label={t("users.password")} hint={t("users.passwordHint", { count: MIN_PASSWORD_LENGTH })}>
        {(p) => (
          <input {...p} type="password" autoComplete="new-password" dir="ltr" value={password}
            onChange={(e) => setPassword(e.target.value)} />
        )}
      </Field>
      {error && <p role="alert" className="form-error">{error}</p>}
      <div className="toolbar">
        <button type="submit" className="btn btn--primary" disabled={!ready || mutation.isPending}>
          {mutation.isPending ? t("users.creating") : t("users.create")}
        </button>
        <button type="button" className="btn" onClick={onDone}>{t("users.cancel")}</button>
      </div>
    </form>
  );
}

function ResetPasswordForm({ user }: { user: AdminUser }) {
  const { t } = useTranslation();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const { me, logout } = useAuth();
  const mutation = useMutation({
    mutationFn: (new_password: string) =>
      apiFetch(`/api/users/${user.id}/password`, { method: "POST", json: { new_password } }),
    gcTime: 0,
  });

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setDone(false);
    try {
      await mutation.mutateAsync(password);
      // The API revokes every session of the target, so resetting your own password ends yours.
      if (user.id === me?.id) {
        void logout();
        return;
      }
      setDone(true);
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      setPassword("");
      mutation.reset();
    }
  }

  return (
    <form onSubmit={submit} aria-label={t("users.resetFor", { username: user.username })}>
      <h3>{t("users.resetTitle")}</h3>
      <Field label={t("users.newPassword")} hint={t("users.passwordHint", { count: MIN_PASSWORD_LENGTH })}>
        {(p) => (
          <input {...p} type="password" autoComplete="new-password" dir="ltr" value={password}
            onChange={(e) => setPassword(e.target.value)} />
        )}
      </Field>
      {error && <p role="alert" className="form-error">{error}</p>}
      {done && <p role="status" className="form-note">{t("users.resetDone")}</p>}
      <button type="submit" className="btn" disabled={password === "" || mutation.isPending}>
        {t("users.reset")}
      </button>
    </form>
  );
}

function EditUserPanel({ user, roles, onClose }: { user: AdminUser; roles: AdminRole[]; onClose: () => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [displayName, setDisplayName] = useState(user.display_name);
  const [role, setRole] = useState(user.role);
  const [active, setActive] = useState(user.is_active);
  const [saved, setSaved] = useState(false);
  // What the form started from (then what we last saved). Changes are diffed against this,
  // not the latest fetch, so a refetch with another admin's edit is never reverted by us.
  const [base, setBase] = useState({ display_name: user.display_name, role: user.role, is_active: user.is_active });
  type Changes = { display_name?: string; role_code?: string; is_active?: boolean };
  const mutation = useMutation({
    mutationFn: (body: Changes) => apiFetch(`/api/users/${user.id}`, { method: "PATCH", json: body }),
    onSuccess: (_data, sent) => {
      setSaved(true);
      setBase((b) => ({
        display_name: sent.display_name ?? b.display_name,
        role: sent.role_code ?? b.role,
        is_active: sent.is_active ?? b.is_active,
      }));
      void qc.invalidateQueries({ queryKey: ["users"] });
    },
  });

  const changes: Changes = {};
  const trimmed = displayName.trim();
  if (trimmed !== base.display_name) changes.display_name = trimmed;
  if (role !== base.role) changes.role_code = role;
  if (active !== base.is_active) changes.is_active = active;
  const changed = Object.keys(changes).length > 0 && trimmed !== "";

  function submit(e: FormEvent) {
    e.preventDefault();
    setSaved(false);
    mutation.mutate(changes);
  }

  return (
    <section className="panel" aria-label={t("users.editing", { username: user.username })}>
      <div className="toolbar">
        <h2 dir="auto">{user.username}</h2>
        <button type="button" className="btn btn--quiet" onClick={onClose}>{t("users.close")}</button>
      </div>
      <form onSubmit={submit} aria-label={t("users.editNamed", { username: user.username })}>
        <Field label={t("users.displayName")}>
          {(p) => <input {...p} dir="auto" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />}
        </Field>
        <Field label={t("users.role")}>
          {(p) => <RoleSelect id={p.id} value={role} roles={roles} extra={user.role} onChange={setRole} />}
        </Field>
        <label className="check">
          <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} />
          {t("users.active")}
        </label>
        {mutation.isError && <p role="alert" className="form-error">{apiErrorText(mutation.error)}</p>}
        {saved && !changed && <p role="status" className="form-note">{t("users.saved")}</p>}
        <button type="submit" className="btn btn--primary" disabled={!changed || mutation.isPending}>
          {mutation.isPending ? t("users.saving") : t("users.save")}
        </button>
      </form>
      <ResetPasswordForm user={user} />
    </section>
  );
}

export function UsersPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const users = useQuery({ queryKey: ["users"], queryFn: () => apiFetch<AdminUser[]>("/api/users") });
  const roles = useRoles();
  const [creating, setCreating] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [pinUser, setPinUser] = useState<AdminUser | null>(null);
  const [pinSaved, setPinSaved] = useState<string | null>(null);
  const unlock = useMutation({
    mutationFn: (id: string) => apiFetch(`/api/users/${id}`, { method: "PATCH", json: { unlock: true } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["users"] }),
  });
  const roleList = roles.data ?? [];
  const { me, can } = useAuth();
  // Mirrors the API rule (role_not_assignable): you cannot act on an account whose role holds
  // permissions you lack. Unknown roles are left to the server to decide.
  const manageable = (u: AdminUser) => {
    const target = roleList.find((r) => r.code === u.role);
    return !target || target.permissions.every((p) => me?.permissions.includes(p));
  };
  const roleName = (code: string) => roleLabel(t, code, roleList.find((r) => r.code === code)?.name);
  const items = users.data ?? [];
  const editing = items.find((u) => u.id === editingId);

  return (
    <section aria-labelledby="users-title">
      <div className="toolbar">
        <h1 id="users-title">{t("users.title")}</h1>
        {!creating && (
          <button type="button" className="btn btn--primary" onClick={() => setCreating(true)}>
            {t("users.new")}
          </button>
        )}
      </div>
      {creating && <CreateUserForm roles={roleList} onDone={() => setCreating(false)} />}
      {roles.isError && <p role="alert" className="form-error">{apiErrorText(roles.error)}</p>}
      {pinSaved && <p role="status" className="form-note">{t("users.pinSaved", { username: pinSaved })}</p>}
      {unlock.isError && <p role="alert" className="form-error">{apiErrorText(unlock.error)}</p>}
      {users.isPending && <p role="status">{t("users.loading")}</p>}
      {users.isError && <p role="alert" className="form-error">{t("users.loadFailed")}</p>}
      {users.isSuccess && (
        <>
          <p className="form-note">{t("users.count", { count: items.length })}</p>
          <table className="table">
            <thead>
              <tr>
                <th scope="col">{t("users.username")}</th>
                <th scope="col">{t("users.displayName")}</th>
                <th scope="col">{t("users.role")}</th>
                <th scope="col">{t("users.status")}</th>
                <th scope="col"><span className="sr-only">{t("users.actions")}</span></th>
              </tr>
            </thead>
            <tbody>
              {items.map((u) => (
                <tr key={u.id}>
                  <td dir="auto">{u.username}</td>
                  <td dir="auto">{u.display_name}</td>
                  <td dir="auto">{roleName(u.role)}</td>
                  <td>
                    {u.is_active ? t("users.active") : <span className="badge">{t("users.inactive")}</span>}{" "}
                    {u.locked && <span className="badge badge--warn">{t("users.locked")}</span>}
                  </td>
                  <td>
                    <button type="button" className="btn btn--link" aria-label={t("users.editNamed", { username: u.username })}
                      disabled={!manageable(u)} title={manageable(u) ? undefined : t("users.notManageable")}
                      onClick={() => setEditingId(u.id)}>
                      {t("users.edit")}
                    </button>{" "}
                    {can("users.manage") && (
                      <>
                        <button type="button" className="btn btn--link" aria-label={t("users.setPinNamed", { username: u.username })}
                          disabled={!manageable(u)} title={manageable(u) ? undefined : t("users.notManageable")}
                          onClick={() => { setPinSaved(null); setPinUser(u); }}>
                          {t("users.setPin")}
                        </button>{" "}
                      </>
                    )}
                    {u.locked && (
                      <button type="button" className="btn btn--link" disabled={unlock.isPending || !manageable(u)}
                        title={manageable(u) ? undefined : t("users.notManageable")}
                        aria-label={t("users.unlockNamed", { username: u.username })}
                        onClick={() => unlock.mutate(u.id)}>
                        {t("users.unlock")}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {pinUser && (
        <PinDialog key={pinUser.id} user={pinUser} onClose={() => setPinUser(null)}
          onDone={() => { setPinSaved(pinUser.username); setPinUser(null); }} />
      )}
      {editing && <EditUserPanel key={editing.id} user={editing} roles={roleList} onClose={() => setEditingId(null)} />}
    </section>
  );
}
