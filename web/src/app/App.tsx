import { useState } from "react";
import { useTranslation } from "react-i18next";
import { createBrowserRouter, Navigate, Route, RouterProvider, Routes } from "react-router-dom";
import { TillApp } from "../features/till/TillApp";
import { LoginPage } from "../features/auth/LoginPage";
import { CountPage } from "../features/counts/CountPage";
import { NewCountPage } from "../features/counts/NewCountPage";
import { COUNT, COUNT_READ } from "../features/counts/types";
import { CustomerDetailPage } from "../features/customers/CustomerDetailPage";
import { DifferencesPage } from "../features/goods-in/DifferencesPage";
import { ReceivePage } from "../features/goods-in/ReceivePage";
import { StartReceiptPage } from "../features/goods-in/StartReceiptPage";
import { SupplierReturnPage } from "../features/goods-in/SupplierReturnPage";
import { PromotionEditor } from "../features/promotions/PromotionEditor";
import { ProductDetailPage } from "../features/products/ProductDetailPage";
import { OrderPage } from "../features/purchasing/OrderPage";
import { ORDER_READ } from "../features/purchasing/types";
import { COUNTS } from "../features/stock/StockPage";
import { SupplierPage } from "../features/suppliers/SupplierPage";
import { SUPPLIER_READ } from "../features/suppliers/types";
import { useAuth } from "./auth";
import { allowed, menuFor } from "./menu";
import { PageFailed } from "./PageFailed";
import { Shell } from "./Shell";

/** Fallback for a signed-in user whose role has no screens. */
function ComingSoon() {
  const { t } = useTranslation();
  return <p>{t("app.comingSoon")}</p>;
}

/** Nobody was signed out: the server just does not answer. The page tries again by itself. */
function Unreachable({ onRetry }: { onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <main className="login">
      <div className="card login__form" role="status">
        <h1>{t("unreachable.title")}</h1>
        <p>{t("unreachable.text")}</p>
        <button type="button" className="btn btn--primary" onClick={onRetry}>{t("unreachable.retry")}</button>
      </div>
    </main>
  );
}

/** The back office: sign-in gate, then the Shell with its pages. */
function BackOffice() {
  const { t } = useTranslation();
  const { me, loading, unreachable, can } = useAuth();
  if (loading) return <p className="center-note" role="status">{t("app.loading")}</p>;
  if (!me && unreachable) return <Unreachable onRetry={unreachable.retry} />;
  if (!me) return <LoginPage />;
  const entries = menuFor(can).flatMap((g) => g.entries);
  return (
    <Routes>
      <Route element={<Shell />}>
        {entries.map((e) => <Route key={e.to} path={e.to} element={e.page} />)}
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
        {allowed(can, SUPPLIER_READ) && <Route path="/suppliers/:id" element={<SupplierPage />} />}
        {allowed(can, SUPPLIER_READ) && (
          <Route
            path="/suppliers/new"
            element={can("suppliers.manage") ? <SupplierPage /> : <Navigate to="/suppliers" replace />}
          />
        )}
        {allowed(can, ORDER_READ) && <Route path="/orders/:id" element={<OrderPage />} />}
        {allowed(can, ORDER_READ) && (
          <Route
            path="/orders/new"
            element={can("purchase_orders.manage") ? <OrderPage /> : <Navigate to="/orders" replace />}
          />
        )}
        {can("goods_in.receive") && <Route path="/goods-in/new" element={<StartReceiptPage />} />}
        {can("goods_in.receive") && <Route path="/goods-in/:id" element={<ReceivePage />} />}
        {can("goods_in.receive") && <Route path="/goods-in/:id/differences" element={<DifferencesPage />} />}
        {can("supplier_returns.manage") && <Route path="/supplier-returns/:id" element={<SupplierReturnPage />} />}
        {can("supplier_returns.manage") && <Route path="/supplier-returns/new" element={<SupplierReturnPage />} />}
        {allowed(can, COUNT_READ) && <Route path={`${COUNTS}/:id`} element={<CountPage />} />}
        {allowed(can, COUNT_READ) && <Route path={`${COUNTS}/new`} element={can(COUNT) ? <NewCountPage /> : <Navigate to={COUNTS} replace />} />}
        <Route path="*" element={entries.length > 0 ? <Navigate to={entries[0].to} replace /> : <ComingSoon />} />
      </Route>
    </Routes>
  );
}

/** `/till/*` is the till app (its own PIN sign-in, no Shell); everything else is the back office. */
function Pages() {
  return (
    <Routes>
      <Route path="/till/*" element={<TillApp />} />
      <Route path="*" element={<BackOffice />} />
    </Routes>
  );
}

/** A data router with one route: only such a router can hold a navigation back (LeaveGuard). */
export function App() {
  const [router] = useState(() => createBrowserRouter([{ path: "*", element: <Pages />, errorElement: <PageFailed /> }]));
  return <RouterProvider router={router} />;
}
