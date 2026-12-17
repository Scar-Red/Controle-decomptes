import html
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app.controllers.accounts import RateLimit
from app.services.auth import hash_password
from app.db import SessionLocal, User, create_schema, get_engine
from app.main import create_app
from test_web import image_bytes


URL = "/tests/extraction"
PDF = b"%PDF-1.7 document fictif"
XLSX = b"PK\x03\x04 classeur fictif"


def csrf(response):
    return re.search(r'name="csrf_token" value="([^"]+)"', response.text)[1]


@pytest.fixture
def preview_client(tmp_path, monkeypatch):
    originals = tmp_path / "originals"
    monkeypatch.setenv("CONTROLE_APP_KEY", "test-extraction-session-key")
    monkeypatch.setenv("CONTROLE_COOKIE_SECURE", "0")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'control.sqlite'}")
    monkeypatch.setenv("STORAGE_ROOT", str(originals))
    monkeypatch.setenv("AI_SERVICE_URL", "http://ai:8001")
    monkeypatch.setenv("INVOICE_SERVICE_URL", "http://invoice:8002")
    monkeypatch.setattr("app.controllers.accounts.limiter", RateLimit())
    get_engine.cache_clear()
    engine = get_engine()
    try:
        create_schema(engine)
        with SessionLocal() as db:
            db.add(User(
                name="Bureau de test", email="preview@example.test", role=User.BUREAU_ORDRE,
                password=hash_password("test-extraction-password"),
            ))
            db.commit()
        with TestClient(create_app(), follow_redirects=False) as client:
            assert client.get(URL).status_code == 303
            token = csrf(client.get("/login"))
            response = client.post("/login", data={
                "email": "preview@example.test", "password": "test-extraction-password", "csrf_token": token,
            })
            assert response.status_code == 303
            yield client
    finally:
        engine.dispose()
        get_engine.cache_clear()
    assert not originals.exists()


def install_transport(monkeypatch, handler):
    client_type = httpx.Client

    def upstream_client(**kwargs):
        return client_type(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("app.services.workflow.httpx.Client", upstream_client)


@pytest.mark.parametrize(
    ("profile", "endpoint", "name", "file", "payload"),
    [
        ("bordereau", "/extract-board", "bordereau.xlsx", XLSX, {
            "lines": [{"code": "E1-1", "designation": "Terrassements", "unit": None, "quantity": "0", "unit_price": "65.555", "amount_ht": "0"}],
            "issues": ["Vérifiez la ligne 5."],
            "total_ht": "0.000000",
        }),
        ("decompte", "/internal/extract-statement", "décompte.pdf", PDF, {
            "lines": [{"code": "A102", "family": "Terrassements", "subfamily": "Fouilles", "designation": "<script>exemple</script>", "unit_price": "250", "month_quantity": "0"}],
            "issues": [{"severity": "REVUE", "message": "À confirmer"}],
            "totals": [{"page": 1, "amount_ht": "250.00"}],
            "records": [{
                "page": "1", "code": "A102", "family": "Terrassements", "subfamily": "Fouilles",
                "designation": "<script>exemple</script>", "unit": "", "quantity": "", "previous_quantity": "",
                "month_quantity": "0.00", "cumulative_quantity": "", "unit_price": "250.00", "amount": "",
            }],
        }),
        ("facture", "/internal/extract-invoice", "facture.pdf", PDF, {
            "fields": {"amount_ht": "100.00", "vat_rate": "20", "amount_ttc": "120.00"}, "issues": [],
            "items": [{"designation": "Prestation de test", "amount_ht": "100.00"}],
            "records": [{
                "code": "BAT12", "Num_Facture": "F01", "Date_Facture": "02/01/2025",
                "Montant_HT": "100.00", "Montant_TVA": "", "Montant_TTC": "120.00",
                "Client": "Client de test", "Fournisseur": "Fournisseur de test", "Prestation": "Prestation de test",
            }],
        }),
        ("texte", "/extract-document?profile=texte", "document.pdf", PDF, {
            "engine": "GLM-OCR", "profile": "texte",
            "result": {"pages": [{"page": 1, "text": "Première ligne"}], "issues": []},
        }),
    ],
)
def test_displays_ai_service_json_without_saving_original(preview_client, monkeypatch, profile, endpoint, name, file, payload):
    def extract(request):
        base_url = "http://invoice:8002" if profile in ("facture", "decompte") else "http://ai:8001"
        assert str(request.url) == base_url + endpoint
        assert request.method == "POST"
        assert file in request.read()
        return httpx.Response(200, json=payload)

    form = preview_client.get(URL)
    assert "<h1 id=\"extraction-form-title\">Extraction de documents</h1>" in form.text
    assert re.search(r'<span>Mode OCR strict</span>\s+<input type="checkbox" name="glm_only"', form.text)
    assert "Testez la lecture" not in form.text
    token = csrf(form)
    install_transport(monkeypatch, extract)
    response = preview_client.post(URL, data={"csrf_token": token, "profile": profile}, files={"file": (name, file)})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    raw_json = re.search(r'<code id="extracted-json">(.*?)</code>', response.text, re.DOTALL)[1]
    assert json.loads(html.unescape(raw_json)) == (payload["records"] if profile in ("facture", "decompte") else payload)
    assert "<script>" not in raw_json
    assert name in response.text
    if profile == "bordereau":
        assert 'accept=".xlsx"' in response.text
        assert re.search(r'<div id="strict-ocr"\s+hidden>', response.text)
        assert "Prestations extraites du bordereau" in response.text
        assert all(value in response.text for value in (">0,00<", ">65,56<", "Vérifiez la ligne 5."))
        assert "Montant total HT (DH)" in response.text and "Total général du bordereau (DH)" in response.text
        assert "<th scope=\"col\">Unité</th>" not in response.text
    if profile == "decompte":
        assert 'accept=".pdf"' in response.text
        assert "Prestations extraites du décompte" in response.text
        assert all(value in response.text for value in ("Terrassements", "Fouilles", ">0,00<", ">250,00<"))
        assert "Totaux HT extraits" in response.text and "À confirmer" in response.text
    if profile == "facture":
        assert 'accept=".pdf"' in response.text
        assert "Contrôle du TTC" in response.text
        assert all(value in response.text for value in ("Client de test", "Fournisseur de test", "Prestation de test"))
        assert ">20,00<" in response.text and ">120,00<" in response.text


def test_rejects_unsupported_files_and_missing_csrf(preview_client, monkeypatch):
    def unexpected_request(request):
        pytest.fail("Un fichier invalide a été transmis au service documentaire.")

    token = csrf(preview_client.get(URL))
    install_transport(monkeypatch, unexpected_request)
    response = preview_client.post(URL, data={"profile": "decompte"}, files={"file": ("test.pdf", PDF)})
    assert response.status_code == 403
    response = preview_client.post(
        URL, data={"csrf_token": token, "profile": "decompte"}, files={"file": ("test.pdf", XLSX)},
    )
    assert response.status_code == 422
    assert response.text.count("ne correspond pas à son format") == 1
    for profile in ("decompte", "facture"):
        response = preview_client.post(
            URL, data={"csrf_token": token, "profile": profile}, files={"file": ("test.jpg", image_bytes("JPEG"))},
        )
        assert response.status_code == 422
        assert "Sélectionnez un document au format PDF." in response.text
        assert 'accept=".pdf"' in response.text
    response = preview_client.post(URL, data={"csrf_token": token, "profile": "bordereau"},
                                   files={"file": ("test.pdf", PDF)})
    assert response.status_code == 422
    assert "Sélectionnez un bordereau Excel au format .xlsx." in response.text
    response = preview_client.post(URL, data={"csrf_token": token, "profile": "texte"},
                                   files={"file": ("test.jpg", image_bytes("PNG"))})
    assert response.status_code == 422
    assert response.text.count("ne correspond pas à son format") == 1


def test_reports_document_service_unavailable(preview_client, monkeypatch):
    def connection_failed(request):
        raise httpx.ConnectError("Service fictif arrêté", request=request)

    token = csrf(preview_client.get(URL))
    install_transport(monkeypatch, connection_failed)
    response = preview_client.post(URL, data={"csrf_token": token, "profile": "decompte"}, files={"file": ("scan.pdf", PDF)})
    assert response.status_code == 503
    assert "est indisponible" in response.text
    assert "extracted-json" not in response.text


def test_reports_glm_unavailable_from_ai_service(preview_client, monkeypatch):
    token = csrf(preview_client.get(URL))
    install_transport(monkeypatch, lambda request: httpx.Response(503, json={"detail": "GLM-OCR est indisponible."}))
    response = preview_client.post(
        URL, data={"csrf_token": token, "profile": "texte"}, files={"file": ("scan.pdf", PDF)},
    )
    assert response.status_code == 503
    assert "GLM-OCR est indisponible." in response.text
    assert "extracted-json" not in response.text


def test_reports_model_timeout_without_marking_the_file_invalid(preview_client, monkeypatch):
    token = csrf(preview_client.get(URL))
    message = "GLM-OCR a dépassé le délai de réponse."
    def model_timeout(request):
        assert "allow_fallback" not in request.url.params
        assert request.url.params.get("strict_ocr") == "true"
        return httpx.Response(504, json={"detail": message})

    install_transport(monkeypatch, model_timeout)
    response = preview_client.post(
        URL, data={"csrf_token": token, "profile": "decompte", "glm_only": "1"},
        files={"file": ("scan.pdf", PDF)},
    )
    assert response.status_code == 504
    assert response.text.count(message) == 1
    assert 'aria-invalid="true"' not in response.text
    assert "Vérifiez les informations saisies." not in response.text


def test_displays_fallback_as_transcription(preview_client, monkeypatch):
    token = csrf(preview_client.get(URL))
    def fallback(request):
        assert request.url.params["allow_fallback"] == "true"
        return httpx.Response(200, json={
            "engine": "Tesseract", "profile": "texte",
            "result": {"pages": [{"page": 1, "text": "Texte numérisé"}], "issues": ["Délai dépassé."]},
        })
    install_transport(monkeypatch, fallback)
    response = preview_client.post(
        URL, data={"csrf_token": token, "profile": "texte"}, files={"file": ("scan.jpg", image_bytes("JPEG"))},
    )
    assert response.status_code == 200
    assert "Transcription de secours" in response.text
    assert "Tesseract" in response.text
