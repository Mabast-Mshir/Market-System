import { useTranslation } from "react-i18next";
import { NavLink, Outlet } from "react-router-dom";
import { OpsBanner } from "../features/ops/OpsBanner";
import { useAuth } from "./auth";

export const NAV_ITEMS = [
  { to: "/products", label: "nav.products", permission: "catalogue.view" },
  { to: "/promotions", label: "nav.promotions", permission: "promotions.manage" },
  { to: "/price-lists", label: "nav.priceLists", permission: "prices.edit" },
  { to: "/prices/upcoming", label: "nav.upcomingPrices", permission: "catalogue.view" },
  { to: "/labels/shelf", label: "nav.shelfLabels", permission: "catalogue.view" },
  { to: "/labels/markdowns", label: "nav.markdowns", permission: "markdowns.create" },
  { to: "/import", label: "nav.import", permission: "catalogue.import" },
  { to: "/customers", label: "nav.customers", permission: "customers.view" },
  { to: "/gift-cards/batches", label: "nav.giftCards", permission: "gift_cards.manage" },
  { to: "/gift-cards/lookup", label: "nav.cardLookup", permission: "gift_cards.manage" },
  { to: "/stock", label: "nav.stock", permission: "stock.view" },
  { to: "/users", label: "nav.users", permission: "users.manage" },
  { to: "/roles", label: "nav.roles", permission: "roles.manage" },
  { to: "/tills", label: "nav.tills", permission: "tills.manage" },
  { to: "/shifts", label: "nav.openShifts", permission: "shifts.force_close" },
  { to: "/reports/z", label: "nav.zReport", permission: "reports.view" },
  { to: "/reports/stored-value", label: "nav.moneyOwed", permission: "reports.view" },
  { to: "/sales/manual", label: "nav.manualSales", permission: "sales.manual_entry" },
  { to: "/settings/checkout", label: "nav.checkoutSettings", permission: "settings.manage" },
] as const;

export function Shell() {
  const { t } = useTranslation();
  const { me, can, logout } = useAuth();
  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        {t("shell.skipToContent")}
      </a>
      <header className="shell__header">
        <span className="shell__brand">{t("app.name")}</span>
        <span className="shell__store" title={t("shell.store")}>
          {me?.store.name}
        </span>
        <span className="shell__spacer" />
        <span className="shell__user">{me?.display_name}</span>
        <button type="button" className="btn btn--quiet" onClick={() => void logout()}>
          {t("shell.signOut")}
        </button>
      </header>
      <nav className="shell__nav" aria-label={t("nav.label")}>
        {NAV_ITEMS.filter((i) => can(i.permission)).map((i) => (
          <NavLink key={i.to} to={i.to} className="nav-link">
            {t(i.label)}
          </NavLink>
        ))}
      </nav>
      <main id="main" className="shell__main" tabIndex={-1}>
        <OpsBanner />
        <Outlet />
      </main>
    </div>
  );
}
