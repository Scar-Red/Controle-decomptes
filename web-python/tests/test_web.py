import json
import re
from decimal import Decimal
from io import BytesIO

import httpx
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.services.auth import hash_password
from app.db import Decompte, Marche, PythonJob, SessionLocal, User, create_schema
from app.main import create_app


def csrf(page):
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]


def image_bytes(format: str, color: str = "white") -> bytes:
    output = BytesIO()
    with Image.new("RGB", (30, 20), color) as image:
        image.save(output, format=format)
    return output.getvalue()


def test_web_deposit_creates_jobs_and_preserves_private_access(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTROLE_APP_KEY", "test-web-session-key")
    monkeypatch.setenv("CONTROLE_COOKIE_SECURE", "0")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'control.sqlite'}")
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path / "originals"))
    password = "test-web-password"
    encrypted = hash_password(password)
    create_schema()
    with SessionLocal() as db:
        bureau = User(name="Bureau", email="bureau@example.test", role=User.BUREAU_ORDRE, password=encrypted)
        db.add_all([
            User(name="Direction", email="direction@example.test", role=User.DIRECTION, password=encrypted),
            bureau,
            User(name="Autre bureau", email="autre@example.test", role=User.BUREAU_ORDRE, password=encrypted),
        ])
        db.commit()
        bureau_id = bureau.id
        other_bureau_id = db.scalar(select(User.id).where(User.email == "autre@example.test"))

    board_xlsx = b"PK\x03\x04classeur transmis au service"

    def read_board(request):
        if request.url.path == "/check":
            payload = json.loads(request.read())
            assert payload["totals"] == [{"page": None, "amount_ht": "250"}, {"page": 1, "amount_ht": "250"}]
            assert payload["lines"][0]["page"] == 1
            assert payload["contract"] == [{"code": "A102", "unit": None, "quantity": "1.000000", "unit_price": "250.000000"}]
            return httpx.Response(200, json={"status": "CONFORME", "anomalies": []})
        assert request.url.path == "/extract-board"
        body = request.read()
        assert board_xlsx in body
        return httpx.Response(200, json={
            "lines": [dict(code="A102", quantity="1", unit_price="250", amount_ht="250.125000")],
            "issues": ["Prix illisible."] if b'filename="illisible.xlsx"' in body else [],
            "total_ht": "250.125000",
        })

    client_type = httpx.Client
    monkeypatch.setattr(
        "app.services.workflow.httpx.Client",
        lambda **options: client_type(transport=httpx.MockTransport(read_board), **options),
    )
    with TestClient(create_app(), follow_redirects=False) as client:
        login = client.get("/login")
        assert client.post("/login", data={
            "email": "direction@example.test", "password": password, "csrf_token": csrf(login),
        }).status_code == 303
        form = client.get("/marches/creer")
        assert form.status_code == 200
        assert 'accept=".xlsx"' in form.text
        assert "Créer et affecter le marché" in form.text
        market_fields = {
            "csrf_token": csrf(form), "reference": "TEST-01", "name": "Marché fictif",
            "client": "Client", "prestataire": "Entreprise", "amount_ht": "1250,50",
            "starts_on": "2026-11-15", "due_on": "2028-11-14", "bureau_id": bureau_id,
        }
        for invalid_bureau in ("", "999999"):
            unassigned = client.post(
                "/marches", data={**market_fields, "bureau_id": invalid_bureau}, files={"file": ("bordereau.xlsx", board_xlsx)},
            )
            assert unassigned.status_code == 422
            assert "Choisissez un compte du Bureau d’ordre." in unassigned.text
        bad_type = client.post("/marches", data=market_fields, files={"file": ("bordereau.png", image_bytes("PNG"))})
        assert bad_type.status_code == 422
        assert "Sélectionnez un bordereau Excel au format .xlsx." in bad_type.text
        incomplete = client.post("/marches", data=market_fields, files={"file": ("illisible.xlsx", board_xlsx)})
        assert incomplete.status_code == 422
        assert incomplete.text.count("Prix illisible.") == 1
        created = client.post("/marches", data=market_fields, files={"file": ("bordereau.xlsx", board_xlsx)})
        assert created.status_code == 303
        with SessionLocal() as db:
            market = db.scalar(select(Marche))
            market_id = market.id
            version_id = market.versions[0].id
            assert market.versions[0].lines[0].quantity == Decimal("1")
            assert market.versions[0].lines[0].designation == market.versions[0].lines[0].unit == ""
            assert market.versions[0].lines[0].amount_ht == Decimal("250.125")
            assert market.versions[0].total_ht == Decimal("250.125")
            assert market.amount_ht == Decimal("1250.50")
        market_url = f"/marches/{market_id}"
        market_page = client.get(market_url)
        assert market_page.status_code == 200
        assert "Quantité contractuelle" in market_page.text
        assert "Total général du bordereau (DH)" in market_page.text
        assert market_page.text.count(">250,13<") == 2
        assert "Décomptes du marché" not in market_page.text
        assert 'href="/decomptes"' not in market_page.text
        assert 'href="/tests/extraction"' in market_page.text
        assert client.get(f"{market_url}/bordereaux/{version_id}/original").content == board_xlsx
        assert client.get("/decomptes?marche_id=").status_code == 403
        assert client.get("/decomptes/999999999999999999999").status_code == 422
        assert client.get("/decomptes/dossier-invalide").headers["Content-Type"].startswith("text/html")

        start = client.get(f"/dashboard?marche_id={market_id}")
        assert (start.status_code, start.headers["location"]) == (303, "/marches")
        assert client.post("/decomptes/traiter", data={
            "csrf_token": csrf(market_page), "marche_id": market_id, "period_1": "2026-11",
        }).status_code == 403
        assert client.post("/logout", data={"csrf_token": csrf(market_page)}).status_code == 303
        assert client.post("/login", data={
            "email": "bureau@example.test", "password": password, "csrf_token": csrf(client.get("/login")),
        }).status_code == 303
        assert client.get("/marches/creer").status_code == 403
        start = client.get(f"/dashboard?marche_id={market_id}")
        assert "Commencer le traitement" in start.text
        assert start.text.count('accept=".pdf"') == 10
        assert 'href="/marches/creer"' not in start.text
        bureau_market = client.get(market_url)
        assert "Quantité contractuelle" in bureau_market.text
        assert "Attribuer l’accès" not in bureau_market.text
        rejected = client.post("/decomptes/traiter", data={
            "csrf_token": csrf(start), "marche_id": market_id, "period_1": "2026-11",
        }, files={"decompte_1": ("novembre.jpg", image_bytes("JPEG"))})
        assert rejected.status_code == 422
        assert rejected.text.count("Sélectionnez un document au format PDF.") == 1
        statement_pdf = image_bytes("PDF", "gray")
        invoice_pdf = image_bytes("PDF")
        rejected = client.post("/decomptes/traiter", data={
            "csrf_token": csrf(start), "marche_id": market_id, "period_1": "2026-11",
        }, files={"decompte_1": ("novembre.pdf", statement_pdf), "invoice_1": ("facture.png", image_bytes("PNG"))})
        assert rejected.status_code == 422
        assert "Sélectionnez un document au format PDF." in rejected.text
        pending = client.post("/decomptes/traiter", data={
            "csrf_token": csrf(start), "marche_id": market_id, "period_1": "2026-11", "period_2": "2026-12",
        }, files={
            "decompte_1": ("novembre.pdf", statement_pdf),
            "invoice_1": ("facture.pdf", invoice_pdf),
            "decompte_2": ("decembre.pdf", image_bytes("PDF")),
        })
        assert pending.status_code == 303
        with SessionLocal() as db:
            records = db.scalars(select(Decompte).order_by(Decompte.period)).all()
            assert len(records) == 2
            assert all(record.marche_version_id == version_id for record in records)
            assert len(db.scalars(select(PythonJob)).all()) == 3
            record = records[0]
            url = f"/decomptes/{record.id}"
            record.lines = [{
                "code": "A102", "unit": "m3", "family": "Gros œuvre", "subfamily": "Béton", "page": 1,
                "quantity": "1", "previous_quantity": "0", "month_quantity": "1", "cumulative_quantity": "1",
                "unit_price": "250", "amount": "250",
            }]
            record.totals = [{"page": None, "amount_ht": "250"}, {"page": 1, "amount_ht": "250"}]
            record.status = "BLOQUE"
            record.anomalies = [{
                "code": "A102", "severity": "BLOCAGE", "rule": "RM-03", "message": "Prix incohérent pour A102.",
                "evidence": {"line": 1, "page": 1},
            }]
            record.issues = ["Comparaison de la page avec l’original requise.", {
                "rule": "RM-07", "severity": "REVUE", "message": "Confirmez la lecture du scan.",
                "evidence": {"page": 1, "ocr": "GLM-OCR"},
            }]
            db.commit()
        detail = client.get(url)
        assert detail.status_code == 200
        assert detail.text.count("Prix incohérent pour A102.") == 1
        assert detail.text.count("Comparaison de la page avec l’original requise.") == 1
        assert '<tr data-tone="danger">' in detail.text
        assert "Télécharger novembre.pdf" in detail.text
        original = client.get(f"{url}/original")
        assert original.headers["Cache-Control"] == "private, no-store"
        assert original.content == statement_pdf
        assert client.get(f"{url}/facture/original").content == invoice_pdf
        rejected = client.post(f"{url}/facture", data={"csrf_token": csrf(detail)},
                               files={"invoice": ("facture.png", image_bytes("PNG"))})
        assert rejected.status_code == 422
        assert "Sélectionnez un document au format PDF." in rejected.text
        assert client.post(f"{url}/decision", data={"decision": "valider"}).status_code == 403
        assert f'action="{url}/lignes"' not in detail.text
        assert client.post(f"{url}/lignes", data={"csrf_token": csrf(detail), "code_1": "AUTRE"}).status_code == 404
        confirmed = client.post(f"{url}/confirmer-lecture", data={"csrf_token": csrf(detail)})
        assert confirmed.status_code == 303
        detail = client.get(url)
        assert "Contrôles des lignes" in detail.text
        assert 'data-column="designation"' in detail.text
        assert "Totaux HT et facture" in detail.text
        assert "Empreinte SHA-256" not in detail.text
        assert "Somme des montants HT des lignes" in detail.text
        assert '<th scope="row">Page 1</th>' in detail.text
        assert detail.text.count('<td class="right number">250,00</td>') >= 4
        assert "Gros œuvre" in detail.text and "Béton" in detail.text
        assert re.search(r'Totaux HT et facture.*id="facture".*Facture du décompte', detail.text, re.DOTALL)
        assert '<option value="valider"' not in detail.text

        assert client.post("/logout", data={"csrf_token": csrf(client.get(url))}).status_code == 303
        login = client.get("/login")
        assert client.post("/login", data={
            "email": "direction@example.test", "password": password, "csrf_token": csrf(login),
        }).status_code == 303
        detail = client.get(url)
        assert detail.status_code == 403
        assert client.get(f"{url}/original").status_code == 403
        extraction_page = client.get("/tests/extraction")
        assert extraction_page.status_code == 200
        assert 'value="bordereau"' in extraction_page.text
        assert 'value="decompte"' not in extraction_page.text and 'value="facture"' not in extraction_page.text
        token = csrf(client.get(market_url))
        for action in ("confirmer-lecture", "decision", "extraire", "facture", "facture/verifier"):
            assert client.post(f"{url}/{action}", data={"csrf_token": token, "decision": "valider"}).status_code == 403
        assert client.post("/tests/extraction", data={"csrf_token": token, "profile": "decompte"}).status_code == 403

        assert client.post("/logout", data={"csrf_token": token}).status_code == 303
        assert client.post("/login", data={
            "email": "autre@example.test", "password": password, "csrf_token": csrf(client.get("/login")),
        }).status_code == 303
        assert client.get(url).status_code == 404
        assert client.get(f"{url}/original").status_code == 404
        assert client.get("/marches/creer").status_code == 403
        token = csrf(client.get("/dashboard"))
        assert client.post(f"{market_url}/bureau", data={"csrf_token": token, "bureau_id": other_bureau_id}).status_code == 403

        assert client.post("/logout", data={"csrf_token": token}).status_code == 303
        assert client.post("/login", data={
            "email": "direction@example.test", "password": password, "csrf_token": csrf(client.get("/login")),
        }).status_code == 303
        token = csrf(client.get(market_url))
        for _ in range(2):
            assert client.post(f"{market_url}/bureau", data={
                "csrf_token": token, "bureau_id": other_bureau_id,
            }).status_code == 303
        with SessionLocal() as db:
            assert {member.id for member in db.get(Marche, market_id).users if member.can_review} == {
                bureau_id, other_bureau_id,
            }
            assert len(db.scalars(select(User)).all()) == 3
