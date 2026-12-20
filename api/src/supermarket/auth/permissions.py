from enum import StrEnum


class Permission(StrEnum):
    CATALOGUE_VIEW = "catalogue.view"
    CATALOGUE_EDIT = "catalogue.edit"
    CATALOGUE_IMPORT = "catalogue.import"
    PRICES_EDIT = "prices.edit"
    TAX_MANAGE = "tax.manage"
    STOCK_VIEW = "stock.view"
    STOCK_RECORD_WASTE = "stock.record_waste"
    STOCK_ADJUST = "stock.adjust"
    USERS_MANAGE = "users.manage"
    ROLES_MANAGE = "roles.manage"
    AUDIT_VIEW = "audit.view"
    SETTINGS_MANAGE = "settings.manage"


P = Permission

DEFAULT_ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "cashier": frozenset({P.CATALOGUE_VIEW}),
    "supervisor": frozenset({P.CATALOGUE_VIEW, P.STOCK_VIEW}),
    "stock_clerk": frozenset({P.CATALOGUE_VIEW, P.STOCK_VIEW, P.STOCK_RECORD_WASTE}),
    "manager": frozenset(
        {
            P.CATALOGUE_VIEW,
            P.CATALOGUE_EDIT,
            P.CATALOGUE_IMPORT,
            P.PRICES_EDIT,
            P.STOCK_VIEW,
            P.STOCK_RECORD_WASTE,
            P.STOCK_ADJUST,
            P.AUDIT_VIEW,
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
