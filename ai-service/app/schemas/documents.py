from typing import Literal

from pydantic import BaseModel, Field

from ..models.board import BoardLine
from ..models.invoice import InvoiceDetails, InvoiceFields, InvoiceItem
from ..models.statement import Anomaly, Line, StatementTotal
from ..models.types import DecimalValue


class ExtractionResult(BaseModel):
    lines: list[Line]
    issues: list[Anomaly]
    totals: list[StatementTotal] = Field(default_factory=list, max_length=51, exclude_if=lambda value: not value)


class InvoiceExtraction(BaseModel):
    fields: InvoiceFields
    issues: list[str]
    details: InvoiceDetails | None = Field(default=None, exclude_if=lambda value: value is None)
    items: list[InvoiceItem] = Field(default_factory=list, exclude_if=lambda value: not value)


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
