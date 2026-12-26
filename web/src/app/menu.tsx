import type { ReactElement } from "react";
import { CountListPage } from "../features/counts/CountListPage";
import { COUNT_READ } from "../features/counts/types";
import { CustomerListPage } from "../features/customers/CustomerListPage";
import { GoodsInListPage } from "../features/goods-in/GoodsInListPage";
import { SupplierReturnListPage } from "../features/goods-in/SupplierReturnListPage";
import { ImportPage } from "../features/import/ImportPage";
import { MarkdownPage } from "../features/labels/MarkdownPage";
import { ShelfLabelsPage } from "../features/labels/ShelfLabelsPage";
import { ManualSalePage } from "../features/manual-sales/ManualSalePage";
import { PriceListPage } from "../features/price-lists/PriceListPage";
import { UpcomingPricesPage } from "../features/price-lists/UpcomingPricesPage";
import { CategoriesPage } from "../features/products/CategoriesPage";
import { ProductListPage } from "../features/products/ProductListPage";
import { PromotionListPage } from "../features/promotions/PromotionListPage";
import { OrderListPage } from "../features/purchasing/OrderListPage";
import { SuggestionsPage } from "../features/purchasing/SuggestionsPage";
import { ORDER_READ } from "../features/purchasing/types";
import { ZReportPage } from "../features/reports/ZReportPage";
import { OpenShiftsPage } from "../features/shifts/OpenShiftsPage";
import { EXPIRY, WASTE } from "../features/stock/expiry";
import { ExpiryBadge } from "../features/stock/ExpiryBadge";
import { ExpiryPage } from "../features/stock/ExpiryPage";
import { COUNTS, StockPage } from "../features/stock/StockPage";
import { WastePage } from "../features/stock/WastePage";
import { CardLookupPage } from "../features/stored-value/CardLookupPage";
import { GiftCardBatchesPage } from "../features/stored-value/GiftCardBatchesPage";
import { StoredValueReportPage } from "../features/stored-value/StoredValueReportPage";
import { SupplierListPage } from "../features/suppliers/SupplierListPage";
import { SupplyImportPage } from "../features/suppliers/SupplyImportPage";
import { SUPPLIER_READ } from "../features/suppliers/types";
import { CheckoutSettingsPage } from "../features/tills/CheckoutSettingsPage";
import { TillsPage } from "../features/tills/TillsPage";
import { RolesPage } from "../features/users/RolesPage";
import { UsersPage } from "../features/users/UsersPage";

type Can = (permission: string) => boolean;

/** The permission a page needs, several of which any will do, or `all` of several. */
export type Need = string | readonly string[] | { all: readonly string[] };
export type MenuEntry = { to: string; label: string; permission: Need; page: ReactElement;
  /** Beside the label: something that needs a look. */
  badge?: ReactElement;
};
export type MenuGroup = { title: string; entries: readonly MenuEntry[] };

/** The back office's menu and the pages it leads to: a line here adds both the link and the route. */
export const MENU: readonly MenuGroup[] = [
  {
    title: "nav.group.catalogue",
    entries: [
      { to: "/products", label: "nav.products", permission: "catalogue.view", page: <ProductListPage /> },
      { to: "/categories", label: "nav.categories", permission: { all: ["catalogue.view", "catalogue.edit"] }, page: <CategoriesPage /> },
      { to: "/import", label: "nav.import", permission: "catalogue.import", page: <ImportPage /> },
    ],
  },
  {
    title: "nav.group.prices",
    entries: [
      { to: "/promotions", label: "nav.promotions", permission: "promotions.manage", page: <PromotionListPage /> },
      { to: "/price-lists", label: "nav.priceLists", permission: "prices.edit", page: <PriceListPage /> },
      { to: "/prices/upcoming", label: "nav.upcomingPrices", permission: "catalogue.view", page: <UpcomingPricesPage /> },
      { to: "/labels/shelf", label: "nav.shelfLabels", permission: "catalogue.view", page: <ShelfLabelsPage /> },
      { to: "/labels/markdowns", label: "nav.markdowns", permission: "markdowns.create", page: <MarkdownPage /> },
    ],
  },
  {
    title: "nav.group.stock",
    entries: [
      { to: "/stock", label: "nav.stock", permission: "stock.view", page: <StockPage opens={opens} /> },
      { to: EXPIRY, label: "nav.expiry", permission: "stock.view", page: <ExpiryPage />, badge: <ExpiryBadge /> },
      { to: COUNTS, label: "nav.counts", permission: COUNT_READ, page: <CountListPage /> },
      { to: WASTE, label: "nav.waste", permission: "stock.record_waste", page: <WastePage /> },
    ],
  },
  {
    title: "nav.group.buying",
    entries: [
      { to: "/orders", label: "nav.orders", permission: ORDER_READ, page: <OrderListPage /> },
      { to: "/goods-in", label: "nav.goodsIn", permission: "goods_in.receive", page: <GoodsInListPage /> },
      { to: "/suggestions", label: "nav.suggestions", permission: "purchase_orders.manage", page: <SuggestionsPage /> },
      { to: "/suppliers", label: "nav.suppliers", permission: SUPPLIER_READ, page: <SupplierListPage /> },
      { to: "/supplier-returns", label: "nav.supplierReturns", permission: "supplier_returns.manage", page: <SupplierReturnListPage /> },
      { to: "/supply/import", label: "nav.supplyImport", permission: "suppliers.manage", page: <SupplyImportPage /> },
    ],
  },
  {
    title: "nav.group.customers",
    entries: [
      { to: "/customers", label: "nav.customers", permission: "customers.view", page: <CustomerListPage /> },
      { to: "/gift-cards/batches", label: "nav.giftCards", permission: "gift_cards.manage", page: <GiftCardBatchesPage /> },
      { to: "/gift-cards/lookup", label: "nav.cardLookup", permission: "gift_cards.manage", page: <CardLookupPage /> },
    ],
  },
  {
    title: "nav.group.reports",
    entries: [
      { to: "/reports/z", label: "nav.zReport", permission: "reports.view", page: <ZReportPage /> },
      { to: "/reports/stored-value", label: "nav.moneyOwed", permission: "reports.view", page: <StoredValueReportPage /> },
      { to: "/shifts", label: "nav.openShifts", permission: "shifts.force_close", page: <OpenShiftsPage /> },
      { to: "/sales/manual", label: "nav.manualSales", permission: "sales.manual_entry", page: <ManualSalePage /> },
    ],
  },
  {
    title: "nav.group.settings",
    entries: [
      { to: "/users", label: "nav.users", permission: "users.manage", page: <UsersPage /> },
      { to: "/roles", label: "nav.roles", permission: "roles.manage", page: <RolesPage /> },
      { to: "/tills", label: "nav.tills", permission: "tills.manage", page: <TillsPage /> },
      { to: "/settings/checkout", label: "nav.checkoutSettings", permission: "settings.manage", page: <CheckoutSettingsPage /> },
    ],
  },
];

export function allowed(can: Can, need: Need): boolean {
  if (typeof need === "string") return can(need);
  return "all" in need ? need.all.every(can) : need.some(can);
}

/** Whether there is such a page, and this user may open it: for links from one page to another. */
export function opens(can: Can, to: string): boolean {
  return MENU.some((g) => g.entries.some((e) => e.to === to && allowed(can, e.permission)));
}

/** The entry a page belongs to: the longest address that is the page's own or lies above it. */
export function currentEntry(addresses: readonly string[], path: string): string | undefined {
  return addresses
    .filter((to) => path === to || path.startsWith(`${to}/`))
    .reduce<string | undefined>((best, to) => (best && best.length >= to.length ? best : to), undefined);
}

/** The groups with the entries this user may open; a group without any is left out. */
export function menuFor(can: Can): MenuGroup[] {
  return MENU.map((g) => ({ ...g, entries: g.entries.filter((e) => allowed(can, e.permission)) }))
    .filter((g) => g.entries.length > 0);
}
