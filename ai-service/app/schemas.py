from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints


MAX_LINES = 2000
DecimalValue = Annotated[Decimal, Field(max_digits=18, decimal_places=6)]
NonNegativeDecimal = Annotated[DecimalValue, Field(ge=0)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, max_length=50)]
Designation = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Severity = Literal["ERREUR", "BLOCAGE", "ALERTE", "ECART", "REVUE"]
Status = Literal["CONFORME", "ERREUR", "BLOCAGE", "ALERTE", "ECART", "REVUE"]
Rule = Literal["RM-01", "RM-02", "RM-03", "RM-04", "RM-05", "RM-06", "RM-07", "RM-08", "RM-09"]
PageNumber = Annotated[int, Field(ge=1, le=50)]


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


class ExtractionResult(BaseModel):
    lines: list[Line]
    issues: list[Anomaly]
    totals: list[StatementTotal] = Field(default_factory=list, max_length=51, exclude_if=lambda value: not value)


class InvoiceFields(BaseModel):
    amount_ht: DecimalValue | None = None
    vat_rate: Annotated[DecimalValue, Field(ge=0, le=100)] | None = None
    vat_amount: DecimalValue | None = None
    amount_ttc: DecimalValue | None = None


class InvoiceDetails(BaseModel):
    client: str | None = None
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


class InvoiceExtraction(BaseModel):
    fields: InvoiceFields
    issues: list[str]
    details: InvoiceDetails | None = Field(default=None, exclude_if=lambda value: value is None)
    items: list[InvoiceItem] = Field(default_factory=list, exclude_if=lambda value: not value)


class BoardLine(BaseModel):
    code: Annotated[Code, StringConstraints(min_length=1)]
    designation: str | None = None
    unit: str | None = None
    quantity: NonNegativeDecimal
    unit_price: NonNegativeDecimal
    amount_ht: DecimalValue | None = Field(default=None, exclude_if=lambda value: value is None)


class BoardExtraction(BaseModel):
    lines: list[BoardLine]
    issues: list[str]
    total_ht: DecimalValue | None = Field(default=None, exclude_if=lambda value: value is None)
    warnings: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)


ExtractionProfile = Literal["texte", "decompte", "facture"]


class TextPage(BaseModel):
    page: int
    text: str


class TextExtraction(BaseModel):
    pages: list[TextPage]
    issues: list[str]


class DocumentOcrResult(BaseModel):
    engine: Literal["GLM-OCR", "Tesseract", "Lecture locale"] = "GLM-OCR"
    profile: ExtractionProfile
    result: TextExtraction | ExtractionResult | InvoiceExtraction


class CheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[Line] = Field(min_length=1, max_length=MAX_LINES)
    contract: list[ContractLine] = Field(max_length=10000)
    previous_statement: PreviousStatement | None = None
    totals: list[StatementTotal] | None = Field(default=None, max_length=51)


class CheckResult(BaseModel):
    anomalies: list[Anomaly]
    status: Status
