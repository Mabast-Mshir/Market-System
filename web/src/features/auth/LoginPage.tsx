import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { ApiError } from "../../api/client";
import { useAuth } from "../../app/auth";
import { errorMessage } from "../../i18n";
import { Field } from "../../components/Field";

export function LoginPage() {
  const { t } = useTranslation();
  const { login } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username, password);
    } catch (err) {
      setPassword("");
      setError(err instanceof ApiError ? errorMessage(err) : t("errors.internal_error"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login">
      <form className="card login__form" onSubmit={submit}>
        <h1>{t("login.title")}</h1>
        <div role="alert" className="login__error">
          {error}
        </div>
        <Field label={t("login.username")} invalid={error !== null}>
          {(props) => (
            <input {...props} autoComplete="username" autoFocus required value={username}
              onChange={(e) => setUsername(e.target.value)} />
          )}
        </Field>
        <Field label={t("login.password")} invalid={error !== null}>
          {(props) => (
            <input {...props} type="password" autoComplete="current-password" required value={password}
              onChange={(e) => setPassword(e.target.value)} />
          )}
        </Field>
        <button type="submit" className="btn btn--primary" disabled={busy}>
          {busy ? t("login.submitting") : t("login.submit")}
        </button>
      </form>
    </main>
  );
}
