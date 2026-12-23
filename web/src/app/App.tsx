import type { ReactElement } from "react";
import { useTranslation } from "react-i18next";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { TillApp } from "../features/till/TillApp";
import { LoginPage } from "../features/auth/LoginPage";
import { CustomerDetailPage } from "../features/customers/CustomerDetailPage";
import { CustomerListPage } from "../features/customers/CustomerListPage";
import { ImportPage } from "../features/import/ImportPage";
import { MarkdownPage } from "../features/labels/MarkdownPage";
import { ShelfLabelsPage } from "../features/labels/ShelfLabelsPage";
import { CardLookupPage } from "../features/stored-value/CardLookupPage";
import { GiftCardBatchesPage } from "../features/stored-value/GiftCardBatchesPage";
import { StoredValueReportPage } from "../features/stored-value/StoredValueReportPage";
import { PriceListPage } from "../features/price-lists/PriceListPage";
import { UpcomingPricesPage } from "../features/price-lists/UpcomingPricesPage";
import { PromotionEditor } from "../features/promotions/PromotionEditor";
import { PromotionListPage } from "../features/promotions/PromotionListPage";
import { ProductDetailPage } from "../features/products/ProductDetailPage";
import { ProductListPage } from "../features/products/ProductListPage";
import { CheckoutSettingsPage } from "../features/tills/CheckoutSettingsPage";
import { TillsPage } from "../features/tills/TillsPage";
import { RolesPage } from "../features/users/RolesPage";
import { UsersPage } from "../features/users/UsersPage";
import { ManualSalePage } from "../features/manual-sales/ManualSalePage";
import { OpenShiftsPage } from "../features/shifts/OpenShiftsPage";
import { ZReportPage } from "../features/reports/ZReportPage";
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
  "/promotions": <PromotionListPage />,
  "/price-lists": <PriceListPage />,
  "/prices/upcoming": <UpcomingPricesPage />,
  "/labels/markdowns": <MarkdownPage />,
  "/labels/shelf": <ShelfLabelsPage />,
  "/customers": <CustomerListPage />,
  "/import": <ImportPage />,
  "/gift-cards/batches": <GiftCardBatchesPage />,
  "/gift-cards/lookup": <CardLookupPage />,
  "/reports/stored-value": <StoredValueReportPage />,
  "/stock": <StockPage />,
  "/users": <UsersPage />,
  "/roles": <RolesPage />,
  "/tills": <TillsPage />,
  "/shifts": <OpenShiftsPage />,
  "/reports/z": <ZReportPage />,
  "/sales/manual": <ManualSalePage />,
  "/settings/checkout": <CheckoutSettingsPage />,
};

/** The back office: sign-in gate, then the Shell with its pages. */
function BackOffice() {
  const { t } = useTranslation();
  const { me, loading, can } = useAuth();
  if (loading) return <p className="center-note" role="status">{t("app.loading")}</p>;
  if (!me) return <LoginPage />;
  const first = NAV_ITEMS.find((i) => can(i.permission));
  return (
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
        {can("promotions.manage") && <Route path="/promotions/new" element={<PromotionEditor />} />}
        {can("promotions.manage") && <Route path="/promotions/:id" element={<PromotionEditor />} />}
        {can("customers.view") && <Route path="/customers/:id" element={<CustomerDetailPage />} />}
        <Route path="*" element={first ? <Navigate to={first.to} replace /> : <ComingSoon />} />
      </Route>
    </Routes>
  );
}

/** `/till/*` is the till app (its own PIN sign-in, no Shell); everything else is the back office. */
export function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/till/*" element={<TillApp />} />
        <Route path="*" element={<BackOffice />} />
      </Routes>
    </BrowserRouter>
  );
}
