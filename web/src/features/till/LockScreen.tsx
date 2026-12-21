import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Dialog } from "../../components/Dialog";
import { apiErrorText } from "../../lib/errors";
import { PIN_PATTERN, PinField } from "./PinField";
import { useTillSession } from "./useTillSession";

/**
 * Shown on any 401 and after the idle time. It sits over whatever the cashier was doing (open
 * dialogs and typed values are kept) and asks only for the PIN of the username it kept.
 */
export function LockScreen() {
  const { t } = useTranslation();
  const session = useTillSession();
  const [pin, setPin] = useState("");
  const [error, setError] = useState<string | null>(null);
  const mutation = useMutation({ mutationFn: (value: string) => session.login(session.username, value), gcTime: 0 });

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const value = pin;
    setPin("");
    try {
      await mutation.mutateAsync(value);
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      mutation.reset();
    }
  }

  return (
    <Dialog title={t("till.lock.title")} onClose={() => {}}>
      <form onSubmit={submit} className="till-dialog till-lock">
        <p>{t("till.lock.signedInAs", { username: session.username })}</p>
        <PinField label={t("till.login.pin")} value={pin} onChange={setPin} keypad autoFocus />
        <div role="alert" className="form-error">{error}</div>
        <div className="toolbar">
          <button type="submit" className="btn btn--primary till-btn" disabled={!PIN_PATTERN.test(pin) || mutation.isPending}>
            {mutation.isPending ? t("till.lock.unlocking") : t("till.lock.unlock")}
          </button>
          <button type="button" className="btn till-btn" onClick={() => void session.switchUser()}>{t("till.lock.switchUser")}</button>
        </div>
      </form>
    </Dialog>
  );
}
