import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, Outlet, useLocation } from "react-router-dom";
import { Dialog } from "../components/Dialog";
import { leaveSafely } from "../components/LeaveGuard";
import { OpsBanner } from "../features/ops/OpsBanner";
import { useAuth } from "./auth";
import { currentEntry, menuFor } from "./menu";
import { PendingLinesHost } from "./PendingLinesHost";

function Menu() {
  const { t } = useTranslation();
  const { can } = useAuth();
  const id = useId();
  const nav = useRef<HTMLElement>(null);
  const groups = menuFor(can);
  const { pathname } = useLocation();
  const current = currentEntry(groups.flatMap((g) => g.entries.map((e) => e.to)), pathname);
  // A long menu scrolls by itself: start where the page's own entry can be seen.
  useEffect(() => {
    nav.current?.querySelector(".active")?.scrollIntoView?.({ block: "nearest" });
  }, []);
  return (
    <nav ref={nav} className="menu" aria-label={t("nav.label")}>
      {groups.map((g) => (
        <div key={g.title} className="menu__group">
          <p id={id + g.title} className="menu__title">{t(g.title)}</p>
          <ul aria-labelledby={id + g.title}>
            {g.entries.map((e) => (
              <li key={e.to}>
                <Link
                  to={e.to}
                  className={e.to === current ? "nav-link active" : "nav-link"}
                  aria-current={e.to === current ? "page" : undefined}
                >
                  {t(e.label)}{e.badge}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </nav>
  );
}

/** The menu stands beside the page on a computer; on a phone a button opens it as a drawer (base.css
 *  shows one or the other). */
export function Shell() {
  const { t } = useTranslation();
  const { me, logout } = useAuth();
  const [open, setOpen] = useState(false);
  // Every navigation makes a new key, also one to the same page.
  const { key } = useLocation();
  useEffect(() => setOpen(false), [key]);
  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        {t("shell.skipToContent")}
      </a>
      <header className="shell__header">
        <button
          type="button"
          className="btn btn--quiet shell__menu-button"
          aria-haspopup="dialog"
          aria-expanded={open}
          onClick={(e) => {
            e.currentTarget.focus(); // Safari does not on a click, and the drawer gives focus back here
            setOpen(true);
          }}
        >
          <span aria-hidden="true">☰</span> {t("shell.menu")}
        </button>
        <span className="shell__brand">{t("app.name")}</span>
        <span className="shell__store" title={t("shell.store")} dir="auto">
          {me?.store.name}
        </span>
        <span className="shell__spacer" />
        <span className="shell__user" dir="auto">{me?.display_name}</span>
        <button type="button" className="btn btn--quiet" onClick={() => leaveSafely(() => void logout())}>
          {t("shell.signOut")}
        </button>
      </header>
      <div className="shell__side">
        <Menu />
      </div>
      <main id="main" className="shell__main" tabIndex={-1}>
        <OpsBanner />
        <PendingLinesHost />
        <Outlet />
      </main>
      {open && (
        <Dialog side title={t("shell.menu")} onClose={() => setOpen(false)}>
          <Menu />
        </Dialog>
      )}
    </div>
  );
}
