from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from .types import Code, DecimalValue, NonNegativeDecimal


class BoardLine(BaseModel):
    code: Annotated[Code, StringConstraints(min_length=1)]
    designation: str | None = None
    unit: str | None = None
    quantity: NonNegativeDecimal
    unit_price: NonNegativeDecimal
    amount_ht: DecimalValue | None = Field(default=None, exclude_if=lambda value: value is None)
