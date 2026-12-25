import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useBlocker } from "react-router-dom";
import { Dialog } from "./Dialog";

type Go = () => void;
let guard: ((go: Go) => void) | null = null;

/** For what leaves the page without going to another address (signing out). */
export function leaveSafely(go: Go): void {
  if (guard) guard(go);
  else go();
}

/**
 * While `unsaved` holds, leaving the page asks first: following a link, the browser's Back button,
 * signing out, and (in the browser's own words) closing or reloading the tab. When all is saved
 * while it asks, the user goes on to where they were heading. `question` belongs on the page.
 */
export function useLeaveGuard(unsaved: boolean): {
  question: ReactNode;
  /** All is saved and the page itself wants to move on. False if the user is already leaving. */
  release: () => boolean;
} {
  const { t } = useTranslation();
  const [waiting, setWaiting] = useState<{ go: Go } | null>(null);
  const released = useRef(false);
  const on = useRef(unsaved);
  on.current = unsaved;
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      on.current && !released.current && currentLocation.pathname !== nextLocation.pathname,
  );
  const asking = blocker.state === "blocked" || waiting !== null;

  useEffect(() => {
    if (!unsaved) return;
    const unload = (e: BeforeUnloadEvent) => e.preventDefault();
    const ask = (go: Go) => (released.current ? go() : setWaiting({ go }));
    window.addEventListener("beforeunload", unload);
    guard = ask;
    return () => {
      window.removeEventListener("beforeunload", unload);
      if (guard === ask) guard = null;
    };
  }, [unsaved]);

  const leave = () => {
    setWaiting(null);
    if (waiting) waiting.go();
    else if (blocker.state === "blocked") blocker.proceed();
  };
  const stay = () => {
    setWaiting(null);
    if (blocker.state === "blocked") blocker.reset();
  };
  const now = useRef({ asking, leave });
  now.current = { asking, leave };
  useEffect(() => {
    if (!unsaved && asking) now.current.leave();
  }, [unsaved, asking]);
  const release = useCallback(() => {
    released.current = true;
    if (!now.current.asking) return true;
    now.current.leave();
    return false;
  }, []);

  const question = asking && unsaved ? (
    <Dialog title={t("leave.title")} onClose={stay}>
      <p>{t("leave.text")}</p>
      <div className="toolbar">
        <button type="button" className="btn btn--primary" data-autofocus onClick={stay}>{t("leave.stay")}</button>
        <button type="button" className="btn" onClick={leave}>{t("leave.go")}</button>
      </div>
    </Dialog>
  ) : null;
  return { question, release };
}
