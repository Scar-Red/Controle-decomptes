"""Connection, schema initialization and SQL Server/SQLite locking."""

from __future__ import annotations

import os
from collections.abc import Generator
from functools import lru_cache
from typing import Any, TypeVar

from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateColumn
from sqlalchemy.sql import Select

from ..models import (
    Base, Decompte, Marche, MarcheLine, MarcheVersion, User, marche_user,
)


def database_url() -> URL:
    explicit = os.getenv("DATABASE_URL")
    if explicit:
        return make_url(explicit)

    connection = os.getenv("DB_CONNECTION") or ("sqlsrv" if os.getenv("DB_HOST") else "sqlite")
    if connection == "sqlite":
        return URL.create("sqlite+pysqlite", database=os.getenv("DB_DATABASE", "controle-decomptes.sqlite3"))
    if connection not in {"sqlsrv", "mssql"}:
        raise ValueError(f"Connexion SQL inconnue : {connection}")

    def affirmative(variable: str, default: str) -> str:
        return "yes" if os.getenv(variable, default).lower() in {"1", "true", "yes"} else "no"

    return URL.create(
        "mssql+pyodbc",
        username=os.environ["DB_USERNAME"],
        password=os.environ["DB_PASSWORD"],
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "1433")),
        database=os.getenv("DB_DATABASE", "controle_decomptes"),
        query={
            "driver": os.getenv("DB_DRIVER", "ODBC Driver 18 for SQL Server"),
            "Encrypt": affirmative("DB_ENCRYPT", "yes"),
            "TrustServerCertificate": affirmative("DB_TRUST_SERVER_CERTIFICATE", "no"),
        },
    )


def build_engine(url: URL | str) -> Engine:
    url = make_url(url)
    if url.get_backend_name() != "sqlite":
        return create_engine(url, pool_pre_ping=True, hide_parameters=True)

    options: dict[str, Any] = {"connect_args": {"check_same_thread": False, "timeout": 15}}
    if url.database in {None, "", ":memory:"}:
        options["poolclass"] = StaticPool
    engine = create_engine(url, hide_parameters=True, **options)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    return engine


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return build_engine(database_url())


def SessionLocal() -> Session:
    return Session(get_engine(), expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as db:
        yield db


def create_schema(engine: Engine | None = None) -> None:
    """Create the Python schema and add the known optional fields to older volumes."""
    engine = engine or get_engine()
    additions = {
        User.__table__: ("role", "two_factor_secret", "two_factor_recovery_codes", "two_factor_confirmed_at"),
        Marche.__table__: ("client", "prestataire", "amount_ht", "starts_on", "due_on"),
        MarcheLine.__table__: ("quantity", "amount_ht"),
        MarcheVersion.__table__: (
            "source_file_name", "source_file_path", "source_sha256",
            "source_uploaded_by", "source_uploader_name", "source_uploaded_at", "total_ht",
        ),
        Decompte.__table__: ("totals",),
    }
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        inspector = inspect(connection)
        quote = connection.dialect.identifier_preparer.quote

        for table, names in additions.items():
            existing = {column["name"] for column in inspector.get_columns(table.name)}
            for name in names:
                if name not in existing:
                    definition = CreateColumn(table.columns[name]).compile(dialect=connection.dialect)
                    connection.exec_driver_sql(f"ALTER TABLE {quote(table.name)} ADD {definition}")


def accessible_markets(user: User) -> Select[tuple[Marche]]:
    assignments = select(marche_user.c.marche_id).where(marche_user.c.user_id == user.id)
    return select(Marche).where(user.role in User.ROLES, Marche.id.in_(assignments))


def can_access_market(db: Session, user: User, marche_id: int) -> bool:
    return db.scalar(accessible_markets(user).where(Marche.id == marche_id)) is not None


Lockable = TypeVar("Lockable", User, Marche)


def _lock_row(db: Session, model: type[Lockable], identifier: int) -> Lockable | None:
    if db.get_bind().dialect.name == "sqlite":
        # SQLite reserves the write lock before reading the row.
        db.execute(text(f"UPDATE {model.__tablename__} SET id = id WHERE id = :id"), {"id": identifier})
    return db.scalar(
        select(model)
        .where(model.id == identifier)
        .with_hint(model, "WITH (UPDLOCK, HOLDLOCK, ROWLOCK)", dialect_name="mssql")
        .execution_options(populate_existing=True)
    )


def lock_market(db: Session, market_id: int) -> Marche | None:
    return _lock_row(db, Marche, market_id)


def lock_user(db: Session, user_id: int) -> User | None:
    return _lock_row(db, User, user_id)
