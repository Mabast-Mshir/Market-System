import type { ReactElement } from "react";
import { useTranslation } from "react-i18next";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { LoginPage } from "../features/auth/LoginPage";
import { ImportPage } from "../features/import/ImportPage";
import { ProductDetailPage } from "../features/products/ProductDetailPage";
import { ProductListPage } from "../features/products/ProductListPage";
import { CheckoutSettingsPage } from "../features/tills/CheckoutSettingsPage";
import { TillsPage } from "../features/tills/TillsPage";
import { RolesPage } from "../features/users/RolesPage";
import { UsersPage } from "../features/users/UsersPage";
import { StockPage } from "../features/stock/StockPage";
import { useAuth } from "./auth";
import { NAV_ITEMS, Shell } from "./Shell";

/** Fallback for a signed-in user whose role has no screens. */
function ComingSoon() {
  const { t } = useTranslation();
  return <p>{t("app.comingSoon")}</p>;
}

const PAGES: Record<string, ReactElement> = {
  "/products": <ProductListPage />,
  "/import": <ImportPage />,
  "/stock": <StockPage />,
  "/users": <UsersPage />,
  "/roles": <RolesPage />,
  "/tills": <TillsPage />,
  "/settings/checkout": <CheckoutSettingsPage />,
};

export function App() {
  const { t } = useTranslation();
  const { me, loading, can } = useAuth();
  if (loading) return <p className="center-note" role="status">{t("app.loading")}</p>;
  if (!me) return <LoginPage />;
  const first = NAV_ITEMS.find((i) => can(i.permission));
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<Shell />}>
          {NAV_ITEMS.filter((i) => can(i.permission)).map((i) => (
            <Route key={i.to} path={i.to} element={PAGES[i.to] ?? <ComingSoon />} />
          ))}
          {can("catalogue.view") && <Route path="/products/:id" element={<ProductDetailPage />} />}
          {can("catalogue.view") && (
            <Route
              path="/products/new"
              element={can("catalogue.edit") ? <ProductDetailPage /> : <Navigate to="/products" replace />}
            />
          )}
          <Route path="*" element={first ? <Navigate to={first.to} replace /> : <ComingSoon />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
