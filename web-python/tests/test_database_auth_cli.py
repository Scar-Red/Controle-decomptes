import base64
import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pyotp
import pytest
from sqlalchemy import inspect, select
from sqlalchemy.dialects import mssql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable
from starlette.exceptions import HTTPException
from starlette.requests import Request

from app.services import auth
from app.cli import main
from app.db import (
    Decompte, Marche, MarcheLine, MarcheVersion, SessionLocal, User,
    build_engine, can_access_market, create_schema, database_url, get_engine,
)


PHP_KEY = "base64:" + base64.b64encode(bytes(range(32))).decode()
PHP_HASH = "$2y$04$ZwdVEBbg7z1O/YiIfq.6aOgRXHOA9/ObhMh.JTnwDnAVNvlbDmPz."
PHP_SECRET = (
    "eyJpdiI6Ims1T1RrNU9UazVPVGs1T1RrNU9Ua3c9PSIsInZhbHVlIjoiR1AwVmhmNS9UWHNvREJxOVhZRC9mK1MydXZFaVZEL1IwY3"
    "FUbXZleGVFWT0iLCJtYWMiOiJjZDI0MmI0MjUyMTU1OTI0MThlZDkxNzU3NTVjZjY0MTViM2MyZGFkZTIwODg3MjJlYmQ5OGNhM2U4"
    "NDhmOWQ3IiwidGFnIjoiIn0="
)


@pytest.fixture
def db():
    engine = build_engine("sqlite://")
    create_schema(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


@pytest.fixture
def cli_database(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'application.sqlite').as_posix()}")
    monkeypatch.setenv("CONTROLE_USER_PASSWORD", "Mot-de-passe-fictif-1")
    monkeypatch.setenv("APP_ENV", "testing")
    get_engine.cache_clear()
    assert main(["init"]) == 0
    try:
        yield
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def test_legacy_database_is_completed_without_erasing_existing_rows():
    engine = build_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE marches (id INTEGER PRIMARY KEY, reference VARCHAR(64) UNIQUE, name VARCHAR(255), created_at DATETIME, updated_at DATETIME)"
        )
        connection.exec_driver_sql("INSERT INTO marches (id, reference, name) VALUES (1, 'OLD', 'Ancien')")
        connection.exec_driver_sql(
            "CREATE TABLE marche_versions (id INTEGER PRIMARY KEY, marche_id INTEGER, number INTEGER, "
            "effective_on DATE, created_at DATETIME, updated_at DATETIME)"
        )
        connection.exec_driver_sql("INSERT INTO marche_versions (id, marche_id, number) VALUES (1, 1, 1)")
        connection.exec_driver_sql(
            "CREATE TABLE marche_lines (id INTEGER PRIMARY KEY, marche_version_id INTEGER, "
            "code VARCHAR(64), designation VARCHAR(512), unit VARCHAR(64), unit_price VARCHAR(24))"
        )
        connection.exec_driver_sql(
            "INSERT INTO marche_lines VALUES (1, 1, 'OLD-LINE', 'Prestation', 'm', '12.500000')"
        )

    create_schema(engine)
    create_schema(engine)

    with Session(engine) as session:
        market = session.get(Marche, 1)
        assert market is not None and market.reference == "OLD"
        assert market.client is None and market.amount_ht is None and market.starts_on is None
        line = session.get(MarcheLine, 1)
        assert line.quantity is None and line.unit_price == Decimal("12.5")
        assert line.amount_ht is None and session.get(MarcheVersion, 1).total_ht is None
    assert "python_jobs" in inspect(engine).get_table_names()
    engine.dispose()


def test_exact_decimal_and_table_shape_are_compatible_with_both_dialects(db):
    market = Marche(reference="M-FICTIF", name="Marché fictif", amount_ht=Decimal("999999999999.999999"))
    version = MarcheVersion(marche=market, number=1, effective_on=date(2026, 11, 30))
    version.lines = [MarcheLine(code="A1", designation="Voirie", unit="m", unit_price=Decimal("999999999999.000001"))]
    db.add_all([market, version])
    db.commit()
    db.expire_all()

    assert market.amount_ht == Decimal("999999999999.999999")
    assert version.lines[0].unit_price == Decimal("999999999999.000001")
    assert "NUMERIC(18, 6)" in str(CreateTable(Marche.__table__).compile(dialect=mssql.dialect())).upper()
    assert "NVARCHAR(MAX)" in str(CreateTable(Decompte.__table__).compile(dialect=mssql.dialect())).upper()


def test_odbc_environment_preserves_literal_credentials_without_expanding_them(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_CONNECTION", "sqlsrv")
    monkeypatch.setenv("DB_HOST", "sqlserver")
    monkeypatch.setenv("DB_USERNAME", "fictif")
    monkeypatch.setenv("DB_PASSWORD", ":@/A;B%")
    monkeypatch.setenv("DB_TRUST_SERVER_CERTIFICATE", "true")

    config = database_url()
    assert config.drivername == "mssql+pyodbc"
    assert config.host == "sqlserver"
    assert config.password == ":@/A;B%"
    assert config.query["TrustServerCertificate"] == "yes"
    assert str(config).find(config.password) == -1


def test_php_bcrypt_hash_is_usable_and_migrated_login_keeps_role(db):
    user = User(name="Direction", email="direction@example.test", password=PHP_HASH, role=User.DIRECTION)
    db.add(user)
    db.commit()

    assert auth.authenticate(db, " DIRECTION@example.test ", "Motdepasse-de-compatibilité") is user
    assert auth.authenticate(db, user.email, "pas-le-bon") is None
    assert auth.verify_password("Motdepasse-de-compatibilité", PHP_HASH)
    hashed = auth.hash_password("nouveau-mot-de-passe")
    assert hashed.startswith("$2y$") and auth.verify_password("nouveau-mot-de-passe", hashed)
    assert not auth.verify_password("a" * 73, hashed)


def test_login_and_csrf_rotate_at_authentication_boundaries(db):
    user = User(name="Direction", email="direction@example.test", password=PHP_HASH, role=User.DIRECTION)
    db.add(user)
    db.commit()
    request = Request({"type": "http", "session": {}})

    old_token = auth.csrf_token(request)
    assert auth.verify_csrf(request, old_token)
    auth.login_user(request, user)
    assert auth.current_user(request, db) is user
    new_token = auth.csrf_token(request)
    assert new_token != old_token
    with pytest.raises(HTTPException, match="403"):
        auth.verify_csrf(request, old_token)

    user.password = auth.hash_password("nouveau-mot-de-passe")
    db.commit()
    assert auth.current_user(request, db) is None
    auth.logout_user(request)
    assert not request.session


def test_legacy_role_has_no_market_access_and_cannot_reuse_a_session(db):
    market = Marche(reference="RESTANT", name="Marché")
    user = User(name="Ancien compte", email="ancien@example.test", password=PHP_HASH, role=User.DIRECTION, marches=[market])
    db.add(user)
    db.commit()
    request = Request({"type": "http", "session": {}})
    auth.login_user(request, user)
    assert auth.current_user(request, db) is user
    assert can_access_market(db, user, market.id)

    user.role = "administrateur"
    db.commit()
    assert auth.authenticate(db, user.email, "Motdepasse-de-compatibilité") is None
    assert auth.current_user(request, db) is None
    assert not user.can_create_market
    assert not can_access_market(db, user, market.id)
    assert User.ROLES == ("bureau_ordre", "direction")


def test_fortify_encrypted_totp_and_recovery_only_work_once(db, monkeypatch):
    monkeypatch.delenv("APP_KEY", raising=False)
    monkeypatch.setenv("CONTROLE_APP_KEY", PHP_KEY)
    assert auth.decrypt_laravel_string(PHP_SECRET) == "JBSWY3DPEHPK3PXP"
    monkeypatch.setattr(auth.time, "time", lambda: 1_800_000_000)
    now = datetime.fromtimestamp(1_800_000_000, timezone.utc)
    user = User(
        name="Direction", email="direction@example.test", password=PHP_HASH,
        two_factor_secret=PHP_SECRET, two_factor_confirmed_at=now.replace(tzinfo=None),
        two_factor_recovery_codes=auth.encrypt_laravel_string(json.dumps(["abcdef0123-abcdefghij", "abcdef0124-abcdefghij"])),
    )
    db.add(user)
    db.commit()

    code = pyotp.TOTP("JBSWY3DPEHPK3PXP").at(now)
    assert auth.verify_second_factor(db, user, code)
    db.commit()
    assert not auth.verify_second_factor(db, user, code)
    db.rollback()

    assert auth.verify_second_factor(db, user, "abcdef0123-abcdefghij")
    db.commit()
    assert not auth.verify_second_factor(db, user, "abcdef0123-abcdefghij")
    assert json.loads(auth.decrypt_laravel_string(user.two_factor_recovery_codes)) == ["abcdef0124-abcdefghij"]


def test_mfa_confirmation_and_enrollment_preserve_pending_state(db, monkeypatch):
    monkeypatch.delenv("APP_KEY", raising=False)
    monkeypatch.setenv("CONTROLE_APP_KEY", PHP_KEY)
    monkeypatch.setattr(auth.time, "time", lambda: 1_800_000_000)
    user = User(name="Direction", email="direction@example.test", password=PHP_HASH, role=User.DIRECTION)
    db.add(user)
    db.commit()

    request = Request({"type": "http", "session": {}})
    auth.login_user(request, user)
    secret = auth.start_mfa(user)
    db.commit()
    assert not auth.mfa_required(user)
    assert auth.current_user(request, db) is user
    assert auth.start_mfa(user) == secret
    current_time = datetime.fromtimestamp(1_800_000_000, timezone.utc)
    code = pyotp.TOTP(secret).at(current_time)

    codes = auth.confirm_mfa(db, user, code)
    db.commit()
    assert len(codes) == 8 and len(set(codes)) == 8
    assert auth.mfa_required(user)
    assert auth.current_user(request, db) is None
    auth.begin_mfa(request, user)
    assert auth.pending_mfa_user(request, db) is user
    monkeypatch.setattr(auth.time, "time", lambda: 1_800_000_301)
    assert auth.pending_mfa_user(request, db) is None

    assert set(codes).isdisjoint(auth.regenerate_recovery_codes(user))
    auth.disable_mfa(user)
    assert not auth.mfa_required(user) and user.two_factor_recovery_codes is None


def test_cli_provision_and_referentiel_keep_existing_assignments(cli_database, tmp_path):
    assert main(["demo"]) == 0
    assert main(["demo"]) == 0
    args = ["provision", "personne@example.test", User.DIRECTION, "--name", "Direction fictive"]
    assert main([*args, "--marche", "m-001"]) == 0
    assert main(args) == 2
    assert main([*args, "--replace"]) == 0

    board = tmp_path / "test-board.json"
    board.write_text(json.dumps({
        "reference": "M-001", "name": "Nom transmis par la source", "number": 2, "effective_on": "2026-11-01",
        "lines": [{"code": " é-1 ", "designation": "Béton", "unit": "m3", "unit_price": "99.999999"}],
    }), encoding="utf-8")
    assert main(["referentiel", str(board)]) == 0
    assert main(["referentiel", str(board)]) == 2

    with SessionLocal() as session:
        user = session.scalars(select(User)).one()
        market = session.scalars(select(Marche)).one()
        assert user.can_create_market and not user.can_review and can_access_market(session, user, market.id)
        assert market.name == "Marché de démonstration"
        assert [version.number for version in market.versions] == [2, 1]
        assert market.versions[0].lines[0].code == "É-1"
        assert market.versions[0].lines[0].unit_price == Decimal("99.999999")
