from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, JsonValue, StringConstraints


MAX_LINES = 2000
DecimalValue = Annotated[Decimal, Field(max_digits=18, decimal_places=6)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, max_length=50)]
Designation = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Severity = Literal["ERREUR", "BLOCAGE", "ALERTE", "ECART", "REVUE"]
Status = Literal["CONFORME", "ERREUR", "BLOCAGE", "ALERTE", "ECART", "REVUE"]
Rule = Literal["RM-01", "RM-02", "RM-03", "RM-04", "RM-05", "RM-06", "RM-07"]


class Line(BaseModel):
    code: Code | None = None
    designation: Designation | None = None
    unit: Unit | None = None
    quantity: DecimalValue | None = None
    previous_quantity: DecimalValue | None = None
    month_quantity: DecimalValue | None = None
    cumulative_quantity: DecimalValue | None = None
    unit_price: DecimalValue | None = None
    amount: DecimalValue | None = None


class ContractLine(BaseModel):
    code: Code
    unit: Unit | None = None
    unit_price: DecimalValue


class HistoryLine(BaseModel):
    code: Code
    quantity: DecimalValue
    source: str = Field(min_length=1, max_length=250)


class Anomaly(BaseModel):
    code: str | None = None
    rule: Rule
    severity: Severity
    observed: str | None = None
    expected: str | None = None
    message: str
    evidence: dict[str, JsonValue] = Field(default_factory=dict)


class ExtractionResult(BaseModel):
    lines: list[Line]
    issues: list[Anomaly]


class CheckRequest(BaseModel):
    lines: list[Line] = Field(min_length=1, max_length=MAX_LINES)
    contract: list[ContractLine] = Field(max_length=10000)
    history: list[HistoryLine] = Field(default_factory=list, max_length=100000)


class CheckResult(BaseModel):
    anomalies: list[Anomaly]
    status: Status
