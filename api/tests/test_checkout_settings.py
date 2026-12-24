import pytest
from factories import make_store
from sqlalchemy import select

from supermarket.audit.models import AuditLog
from supermarket.checkout.settings_models import CheckoutSettings

URL = "/api/settings/checkout"
CASH = {"code": "cash", "kind": "cash", "label": {"en": "Cash"}}


def test_store_creation_adds_default_settings(db, clock):
    store = make_store(db, clock)
    row = db.get(CheckoutSettings, store.id)
    assert row.tax_rounding == "half_up" and row.cash_rounding_minor == 1
    assert row.denominations == [] and row.refund_limit_minor is None
    assert [t["code"] for t in row.tenders] == ["cash", "card"]
    assert row.price_override_max_bp == 5000 and row.blind_close is True
    assert row.till_idle_lock_minutes == 5 and row.scale_layouts == []
    assert (row.reorder_sales_days, row.reorder_cover_days) == (28, 7)


def test_get_allowed_for_cashier_but_put_needs_settings_manage(client_as):
    cashier = client_as("cashier")
    r = cashier.get(URL)
    assert r.status_code == 200 and r.json()["tenders"][1]["requires_reference"] is True
    assert cashier.put(URL, json={"blind_close": False}).status_code == 403
    assert client_as("stock_clerk").get(URL).status_code == 403
    assert client_as("admin").get(URL).status_code == 200


def test_checkout_settings_update_roundtrip(client_as):
    admin = client_as("admin")
    patch = {
        "cash_rounding_minor": 25,
        "denominations": [25, 100, 500],
        "refund_limit_minor": 10000,
        "receipt_header": {"legal_name": "ACME", "footer": "Thanks"},
        "scale_layouts": [{"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g"}],
        "tax_rounding": "half_even",
        "reorder_sales_days": 90,
        "reorder_cover_days": 60,
        "expiry_alert_days": 0,
    }
    r = admin.put(URL, json=patch)
    assert r.status_code == 200, r.text
    got = admin.get(URL).json()
    for k, v in patch.items():
        assert got[k] == v
    cleared = admin.put(URL, json={"refund_limit_minor": None}).json()
    assert cleared["refund_limit_minor"] is None and cleared["cash_rounding_minor"] == 25


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (
            {"tenders": [CASH, {"code": "Bad-Code", "kind": "recorded", "label": {}}]},
            "tender_code_invalid",
        ),
        (
            {"tenders": [CASH, {"code": "cash2", "kind": "cash", "label": {}}]},
            "tender_cash_invalid",
        ),
        ({"tenders": [{"code": "card", "kind": "recorded", "label": {}}]}, "tender_cash_invalid"),
        ({"tenders": [CASH, CASH]}, "tender_code_duplicate"),
        ({"cash_rounding_minor": 0}, "cash_rounding_invalid"),
        ({"cash_rounding_minor": 2**31}, "cash_rounding_invalid"),
        ({"denominations": [2**53]}, "denominations_invalid"),
        ({"denominations": [2**63]}, "denominations_invalid"),
        ({"refund_limit_minor": 2**53}, "refund_limit_invalid"),
        ({"refund_limit_minor": 2**63}, "refund_limit_invalid"),
        ({"reorder_sales_days": 6}, "reorder_days_invalid"),
        ({"reorder_sales_days": 91}, "reorder_days_invalid"),
        ({"reorder_cover_days": 0}, "reorder_days_invalid"),
        ({"reorder_cover_days": 61}, "reorder_days_invalid"),
        ({"expiry_alert_days": -1}, "expiry_alert_invalid"),
        ({"expiry_alert_days": 61}, "expiry_alert_invalid"),
        ({"tax_rounding": "banker"}, "tax_rounding_invalid"),
        ({"denominations": [5, 5]}, "denominations_invalid"),
        ({"denominations": [0]}, "denominations_invalid"),
        ({"price_override_max_bp": 10001}, "price_override_invalid"),
        ({"till_idle_lock_minutes": 0}, "idle_lock_invalid"),
        ({"receipt_header": {"nope": "x"}}, "receipt_header_invalid"),
        ({"receipt_header": {"footer": "x" * 201}}, "receipt_header_invalid"),
        ({"refund_limit_minor": -1}, "refund_limit_invalid"),
        ({"scale_layouts": [{"pattern": "bad", "value_kind": "weight_g"}]}, "layout_invalid"),
        (
            {
                "scale_layouts": [
                    {"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g"},
                    {"pattern": "21IIIIIVVVVVC", "value_kind": "price_minor"},
                ]
            },
            "layout_overlap",
        ),
    ],
)
def test_checkout_settings_validation(client_as, body, code):
    r = client_as("admin").put(URL, json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == code, r.text


def test_scale_layouts_must_be_list_of_objects(client_as):
    assert client_as("admin").put(URL, json={"scale_layouts": ["x"]}).status_code == 422


def test_settings_update_audited_with_before_after(client_as, db):
    admin = client_as("admin")
    admin.put(URL, json={"blind_close": False, "cash_rounding_minor": 5})
    entry = db.execute(
        select(AuditLog).where(AuditLog.action == "settings.checkout.update")
    ).scalar_one()
    assert entry.before["blind_close"] is True and entry.after["blind_close"] is False
    assert entry.before["cash_rounding_minor"] == 1 and entry.after["cash_rounding_minor"] == 5
    assert entry.entity_type == "checkout_settings"
