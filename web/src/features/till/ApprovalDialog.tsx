import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ApiError, ApprovalCancelled, isApprovalRequired, setApprovalPrompter, type ApprovalIn } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { PIN_PATTERN, PinField } from "./PinField";

/**
 * Asks a supervisor for a username and PIN and hands the ApprovalIn to `onApproved`, which
 * makes the retried request. An `approval_invalid` failure is shown here (username kept, PIN
 * cleared) so the supervisor can try again, and so is `approval_required` for a higher permission
 * (the approver was valid but may not do it, e.g. a large refund); any other outcome ends the
 * dialog via the host.
 * The PIN lives only in this component's state and the pending mutation (gcTime 0).
 */
export function ApprovalDialog({ permission, onApproved, onCancel }: {
  permission?: string;
  onApproved: (approval: ApprovalIn) => Promise<unknown>;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const [username, setUsername] = useState("");
  const [pin, setPin] = useState("");
  const [error, setError] = useState<string | null>(null);
  const mutation = useMutation({ mutationFn: onApproved, gcTime: 0 });

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const approval = { username: username.trim(), pin };
    setPin("");
    try {
      await mutation.mutateAsync(approval);
      mutation.reset();
    } catch (err) {
      mutation.reset();
      if (isApprovalRequired(err)) {
        // the PIN was right but this approver may not do it: ask for someone who may
        const named = (err.details as { permission?: unknown } | null)?.permission;
        const need = typeof named === "string" ? named : permission;
        setError(t("till.approval.higher", { permission: need ? labelOf(need) : "" }));
        return;
      }
      setError(apiErrorText(err));
    }
  }

  const labelOf = (p: string) => t(`permissions.${p}`, { defaultValue: p });
  const label = permission ? labelOf(permission) : null;
  return (
    <Dialog title={t("till.approval.title")} onClose={onCancel}>
      <form onSubmit={submit} className="till-dialog">
        <p>{label ? t("till.approval.body", { permission: label }) : t("till.approval.bodyAny")}</p>
        <Field label={t("till.approval.username")}>
          {(p) => (
            <input {...p} data-autofocus autoComplete="off" autoCapitalize="none" spellCheck={false} dir="ltr"
              value={username} onChange={(e) => setUsername(e.target.value)} />
          )}
        </Field>
        <PinField label={t("till.login.pin")} value={pin} onChange={setPin} keypad />
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary" disabled={username.trim() === "" || !PIN_PATTERN.test(pin) || mutation.isPending}>
            {mutation.isPending ? t("till.approval.approving") : t("till.approval.approve")}
          </button>
          <button type="button" className="btn" onClick={onCancel}>{t("till.approval.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}

type Pending = {
  id: number;
  permission: string | undefined;
  run: (approval: ApprovalIn) => Promise<unknown>;
  resolve: (value: unknown) => void;
  reject: (reason: unknown) => void;
};

let seq = 0;

/**
 * Registers the supervisor prompt that `withApproval` uses and renders its dialogs. Each
 * pending request gets its own Dialog, so one may open on top of another open Dialog.
 * Cancelling (button, Escape, or `locked` turning true) rejects with ApprovalCancelled.
 */
export function ApprovalHost({ children, locked = false }: { children: ReactNode; locked?: boolean }) {
  const [pending, setPending] = useState<Pending[]>([]);
  const ref = useRef<Pending[]>([]);
  ref.current = pending;
  const sending = useRef(new Set<number>()); // items whose approved request has no answer yet

  useEffect(
    () =>
      setApprovalPrompter(
        (permission, run) =>
          new Promise((resolve, reject) => {
            setPending((p) => [...p, { id: ++seq, permission, run, resolve, reject }]);
          }),
      ),
    [],
  );

  function finish(item: Pending) {
    setPending((p) => p.filter((x) => x.id !== item.id));
  }
  function cancel(item: Pending) {
    finish(item);
    item.reject(new ApprovalCancelled(sending.current.has(item.id)));
  }
  const cancelAll = useRef(() => {});
  cancelAll.current = () => {
    for (const item of ref.current) cancel(item);
  };
  useEffect(() => {
    if (locked) cancelAll.current();
  }, [locked]);
  useEffect(() => () => cancelAll.current(), []);

  async function approved(item: Pending, approval: ApprovalIn) {
    sending.current.add(item.id);
    try {
      const result = await item.run(approval).finally(() => sending.current.delete(item.id));
      finish(item);
      item.resolve(result);
    } catch (e) {
      if (e instanceof ApiError && e.code === "approval_invalid") throw e; // the dialog shows it
      if (isApprovalRequired(e)) {
        // a valid approver without the (higher) permission the server names: the same dialog
        // now asks for it, and the next approval retries the same call
        const named = (e.details as { permission?: unknown } | null)?.permission;
        if (typeof named === "string") {
          setPending((p) => p.map((x) => (x.id === item.id ? { ...x, permission: named } : x)));
        }
        throw e;
      }
      finish(item);
      item.reject(e);
    }
  }

  return (
    <>
      {children}
      {pending.map((item) => (
        <ApprovalDialog key={item.id} permission={item.permission} onApproved={(a) => approved(item, a)} onCancel={() => cancel(item)} />
      ))}
    </>
  );
}
