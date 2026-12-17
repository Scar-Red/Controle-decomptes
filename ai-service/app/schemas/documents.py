from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from ..models.board import BoardLine
from ..models.invoice import InvoiceDetails, InvoiceFields, InvoiceItem
from ..models.statement import Anomaly, Line, StatementTotal
from ..models.types import DecimalValue


def export_decimal(value: Decimal | None) -> str:
    return "" if value is None else format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


class StatementRecord(BaseModel):
    page: str
    code: str
    family: str
    subfamily: str
    designation: str
    unit: str
    quantity: str
    previous_quantity: str
    month_quantity: str
    cumulative_quantity: str
    unit_price: str
    amount: str


class ExtractionResult(BaseModel):
    lines: list[Line]
    issues: list[Anomaly]
    totals: list[StatementTotal] = Field(default_factory=list, max_length=51, exclude_if=lambda value: not value)

    def public_records(self) -> list[StatementRecord]:
        return [
            StatementRecord(
                page=str(line.page) if line.page is not None else "",
                code=line.code or "",
                family=line.family or "",
                subfamily=line.subfamily or "",
                designation=line.designation or "",
                unit=line.unit or "",
                quantity=export_decimal(line.quantity),
                previous_quantity=export_decimal(line.previous_quantity),
                month_quantity=export_decimal(line.month_quantity),
                cumulative_quantity=export_decimal(line.cumulative_quantity),
                unit_price=export_decimal(line.unit_price),
                amount=export_decimal(line.amount),
            )
            for line in self.lines
        ]


class StatementControlResult(ExtractionResult):
    @computed_field
    @property
    def records(self) -> list[StatementRecord]:
        return self.public_records()


class InvoiceRecord(BaseModel):
    code: str
    number: str = Field(serialization_alias="Num_Facture")
    date: str = Field(serialization_alias="Date_Facture")
    amount_ht: str = Field(serialization_alias="Montant_HT")
    vat_amount: str = Field(serialization_alias="Montant_TVA")
    amount_ttc: str = Field(serialization_alias="Montant_TTC")
    client: str = Field(serialization_alias="Client")
    supplier: str = Field(serialization_alias="Fournisseur")
    service: str = Field(serialization_alias="Prestation")


class StatementDocument(BaseModel):
    fichier: str
    lignes: list[StatementRecord]


class MixedExtraction(BaseModel):
    facture: list[InvoiceRecord]
    decomptes: list[StatementDocument]


class InvoiceExtraction(BaseModel):
    fields: InvoiceFields
    issues: list[str]
    details: InvoiceDetails | None = Field(default=None, exclude_if=lambda value: value is None)
    items: list[InvoiceItem] = Field(default_factory=list, exclude_if=lambda value: not value)

    def public_records(self) -> list[InvoiceRecord]:
        details = self.details or InvoiceDetails()
        return [InvoiceRecord(
            code=details.code or "",
            number=details.number or "",
            date=details.date or "",
            amount_ht=export_decimal(self.fields.amount_ht),
            vat_amount=export_decimal(self.fields.vat_amount),
            amount_ttc=export_decimal(self.fields.amount_ttc),
            client=details.client or "",
            supplier=details.supplier or "",
            service="\n".join(dict.fromkeys(item.designation for item in self.items)),
        )]


class InvoiceControlResult(InvoiceExtraction):
    @computed_field
    @property
    def records(self) -> list[InvoiceRecord]:
        return self.public_records()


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
    result: TextExtraction
