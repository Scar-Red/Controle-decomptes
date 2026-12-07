import html
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app.accounts import RateLimit
from app.auth import hash_password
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
    monkeypatch.setattr("app.accounts.limiter", RateLimit())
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

    monkeypatch.setattr("app.workflow.httpx.Client", upstream_client)


@pytest.mark.parametrize(
    ("profile", "endpoint", "name", "file", "payload"),
    [
        ("decompte", "/extract-document?profile=decompte&allow_fallback=true", "décompte.jpg", image_bytes("JPEG"), {
            "engine": "GLM-OCR", "profile": "decompte", "result": {
                "lines": [{"code": "A102", "designation": "<script>exemple</script>", "unit_price": "250.00"}],
                "issues": [{"severity": "REVUE", "message": "À confirmer"}],
            },
        }),
        ("texte", "/extract-document?profile=texte", "document.pdf", PDF, {
            "engine": "GLM-OCR", "profile": "texte",
            "result": {"pages": [{"page": 1, "text": "Première ligne"}], "issues": []},
        }),
        ("facture", "/extract-document?profile=facture&allow_fallback=true", "facture.jpeg", image_bytes("JPEG"), {
            "engine": "GLM-OCR", "profile": "facture", "result": {
                "details": {"client": "Entreprise exemple", "code": "BAT12", "number": "F003"},
                "items": [{"designation": "Travaux lot A", "amount_ht": "100.00"}],
                "fields": {"amount_ht": "100.00", "vat_rate": "20", "vat_amount": "20", "amount_ttc": "119.99"},
                "issues": [],
            },
        }),
    ],
)
def test_displays_ai_service_json_without_saving_original(preview_client, monkeypatch, profile, endpoint, name, file, payload):
    def extract(request):
        assert str(request.url) == f"http://ai:8001{endpoint}"
        assert request.method == "POST"
        assert file in request.read()
        return httpx.Response(200, json=payload)

    token = csrf(preview_client.get(URL))
    install_transport(monkeypatch, extract)
    response = preview_client.post(URL, data={"csrf_token": token, "profile": profile}, files={"file": (name, file)})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    raw_json = re.search(r'<code id="extracted-json">(.*?)</code>', response.text, re.DOTALL)[1]
    assert json.loads(html.unescape(raw_json)) == payload
    assert "<script>" not in raw_json
    assert name in response.text
    if profile == "facture":
        for value in ("Entreprise exemple", "F003", "Travaux lot A", "Contrôle du TTC", "Bloqué"):
            assert value in re.sub(r"<pre.*?</pre>", "", response.text, flags=re.DOTALL)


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
        return httpx.Response(504, json={"detail": message})

    install_transport(monkeypatch, model_timeout)
    response = preview_client.post(
        URL, data={"csrf_token": token, "profile": "decompte", "glm_only": "1"},
        files={"file": ("scan.jpg", image_bytes("JPEG"))},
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
            "engine": "Tesseract", "profile": "decompte",
            "result": {"pages": [{"page": 1, "text": "Texte numérisé"}], "issues": ["Délai dépassé."]},
        })
    install_transport(monkeypatch, fallback)
    response = preview_client.post(
        URL, data={"csrf_token": token, "profile": "decompte"}, files={"file": ("scan.jpg", image_bytes("JPEG"))},
    )
    assert response.status_code == 200
    assert "Transcription de secours" in response.text
    assert "Tesseract" in response.text
