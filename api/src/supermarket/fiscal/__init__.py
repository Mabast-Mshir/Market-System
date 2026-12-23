"""The fiscal seam: receipt documents come from one module, the only place a device plugs in."""

from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from sqlalchemy.orm import Session

from supermarket.core.context import Ctx
from supermarket.fiscal.document import ReceiptDoc


@runtime_checkable
class FiscalModule(Protocol):
    def sale_receipt(self, session: Session, sale_id: UUID, *, copy: bool) -> ReceiptDoc: ...

    def return_receipt(
        self, session: Session, return_id: UUID, *, copy: bool, reveal_code: bool = False
    ) -> ReceiptDoc: ...

    def no_sale_slip(self, ctx: Ctx, reason: str, *, at: datetime | None = None) -> ReceiptDoc: ...


def active_module() -> FiscalModule:
    from supermarket.fiscal.plain import PlainReceiptModule

    return PlainReceiptModule()


__all__ = ["FiscalModule", "ReceiptDoc", "active_module"]
