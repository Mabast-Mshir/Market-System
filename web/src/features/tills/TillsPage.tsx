import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { createTill, patchTill, registerDevice, tillsKey, useTills, type Till } from "./api";

function CreateTillForm({ onDone }: { onDone: () => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const mutation = useMutation({
    mutationFn: createTill,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: tillsKey });
      onDone();
    },
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    mutation.mutate({ code: code.trim().toUpperCase(), name: name.trim() });
  }
  return (
    <form className="panel" onSubmit={submit} aria-label={t("tills.new")}>
      <Field label={t("tills.code")} hint={t("tills.codeHint")}>
        {(p) => <input {...p} dir="ltr" maxLength={8} value={code} onChange={(e) => setCode(e.target.value)} />}
      </Field>
      <Field label={t("tills.name")}>
        {(p) => <input {...p} dir="auto" value={name} onChange={(e) => setName(e.target.value)} />}
      </Field>
      {mutation.isError && <p role="alert" className="form-error">{apiErrorText(mutation.error)}</p>}
      <div className="toolbar">
        <button type="submit" className="btn btn--primary" disabled={!code.trim() || !name.trim() || mutation.isPending}>
          {t("tills.create")}
        </button>
        <button type="button" className="btn" onClick={onDone}>{t("tills.cancel")}</button>
      </div>
    </form>
  );
}

function RenameForm({ till, onDone }: { till: Till; onDone: () => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [name, setName] = useState(till.name);
  const mutation = useMutation({
    mutationFn: (n: string) => patchTill(till.id, { name: n }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: tillsKey });
      onDone();
    },
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    mutation.mutate(name.trim());
  }
  return (
    <form className="panel" onSubmit={submit} aria-label={t("tills.renameNamed", { code: till.code })}>
      <Field label={t("tills.name")}>
        {(p) => <input {...p} dir="auto" value={name} onChange={(e) => setName(e.target.value)} />}
      </Field>
      {mutation.isError && <p role="alert" className="form-error">{apiErrorText(mutation.error)}</p>}
      <div className="toolbar">
        <button type="submit" className="btn btn--primary"
          disabled={!name.trim() || name.trim() === till.name || mutation.isPending}>
          {t("tills.save")}
        </button>
        <button type="button" className="btn" onClick={onDone}>{t("tills.cancel")}</button>
      </div>
    </form>
  );
}

function RegisterDialog({ till, onClose, onDone }: { till: Till; onClose: () => void; onDone: (t: Till) => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const mutation = useMutation({
    mutationFn: () => registerDevice(till.id),
    onSuccess: (result) => {
      void qc.invalidateQueries({ queryKey: tillsKey });
      onDone(result);
    },
  });
  return (
    <Dialog title={t("tills.confirmTitle", { code: till.code })} onClose={() => !mutation.isPending && onClose()}>
      <p>{t("tills.confirmBody")}</p>
      {mutation.isError && <p role="alert" className="form-error">{apiErrorText(mutation.error)}</p>}
      <div className="toolbar">
        <button type="button" className="btn btn--primary" disabled={mutation.isPending} onClick={() => mutation.mutate()}>
          {t("tills.confirm")}
        </button>
        <button type="button" className="btn" disabled={mutation.isPending} onClick={onClose}>{t("tills.cancel")}</button>
      </div>
    </Dialog>
  );
}

export function TillsPage() {
  const { t, i18n } = useTranslation();
  const qc = useQueryClient();
  const tills = useTills();
  const [creating, setCreating] = useState(false);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [registering, setRegistering] = useState<Till | null>(null);
  const [thisTill, setThisTill] = useState<string | null>(null);
  const toggle = useMutation({
    mutationFn: (till: Till) => patchTill(till.id, { is_active: !till.is_active }),
    onSuccess: () => qc.invalidateQueries({ queryKey: tillsKey }),
  });
  const items = tills.data ?? [];
  const renamingTill = items.find((x) => x.id === renaming);
  const when = (iso: string) => new Intl.DateTimeFormat(i18n.language, { dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));

  return (
    <section aria-labelledby="tills-title">
      <div className="toolbar">
        <h1 id="tills-title">{t("tills.title")}</h1>
        {!creating && (
          <button type="button" className="btn btn--primary" onClick={() => setCreating(true)}>{t("tills.new")}</button>
        )}
      </div>
      {thisTill && <p role="status" className="form-note">{t("tills.thisBrowser", { code: thisTill })}</p>}
      {creating && <CreateTillForm onDone={() => setCreating(false)} />}
      {toggle.isError && <p role="alert" className="form-error">{apiErrorText(toggle.error)}</p>}
      {tills.isPending && <p role="status">{t("tills.loading")}</p>}
      {tills.isError && <p role="alert" className="form-error">{t("tills.loadFailed")}</p>}
      {tills.isSuccess && (
        <div className="table-scroll">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">{t("tills.code")}</th>
                <th scope="col">{t("tills.name")}</th>
                <th scope="col">{t("tills.status")}</th>
                <th scope="col">{t("tills.deviceRegisteredAt")}</th>
                <th scope="col"><span className="sr-only">{t("tills.actions")}</span></th>
              </tr>
            </thead>
            <tbody>
              {items.map((x) => (
                <tr key={x.id}>
                  <td dir="ltr">{x.code}</td>
                  <td dir="auto">{x.name}</td>
                  <td>{x.is_active ? t("tills.active") : <span className="badge">{t("tills.inactive")}</span>}</td>
                  <td>{x.device_registered_at ? when(x.device_registered_at) : t("tills.noDevice")}</td>
                  <td>
                    <button type="button" className="btn btn--link" aria-label={t("tills.renameNamed", { code: x.code })}
                      onClick={() => setRenaming(x.id)}>{t("tills.rename")}</button>{" "}
                    <button type="button" className="btn btn--link" disabled={toggle.isPending}
                      aria-label={t(x.is_active ? "tills.deactivateNamed" : "tills.activateNamed", { code: x.code })}
                      onClick={() => toggle.mutate(x)}>
                      {t(x.is_active ? "tills.deactivate" : "tills.activate")}
                    </button>{" "}
                    {x.is_active && (
                      <button type="button" className="btn btn--link" onClick={() => setRegistering(x)}>
                        {t("tills.useThis", { code: x.code })}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {renamingTill && <RenameForm key={renamingTill.id} till={renamingTill} onDone={() => setRenaming(null)} />}
      {registering && (
        <RegisterDialog till={registering} onClose={() => setRegistering(null)}
          onDone={(done) => {
            setThisTill(done.code);
            setRegistering(null);
          }} />
      )}
    </section>
  );
}
