from decimal import Decimal

from app.services.invoice_extraction import build_invoice, invoice_text, label, read_amount
from app.services.statement_extraction import extract_statement

from test_api import pdf


def test_invoice_reads_printed_labels_and_amounts():
    assert label("Net à régler H.T.") == "netareglerht"
    assert label(None) == ""
    assert read_amount("1\u202f500,25 MAD") == Decimal("1500.25")
    assert read_amount("DH −12.50") == Decimal("-12.50")
    assert read_amount("— DH") == 0
    assert read_amount("illisible") is None
    assert read_amount(None) is None


def test_invoice_text_returns_plain_data_even_when_amounts_are_missing():
    details, items = invoice_text([
        ["Client : Exemple"], ["Désignation", "Montant HT"],
        ["Pose de"], ["câbles", "1 500,25 DH"], ["Remise", "—"],
        ["Finitions"], ["Total HT", "1500,25"],
    ])
    assert details == {"client": "Exemple"}
    assert items == [
        {"designation": "Pose de câbles", "amount_ht": Decimal("1500.25")},
        {"designation": "Remise", "amount_ht": Decimal("0")},
        {"designation": "Finitions", "amount_ht": None},
    ]


def test_invoice_keeps_descriptions_when_ocr_numbers_exceed_limits():
    invoice = build_invoice([[
        ["Désignation", "Montant HT"], ["Pose", "99999999999999999999"],
        ["Total HT", "100"], ["TVA 120 %", "20"], ["Total TTC", "120"],
    ]], [])
    assert invoice.model_dump(mode="json")["items"] == [{"designation": "Pose", "amount_ht": None}]
    assert invoice.fields.vat_rate is None
    assert invoice.public_records()[0].service == "Pose"
    assert invoice.public_records()[0].amount_ttc == "120.00"
    assert invoice.issues == ["Taux de TVA hors des limites de saisie."]


def test_invoice_does_not_reuse_values_between_documents():
    first = build_invoice([[["Client : Exemple"], ["Prestation : Pose"], ["Total HT", "110"]]], [])
    second = build_invoice([[["Total HT", "0"]]], [])
    assert first.public_records()[0].service == "Pose"
    assert second.public_records()[0].amount_ht == "0.00"
    assert second.details is None
    assert second.items == []


def test_statement_extracts_lines_and_totals_independently(monkeypatch):
    class Model:
        def read(self, image, *, table, timeout, required):
            assert table and required
            return [
                ["Code", "U", "Qté marché", "Qté précédente", "Qté du mois", "Qté cumulée", "PU HT", "Montant HT"],
                ["E1-1", "m", "10", "2", "3", "5", "120,00", "600,00"],
                ["Total HT", "", "", "", "", "", "", "600,00"],
            ]

    monkeypatch.delenv("GLM_OCR_SERVICE_URL", raising=False)
    monkeypatch.setattr("app.services.glm_ocr.GlmOcr.connect", Model)
    result = extract_statement(pdf(native=False), ".pdf", force_glm=True)
    assert [row.model_dump() for row in result.public_records()] == [{
        "code": "E1-1", "previous_quantity": "2.00", "month_quantity": "3.00",
        "cumulative_quantity": "5.00", "unit_price": "120.00", "amount": "600.00",
    }]
    assert [total.amount_ht for total in result.totals] == [Decimal("600.00")]
