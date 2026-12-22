from pydantic import BaseModel, Field, JsonValue

from .types import Code, DecimalValue, Designation, MAX_LINES, NonNegativeDecimal, PageNumber, Rule, Severity, Unit


class Line(BaseModel):
    code: Code | None = None
    family: Designation | None = Field(default=None, exclude_if=lambda value: value is None)
    subfamily: Designation | None = Field(default=None, exclude_if=lambda value: value is None)
    designation: Designation | None = None
    unit: Unit | None = None
    quantity: DecimalValue | None = None
    previous_quantity: DecimalValue | None = None
    month_quantity: DecimalValue | None = None
    cumulative_quantity: DecimalValue | None = None
    unit_price: DecimalValue | None = None
    amount: DecimalValue | None = None
    page: PageNumber | None = Field(default=None, exclude_if=lambda value: value is None)


class StatementTotal(BaseModel):
    page: PageNumber | None = None
    amount_ht: DecimalValue | None


class ContractLine(BaseModel):
    code: Code
    unit: Unit | None = None
    unit_price: DecimalValue
    quantity: NonNegativeDecimal | None = None


class PreviousLine(BaseModel):
    code: Code
    cumulative_quantity: DecimalValue | None
    unit_price: DecimalValue | None = Field(default=None, description="PU HT pour distinguer deux occurrences du même code.")


class PreviousStatement(BaseModel):
    source: str = Field(min_length=1, max_length=250)
    lines: list[PreviousLine] = Field(max_length=MAX_LINES)


class Anomaly(BaseModel):
    code: str | None = None
    rule: Rule
    severity: Severity
    observed: str | None = None
    expected: str | None = None
    message: str
    evidence: dict[str, JsonValue] = Field(default_factory=dict)
