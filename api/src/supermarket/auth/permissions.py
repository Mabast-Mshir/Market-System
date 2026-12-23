from enum import StrEnum


class Permission(StrEnum):
    CATALOGUE_VIEW = "catalogue.view"
    CATALOGUE_EDIT = "catalogue.edit"
    CATALOGUE_IMPORT = "catalogue.import"
    PRICES_EDIT = "prices.edit"
    PROMOTIONS_MANAGE = "promotions.manage"
    MARKDOWNS_CREATE = "markdowns.create"
    TAX_MANAGE = "tax.manage"
    STOCK_VIEW = "stock.view"
    STOCK_RECORD_WASTE = "stock.record_waste"
    STOCK_ADJUST = "stock.adjust"
    USERS_MANAGE = "users.manage"
    ROLES_MANAGE = "roles.manage"
    AUDIT_VIEW = "audit.view"
    SETTINGS_MANAGE = "settings.manage"
    TILL_SELL = "till.sell"
    TILL_VOID_BASKET = "till.void_basket"
    TILL_PRICE_OVERRIDE = "till.price_override"
    TILL_NO_SALE = "till.no_sale"
    TILL_CASH_MOVEMENT = "till.cash_movement"
    REFUNDS_ISSUE = "refunds.issue"
    REFUNDS_NO_RECEIPT = "refunds.no_receipt"
    REFUNDS_LARGE = "refunds.large"
    REPORTS_VIEW = "reports.view"
    SALES_MANUAL_ENTRY = "sales.manual_entry"
    TILLS_MANAGE = "tills.manage"
    SHIFTS_FORCE_CLOSE = "shifts.force_close"
    CUSTOMERS_VIEW = "customers.view"
    CUSTOMERS_MANAGE = "customers.manage"
    CUSTOMERS_ENROL = "customers.enrol"
    GIFT_CARDS_MANAGE = "gift_cards.manage"


P = Permission

_CASHIER = {P.CATALOGUE_VIEW, P.TILL_SELL, P.CUSTOMERS_ENROL}
_SUPERVISOR = _CASHIER | {
    P.STOCK_VIEW,
    P.TILL_VOID_BASKET,
    P.TILL_PRICE_OVERRIDE,
    P.TILL_NO_SALE,
    P.TILL_CASH_MOVEMENT,
    P.REFUNDS_ISSUE,
    P.REFUNDS_NO_RECEIPT,
    P.SHIFTS_FORCE_CLOSE,  # back office only: never in TILL_SESSION_PERMISSIONS
    P.MARKDOWNS_CREATE,  # back office only
    P.CUSTOMERS_VIEW,  # back office only
}

# A PIN-only till session is a weak credential: it gets only these permissions, whatever
# the role holds. Back-office work (users, roles, prices, stock, ...) needs a password session.
TILL_SESSION_PERMISSIONS = frozenset(
    {
        P.TILL_SELL,
        P.TILL_VOID_BASKET,
        P.TILL_PRICE_OVERRIDE,
        P.TILL_NO_SALE,
        P.TILL_CASH_MOVEMENT,
        P.REFUNDS_ISSUE,
        P.REFUNDS_NO_RECEIPT,
        P.REFUNDS_LARGE,
        P.REPORTS_VIEW,
        P.CATALOGUE_VIEW,
        P.CUSTOMERS_ENROL,
    }
)

DEFAULT_ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "cashier": frozenset(_CASHIER),
    "supervisor": frozenset(_SUPERVISOR),
    "stock_clerk": frozenset(
        {P.CATALOGUE_VIEW, P.STOCK_VIEW, P.STOCK_RECORD_WASTE, P.MARKDOWNS_CREATE}
    ),
    "manager": frozenset(
        _SUPERVISOR
        | {
            P.CATALOGUE_EDIT,
            P.CATALOGUE_IMPORT,
            P.PRICES_EDIT,
            P.PROMOTIONS_MANAGE,
            P.STOCK_RECORD_WASTE,
            P.STOCK_ADJUST,
            P.AUDIT_VIEW,
            P.REFUNDS_LARGE,
            P.REPORTS_VIEW,
            P.SALES_MANUAL_ENTRY,
            P.CUSTOMERS_MANAGE,
            P.GIFT_CARDS_MANAGE,
        }
    ),
    "admin": frozenset(Permission),
}

ROLE_NAMES: dict[str, str] = {
    "cashier": "Cashier",
    "supervisor": "Supervisor",
    "stock_clerk": "Stock clerk",
    "manager": "Manager",
    "admin": "Administrator",
}

# R37b: the admin role always holds every permission; its set cannot be edited.
ADMIN_ROLE = "admin"
ADMIN_PERMISSIONS = frozenset(str(p) for p in Permission)
