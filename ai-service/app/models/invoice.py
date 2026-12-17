from typing import Annotated

from pydantic import BaseModel, Field

from .types import DecimalValue, Designation


class InvoiceFields(BaseModel):
    amount_ht: DecimalValue | None = None
    vat_rate: Annotated[DecimalValue, Field(ge=0, le=100)] | None = None
    vat_amount: DecimalValue | None = None
    amount_ttc: DecimalValue | None = None


class InvoiceDetails(BaseModel):
    client: str | None = None
    supplier: str | None = Field(default=None, exclude_if=lambda value: value is None)
    project: str | None = None
    works_scope: str | None = None
    client_ice: str | None = None
    client_address: str | None = None
    document_type: str | None = None
    code: str | None = None
    number: str | None = None
    date: str | None = None


class InvoiceItem(BaseModel):
    designation: Designation
    amount_ht: DecimalValue | None = None
