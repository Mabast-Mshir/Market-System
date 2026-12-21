import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { setPin } from "../tills/api";
import type { AdminUser } from "./types";

const PIN_PATTERN = /^[0-9]{4,8}$/;

/**
 * Sets a user's till PIN. The PIN lives only in this component's state: it is cleared on every
 * outcome, never goes into a query key, URL, storage or log, and the mutation (gcTime 0) is
 * dropped from the cache as soon as the dialog unmounts.
 */
export function PinDialog({ user, onClose, onDone }: { user: AdminUser; onClose: () => void; onDone: () => void }) {
  const { t } = useTranslation();
  const [pin, setPinText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: (value: string) => setPin(user.id, value),
    gcTime: 0,
  });

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const value = pin;
    setPinText("");
    try {
      await mutation.mutateAsync(value);
      mutation.reset();
      onDone();
    } catch (err) {
      mutation.reset();
      setError(apiErrorText(err));
    }
  }

  return (
    <Dialog title={t("users.setPinFor", { username: user.username })} onClose={onClose}>
      <form onSubmit={submit}>
        <Field label={t("users.pin")} hint={t("users.pinHint")}>
          {(p) => (
            <input {...p} data-autofocus type="password" inputMode="numeric" autoComplete="off" dir="ltr" maxLength={8}
              value={pin} onChange={(e) => setPinText(e.target.value.replace(/[^0-9]/g, "").slice(0, 8))} />
          )}
        </Field>
        {error && <p role="alert" className="form-error">{error}</p>}
        <div className="toolbar">
          <button type="submit" className="btn btn--primary" disabled={!PIN_PATTERN.test(pin) || mutation.isPending}>
            {t("users.savePin")}
          </button>
          <button type="button" className="btn" onClick={onClose}>{t("users.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}
