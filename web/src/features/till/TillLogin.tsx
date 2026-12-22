import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Field } from "../../components/Field";
import { apiErrorText } from "../../lib/errors";
import { PIN_PATTERN, PinField } from "./PinField";
import { useTillSession } from "./useTillSession";

/** Username and PIN, with a keypad. The PIN lives only in state and is cleared on every outcome. */
export function TillLogin() {
  const { t } = useTranslation();
  const session = useTillSession();
  const [username, setUsername] = useState(session.username);
  const [pin, setPin] = useState("");
  const [error, setError] = useState<string | null>(null);
  const mutation = useMutation({ mutationFn: (v: { username: string; pin: string }) => session.login(v.username, v.pin), gcTime: 0 });

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const credentials = { username: username.trim(), pin };
    setPin("");
    try {
      await mutation.mutateAsync(credentials);
    } catch (err) {
      setError(apiErrorText(err));
    } finally {
      mutation.reset();
    }
  }

  return (
    <form className="till-card till-login" onSubmit={submit}>
      <h1>{t("till.login.title")}</h1>
      <Field label={t("till.login.username")} invalid={error !== null}>
        {(p) => (
          <input {...p} autoFocus autoComplete="off" autoCapitalize="none" spellCheck={false} dir="ltr"
            value={username} onChange={(e) => setUsername(e.target.value)} />
        )}
      </Field>
      <PinField label={t("till.login.pin")} value={pin} onChange={setPin} keypad />
      <div role="alert" className="form-error">{error}</div>
      <button type="submit" className="btn btn--primary till-btn" disabled={username.trim() === "" || !PIN_PATTERN.test(pin) || mutation.isPending}>
        {mutation.isPending ? t("till.login.submitting") : t("till.login.submit")}
      </button>
    </form>
  );
}
