import { useEffect, useRef, useState } from "react";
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
 * While `when` holds, leaving the page asks first: following a link, the browser's Back button,
 * signing out, and (in the browser's own words) closing or reloading the tab.
 * `passes` lets the page itself move on, once what was typed is saved.
 */
export function LeaveGuard({ when, passes }: { when: boolean; passes: { current: boolean } }) {
  const { t } = useTranslation();
  const [waiting, setWaiting] = useState<{ go: Go } | null>(null);
  const on = useRef(when);
  on.current = when;
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      on.current && !passes.current && currentLocation.pathname !== nextLocation.pathname,
  );

  useEffect(() => {
    if (!when) return;
    const unload = (e: BeforeUnloadEvent) => e.preventDefault();
    const ask = (go: Go) => setWaiting({ go });
    window.addEventListener("beforeunload", unload);
    guard = ask;
    return () => {
      window.removeEventListener("beforeunload", unload);
      if (guard === ask) guard = null;
    };
  }, [when]);

  if (blocker.state !== "blocked" && !waiting) return null;
  const stay = () => {
    setWaiting(null);
    if (blocker.state === "blocked") blocker.reset();
  };
  const leave = () => {
    setWaiting(null);
    if (blocker.state === "blocked") blocker.proceed();
    else waiting?.go();
  };
  return (
    <Dialog title={t("leave.title")} onClose={stay}>
      <p>{t("leave.text")}</p>
      <div className="toolbar">
        <button type="button" className="btn btn--primary" data-autofocus onClick={stay}>{t("leave.stay")}</button>
        <button type="button" className="btn" onClick={leave}>{t("leave.go")}</button>
      </div>
    </Dialog>
  );
}
