import httpx
import pytest
from fastapi.testclient import TestClient

from app.invoice_api import app as invoice_app
from app.main import app as ai_app

from test_api import pdf


@pytest.mark.parametrize("mode", ["facture", "decompte", "mixte"])
def test_invoice_container_extracts_all_document_types_using_shared_ocr(monkeypatch, mode):
    class Model:
        def read(self, image, *, table, timeout, required):
            assert image.startswith(b"\x89PNG")
            assert required
            assert 0 < timeout <= 600
            if table:
                return [
                    ["Code", "U", "Qté marché", "Qté précédente", "Qté du mois", "Qté cumulée", "PU HT", "Montant HT"],
                    ["B10", "m²", "10", "-", "2", "2", "250,00", "500,00"],
                ]
            return [
                ["Fournisseur :", "Entreprise Travaux"], ["Client :", "Filiale exemple"],
                ["Facture travaux"], ["Code", "N° Facture", "Date"], ["ABC12", "0005", "2025-03-07"],
                ["Désignation", "Montant HT"], ["Terrassement", "1000,00"], ["Évacuation", "500,00"],
                ["Total HT", "1 500,00"], ["TVA 20%", "300"], ["Total TTC", "1799,50"],
            ]

    monkeypatch.setattr("app.controllers.ocr.GlmOcr.connect", Model)
    monkeypatch.setenv("GLM_OCR_SERVICE_URL", "http://ai:8001")
    client_type = httpx.Client
    with TestClient(ai_app) as ai:
        def forward(request):
            assert str(request.url.host) == "ai"
            assert request.url.path == "/internal/ocr-image"
            response = ai.request(
                request.method, str(request.url), headers=request.headers, content=request.read(),
            )
            return httpx.Response(response.status_code, content=response.content)

        monkeypatch.setattr(httpx, "Client", lambda **kwargs: client_type(
            transport=httpx.MockTransport(forward), **kwargs,
        ))
        with TestClient(invoice_app) as invoice:
            assert invoice.get("/health").json() == {"status": "ok"}
            assert set(invoice.get("/openapi.json").json()["paths"]) == {"/health", "/extract-invoice"}
            files = [("file", ("document.pdf", pdf(native=False), "application/pdf"))]
            if mode == "mixte":
                files.extend(("decomptes", (name, pdf(native=False), "application/pdf")) for name in ("DP1.pdf", "DP2.pdf"))
            response = invoice.post(
                "/extract-invoice", params={"strict_ocr": True, "type_document": mode}, files=files,
            )
            assert response.status_code == 200, response.text
            invoice_rows = [{
                "code": "ABC12", "Num_Facture": "0005", "Date_Facture": "07/03/2025",
                "Montant_HT": "1500.00", "Montant_TVA": "300.00", "Montant_TTC": "1799.50",
                "Client": "Filiale exemple", "Fournisseur": "Entreprise Travaux",
                "Prestation": "Terrassement\nÉvacuation",
            }]
            statement_rows = [{
                "page": "1", "code": "B10", "family": "", "subfamily": "", "designation": "", "unit": "m²",
                "quantity": "10.00", "previous_quantity": "0.00", "month_quantity": "2.00",
                "cumulative_quantity": "2.00", "unit_price": "250.00", "amount": "500.00",
            }]
            assert response.json() == {
                "facture": invoice_rows,
                "decompte": statement_rows,
                "mixte": {"facture": invoice_rows, "decomptes": [
                    {"fichier": "DP1.pdf", "lignes": statement_rows},
                    {"fichier": "DP2.pdf", "lignes": statement_rows},
                ]},
            }[mode]


def test_mixed_upload_requires_pdf_statements_and_documents_binary_inputs():
    client = TestClient(invoice_app)
    schema = client.get("/openapi.json").json()
    request = schema["paths"]["/extract-invoice"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
    fields = schema["components"]["schemas"][request["$ref"].split("/")[-1]]["properties"]
    statement_array = next(option for option in fields["decomptes"]["anyOf"] if option["type"] == "array")
    assert statement_array["items"]["format"] == "binary"

    files = [("file", ("facture.pdf", pdf(native=False), "application/pdf"))]
    missing = client.post("/extract-invoice?type_document=mixte", files=files)
    assert missing.status_code == 422 and "decomptes" in missing.json()["detail"]
    files.append(("decomptes", ("DP1.xlsx", b"non-PDF")))
    invalid = client.post("/extract-invoice?type_document=mixte", files=files)
    assert invalid.status_code == 415 and "DP1.xlsx" in invalid.json()["detail"]
    unexpected = client.post("/extract-invoice?type_document=decompte", files=files)
    assert unexpected.status_code == 422 and "mixte" in unexpected.json()["detail"]
    assert TestClient(ai_app).post("/extract", files=files).status_code == 404


def test_legacy_invoice_routes_forward_to_the_invoice_service(monkeypatch):
    monkeypatch.setenv("INVOICE_SERVICE_URL", "http://invoice:8002")
    client_type = httpx.Client
    expected = {"fields": {"amount_ht": "0", "vat_rate": "20", "vat_amount": None, "amount_ttc": None},
                "issues": []}
    expected_export = [{
        "code": "", "Num_Facture": "", "Date_Facture": "",
        "Montant_HT": "0.00", "Montant_TVA": "", "Montant_TTC": "",
        "Client": "", "Fournisseur": "", "Prestation": "",
    }]

    def forward(request):
        assert request.url.host == "invoice"
        assert request.url.path == "/internal/extract-invoice"
        assert b"%PDF-" in request.read()
        return httpx.Response(200, json=expected)

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client_type(
        transport=httpx.MockTransport(forward), **kwargs,
    ))
    with TestClient(ai_app) as ai:
        files = {"file": ("facture.pdf", pdf(native=False))}
        direct = ai.post("/extract-invoice", files=files)
        assert direct.status_code == 200 and direct.json() == expected_export
        preview = ai.post("/extract-document?profile=facture", files=files)
        assert preview.status_code == 200
        assert preview.json() == expected_export
        internal = ai.post("/internal/extract-invoice", files=files)
        assert internal.status_code == 200
        assert internal.json()["records"] == expected_export
        assert internal.json()["fields"]["vat_rate"] == "20"
