"""Till customer routes: exact lookup and enrolment. Both take a POST body: a phone number or
card code never goes in a URL."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool

from supermarket.auth.deps import require_till
from supermarket.auth.permissions import Permission
from supermarket.core.context import Ctx
from supermarket.customers import service
from supermarket.customers.service import CustomerIn, CustomerShortOut, short_out

router = APIRouter(prefix="/api/till/customers", tags=["till customers"])

SellCtx = Annotated[Ctx, Depends(require_till(Permission.TILL_SELL), scope="function")]
EnrolCtx = Annotated[Ctx, Depends(require_till(Permission.CUSTOMERS_ENROL), scope="function")]


class LookupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    phone: str | None = None
    card_code: str | None = None


class EnrolBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    phone: str | None = None
    email: str | None = None
    card_code: str | None = None
    email_receipts: StrictBool
    marketing_consent: StrictBool


@router.post("/lookup", response_model=list[CustomerShortOut])
def lookup(body: LookupBody, ctx: SellCtx) -> list[CustomerShortOut]:
    return [short_out(c) for c in service.lookup(ctx, phone=body.phone, card_code=body.card_code)]


@router.post("", status_code=201, response_model=CustomerShortOut)
def enrol(body: EnrolBody, ctx: EnrolCtx) -> CustomerShortOut:
    customer = service.create_customer(ctx, CustomerIn(**body.model_dump()), name_required=True)
    return short_out(customer)
