import re
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.controllers import accounts
from app.services.auth import hash_password
from app.db import Decompte, DecompteEvent, Marche, MarcheLine, MarcheVersion, SessionLocal, User, create_schema, get_engine
from app.main import create_app


PASSWORD = "mot-de-passe-de-test"
CONTRACT = {
    "reference": "TEST-VIDE", "name": "Marché retouché", "client": "Client exemple", "prestataire": "Société test",
    "starts_on": "2026-10-12", "due_on": "2028-07-01", "amount_ht": "1510,75",
}


def csrf(response):
    return re.search(r'name="csrf_token" value="([^"]+)"', response.text)[1]


def identity(response):
    return re.search(r'name="market_identity" value="([^"]+)"', response.text)[1]


def login(client, email):
    page = client.get("/login")
    response = client.post("/login", data={"email": email, "password": PASSWORD, "csrf_token": csrf(page)})
    assert response.status_code == 303
    return csrf(client.get(response.headers["location"], follow_redirects=True))


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    get_engine.cache_clear()
    monkeypatch.setattr(accounts, "limiter", accounts.RateLimit())
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{(tmp_path / 'actions.sqlite3').as_posix()}")
    monkeypatch.setenv("CONTROLE_APP_KEY", "dashboard-actions-test-key")
    monkeypatch.setenv("CONTROLE_COOKIE_SECURE", "0")
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path / "originaux"))
    create_schema()

    password = hash_password(PASSWORD)
    direction = User(name="Direction", email="direction@example.test", role=User.DIRECTION, password=password)
    bureau = User(name="Bureau", email="bureau@example.test", role=User.BUREAU_ORDRE, password=password)
    outsider = User(name="Autre bureau", email="autre@example.test", role=User.BUREAU_ORDRE, password=password)
    empty = Marche(reference="TEST-VIDE", name="Marché vide", starts_on=date(2026, 11, 1), users=[direction, bureau])
    active = Marche(reference="TEST-COURS", name="Marché en cours", starts_on=date(2026, 11, 1), users=[direction, bureau])
    empty_board = MarcheVersion(marche=empty, number=1, effective_on=empty.starts_on,
                               source_file_path="bordereaux/original.xlsx")
    active_board = MarcheVersion(marche=active, number=1, effective_on=active.starts_on)
    empty_board.lines.append(MarcheLine(code="L1", designation="Travaux", unit="m", unit_price=Decimal("250")))
    open_statement = Decompte(marche=active, marche_version=active_board, period="2026-12", version=1,
                              status=Decompte.A_CONTROLER, file_name="courant.pdf", file_path="decomptes/courant.pdf",
                              sha256="a" * 64)
    finalized = Decompte(marche=active, marche_version=active_board, period="2026-11", version=1,
                         status=Decompte.VALIDE, file_name="précédent.pdf", file_path="decomptes/precedent.pdf",
                         sha256="b" * 64)
    with SessionLocal() as db:
        db.add_all((empty_board, open_statement, finalized, outsider))
        db.commit()
        ids = empty.id, active.id, open_statement.id, finalized.id
    original = tmp_path / "originaux" / "bordereaux" / "original.xlsx"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"classeur de test")
    try:
        yield create_app(), ids, original
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def test_direction_can_update_and_remove_only_an_unused_market(dashboard):
    app, (empty, active, editable, _), original = dashboard
    with TestClient(app, follow_redirects=False) as client:
        token = login(client, "direction@example.test")
        edit_page = client.get(f"/marches/{empty}/modifier")
        assert edit_page.status_code == 200
        empty_form = {"csrf_token": token, "market_identity": identity(edit_page)}
        assert client.post(f"/marches/{empty}/modifier", data={**CONTRACT, **empty_form}).status_code == 303
        with SessionLocal() as db:
            market = db.get(Marche, empty)
            assert market.name == "Marché retouché"
            assert market.amount_ht == Decimal("1510.75")
            assert market.versions[0].effective_on == date(2026, 10, 12)
            assert {member.role for member in market.users} == set(User.ROLES)

        active_form = {"csrf_token": token, "market_identity": identity(client.get(f"/marches/{active}/modifier"))}
        change_active = {**CONTRACT, **active_form, "reference": "TEST-COURS"}
        invalid = client.post(f"/marches/{active}/modifier", data=change_active)
        assert invalid.status_code == 422
        assert "La date de démarrage est verrouillée" in invalid.text
        with SessionLocal() as db:
            db.get(Marche, active).starts_on = None
            db.commit()
        legacy = client.post(f"/marches/{active}/modifier", data={**change_active, "starts_on": ""})
        assert legacy.status_code == 303
        with SessionLocal() as db:
            market = db.get(Marche, active)
            assert market.starts_on is None
            assert market.versions[0].effective_on == date(2026, 11, 1)
        assert client.post(f"/marches/{active}/supprimer", data=active_form).status_code == 409
        assert client.post(f"/decomptes/{editable}/supprimer", data={"csrf_token": token}).status_code == 403
        assert client.post(f"/marches/{empty}/supprimer", data={}).status_code == 403
        deleted = client.post(f"/marches/{empty}/supprimer", data=empty_form)
        assert (deleted.status_code, deleted.headers["location"]) == (303, "/marches")
        assert client.get(f"/marches/{empty}").status_code == 404

    with SessionLocal() as db:
        assert db.get(Marche, empty) is None
        assert db.get(Marche, active) is not None
        assert db.scalar(select(MarcheLine.id)) is None
    assert not original.exists()


def test_stale_market_forms_refuse_to_modify_or_delete_a_reused_sqlite_id(dashboard):
    app, _, _ = dashboard
    with SessionLocal() as db:
        direction = db.scalar(select(User).where(User.role == User.DIRECTION))
        removed = Marche(reference="ANCIEN", name="Ancien marché", users=[direction])
        db.add(removed)
        db.commit()
        reused_id = removed.id
    with TestClient(app, follow_redirects=False) as client:
        token = login(client, "direction@example.test")
        location = f"/marches/{reused_id}"
        stale = {"csrf_token": token, "market_identity": identity(client.get(f"{location}/modifier"))}
        assert client.post(f"{location}/supprimer", data=stale).status_code == 303

        with SessionLocal() as db:
            direction = db.scalar(select(User).where(User.role == User.DIRECTION))
            replacement = Marche(reference="REMPLACEMENT", name="Autre marché", users=[direction])
            db.add(replacement)
            db.commit()
            assert replacement.id == reused_id

        edit = client.post(f"{location}/modifier", data={**CONTRACT, **stale, "reference": "ANCIEN"})
        remove = client.post(f"{location}/supprimer", data=stale)
        assert edit.status_code == remove.status_code == 409
        for reply in (edit, remove):
            assert "Le formulaire a expiré." in reply.text
            assert identity(reply) != stale["market_identity"]
        with SessionLocal() as db:
            assert db.get(Marche, reused_id).reference == "REMPLACEMENT"


def test_bureau_can_delete_any_statement_on_an_assigned_market(dashboard):
    app, (empty, _, editable, finalized), _ = dashboard
    with TestClient(app, follow_redirects=False) as client:
        token = login(client, "autre@example.test")
        assert client.post(f"/decomptes/{editable}/supprimer", data={"csrf_token": token}).status_code == 404
        assert client.post("/logout", data={"csrf_token": token}).status_code == 303

        token = login(client, "bureau@example.test")
        assert client.get(f"/marches/{empty}/modifier").status_code == 403
        assert client.post(f"/marches/{empty}/supprimer", data={"csrf_token": token}).status_code == 403
        assert client.post(f"/decomptes/{finalized}/supprimer", data={"csrf_token": token}).status_code == 409
        assert client.post(f"/decomptes/{editable}/supprimer", data={}).status_code == 403
        dashboard_page = client.get("/dashboard")
        assert "courant.pdf" in dashboard_page.text and "Modifier un décompte" not in dashboard_page.text
        current_page = client.get(f"/decomptes/{editable}")
        key = re.search(r'name="statement_identity" value="([^"]+)"', current_page.text)[1]
        deleted = client.post(f"/decomptes/{editable}/supprimer", data={"csrf_token": token, "statement_identity": key})
        assert (deleted.status_code, deleted.headers["location"]) == (303, "/decomptes")
        assert "courant.pdf" not in client.get("/dashboard").text
        assert "courant.pdf" not in client.get("/decomptes").text
        assert "courant.pdf" not in client.get("/decomptes?status=REJETE").text
        assert client.get(f"/decomptes/{editable}/original").status_code == 404
        finalized_page = client.get(f"/decomptes/{finalized}")
        key = re.search(r'name="statement_identity" value="([^"]+)"', finalized_page.text)[1]
        assert client.post(f"/decomptes/{finalized}/supprimer", data={"csrf_token": token,
                           "statement_identity": key}).status_code == 303

    with SessionLocal() as db:
        assert db.get(Decompte, editable) is None and db.get(Decompte, finalized) is None
        assert db.scalar(select(DecompteEvent).where(DecompteEvent.decompte_id == editable)) is None


def test_swagger_requires_a_session_and_documents_the_current_forms(dashboard, monkeypatch):
    app, _, _ = dashboard
    with TestClient(app, follow_redirects=False) as client:
        assert client.get("/docs").status_code == 404

    monkeypatch.setenv("CONTROLE_API_DOCS", "1")
    with TestClient(create_app(), follow_redirects=False) as client:
        for path in ("/docs", "/openapi.json", "/api/csrf"):
            response = client.get(path)
            assert (response.status_code, response.headers["location"]) == (303, "/login")
        token = login(client, "bureau@example.test")
        assert client.get("/api/csrf").json() == {"csrf_token": token}
        assert client.get("/docs").status_code == 200
        paths = client.get("/openapi.json").json()["paths"]
        assert "/decomptes/{statement_id}/lignes" not in paths
        deposit = paths["/decomptes/traiter"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
        assert deposit["required"] == ["csrf_token", "marche_id"]
        assert deposit["properties"]["decompte_5"]["format"] == "binary"
        deletion = paths["/decomptes/{statement_id}/supprimer"]["post"]["requestBody"]["content"]
        assert deletion["application/x-www-form-urlencoded"]["schema"]["required"] == ["csrf_token", "statement_identity"]
