import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import { setSessionExpiredHandler } from "../../api/queryClient";
import { initI18n } from "../../i18n";
import { apiErrorText } from "../../lib/errors";
import { ApprovalHost } from "./ApprovalDialog";
import { deviceKey, useCurrentShift, useTillSettings, type Device } from "./api";
import { CashMovementDialog } from "./CashMovementDialog";
import { TILL_KEYS } from "./keys";
import { LockScreen } from "./LockScreen";
import { ShiftClose } from "./ShiftClose";
import { ShiftOpen } from "./ShiftOpen";
import { TillLogin } from "./TillLogin";
import { TillSessionContext, useIdleLock, useTillMoney, useTillSession, useTillSessionState, type TillSession } from "./useTillSession";
import "./till.css";

function useNow(intervalMs: number): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
  return now;
}

function useOnline(): boolean {
  const [online, setOnline] = useState(() => navigator.onLine);
  useEffect(() => {
    const on = () => setOnline(true);
    const off = () => setOnline(false);
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    return () => {
      window.removeEventListener("online", on);
      window.removeEventListener("offline", off);
    };
  }, []);
  return online;
}

function TillHeader({ device, cashier, onSignOut }: { device: Device | null; cashier: string | null; onSignOut: (() => void) | null }) {
  const { t, i18n } = useTranslation();
  const now = useNow(15_000);
  const online = useOnline();
  const clock = new Intl.DateTimeFormat(i18n.language, { hour: "2-digit", minute: "2-digit" }).format(now);
  return (
    <header className="till-header">
      <strong className="till-header__code" dir="ltr" title={device?.till.name}>{device?.till.code}</strong>
      <span className="till-header__cashier">{cashier ?? t("till.header.notSignedIn")}</span>
      <span className="till-header__spacer" />
      <time className="till-header__clock" data-testid="till-clock" dir="ltr" dateTime={now.toISOString()}>{clock}</time>
      {onSignOut && (
        <button type="button" className="btn btn--quiet till-header__signout" onClick={onSignOut}>{t("till.header.signOut")}</button>
      )}
      <span role="img" aria-label={online ? t("till.header.online") : t("till.header.offline")}
        className={`till-dot ${online ? "till-dot--on" : "till-dot--off"}`} />
    </header>
  );
}

/** The signed-in till: the shift gate, and the place the selling screen will plug into (Task 14). */
function TillHome() {
  const { t, i18n } = useTranslation();
  const { user } = useTillSession();
  const navigate = useNavigate();
  const money = useTillMoney();
  const shift = useCurrentShift(true);
  const [cashOpen, setCashOpen] = useState(false);
  const hasShift = Boolean(shift.data);

  // F10 opens the cash movement dialog (Escape is handled by the Dialog itself).
  useEffect(() => {
    if (!hasShift) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "F10" && !document.querySelector('[role="dialog"]')) {
        e.preventDefault();
        setCashOpen(true);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [hasShift]);

  if (shift.isPending) return <p role="status" className="center-note">{t("till.loading")}</p>;
  if (shift.isError) {
    if (shift.error instanceof ApiError && shift.error.status === 401) return <p role="status" className="center-note">{t("till.loading")}</p>;
    return <p role="alert" className="form-error">{apiErrorText(shift.error)}</p>;
  }
  if (!shift.data) return <ShiftOpen />;
  const time = new Intl.DateTimeFormat(i18n.language, { dateStyle: "short", timeStyle: "short", timeZone: user?.store.timezone }).format(new Date(shift.data.opened_at));
  return (
    <div className="till-home">
      <section className="till-card" aria-labelledby="till-shift-title">
        <h1 id="till-shift-title">{t("till.home.shift")}</h1>
        <p>{t("till.home.openedAt", { time })}</p>
        <p>{t("till.home.float", { amount: money(shift.data.opening_float_minor) })}</p>
        <p className="center-note">{t("till.home.selling")}</p>
        <div className="toolbar">
          <button type="button" className="btn till-btn" aria-keyshortcuts="F10" onClick={() => setCashOpen(true)}>
            {t("till.home.cashMovement")} <kbd dir="ltr" aria-hidden="true">F10</kbd>
          </button>
          <button type="button" className="btn till-btn" onClick={() => navigate("/till/close")}>{t("till.home.closeShift")}</button>
        </div>
      </section>
      <section className="till-card" aria-label={t("till.home.keys")}>
        <ul className="till-keys">
          {TILL_KEYS.map((k) => (
            <li key={k.key}>
              <kbd dir="ltr">{k.key}</kbd> {t(k.labelKey)}
            </li>
          ))}
        </ul>
      </section>
      {cashOpen && <CashMovementDialog onClose={() => setCashOpen(false)} />}
    </div>
  );
}

function TillBody() {
  const session = useTillSession();
  const { user, restoring, locked, lock } = session;
  const { t } = useTranslation();
  const settings = useTillSettings(Boolean(user));
  useIdleLock(settings.data?.till_idle_lock_minutes, Boolean(user) && !locked, lock);

  if (restoring) return <p role="status" className="center-note">{t("till.loading")}</p>;
  return (
    <>
      {user ? (
        <Routes>
          <Route index element={<TillHome />} />
          <Route path="close" element={<ShiftClose />} />
          <Route path="*" element={<Navigate to="/till" replace />} />
        </Routes>
      ) : (
        <TillLogin />
      )}
      {user && locked && <LockScreen />}
    </>
  );
}

function NotATill() {
  const { t } = useTranslation();
  return (
    <main className="till-card till-notatill">
      <h1>{t("till.notATill.title")}</h1>
      <p>{t("till.notATill.body")}</p>
      <a className="btn btn--primary till-btn" href="/">{t("till.notATill.back")}</a>
    </main>
  );
}

/** The `/till/*` app: rendered outside the back-office Shell, with its own sign-in. */
export function TillApp() {
  const { t } = useTranslation();
  const device = useQuery({ queryKey: deviceKey, queryFn: () => apiFetch<Device>("/api/till/device"), staleTime: Infinity, retry: false });
  const state = useTillSessionState(device.isSuccess);
  const locale = device.data?.store.default_locale;
  useEffect(() => {
    if (locale) void initI18n(locale);
  }, [locale]);

  // Any 401 from a till call locks the screen (keeping the username) instead of signing out.
  const { lock } = state;
  useEffect(() => setSessionExpiredHandler(lock, 10), [lock]);

  const session = useMemo<TillSession | null>(() => (device.data ? { ...state, device: device.data } : null), [state, device.data]);

  if (device.isPending) return <p role="status" className="center-note">{t("till.loading")}</p>;
  if (device.isError || !session) {
    if (device.error instanceof ApiError && device.error.code === "not_a_till") return <NotATill />;
    return (
      <main className="till-card">
        <p role="alert" className="form-error">{t("till.loadFailed")}: {apiErrorText(device.error)}</p>
        <button type="button" className="btn till-btn" onClick={() => void device.refetch()}>{t("till.retry")}</button>
      </main>
    );
  }
  return (
    <TillSessionContext.Provider value={session}>
      <ApprovalHost locked={state.locked}>
        <div className="till">
          <TillHeader device={session.device} cashier={state.user?.display_name ?? null}
            onSignOut={state.user ? () => void state.signOut() : null} />
          <main className="till-main">
            <TillBody />
          </main>
        </div>
      </ApprovalHost>
    </TillSessionContext.Provider>
  );
}
