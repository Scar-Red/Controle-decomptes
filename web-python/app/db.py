"""SQLAlchemy mappings for the existing controle_decomptes schema."""

from __future__ import annotations

import os
from collections.abc import Generator
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import lru_cache
from typing import Any, ClassVar, TypeVar

from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    Table,
    Unicode,
    UnicodeText,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateColumn
from sqlalchemy.sql import Select
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ExactDecimal(TypeDecorator[Decimal]):
    """Store six-decimal amounts without SQLite's float conversion."""

    impl = Numeric
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(Unicode(24))
        return dialect.type_descriptor(Numeric(18, 6))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        amount = Decimal(str(value))
        if not amount.is_finite() or abs(amount) > Decimal("999999999999.999999"):
            raise ValueError("Le montant dépasse la précision autorisée.")
        rounded = amount.quantize(Decimal("0.000001"))
        if rounded != amount:
            raise ValueError("Le montant ne peut pas avoir plus de six décimales.")
        return format(rounded, "f") if dialect.name == "sqlite" else rounded

    def process_result_value(self, value, dialect):
        return Decimal(str(value)).quantize(Decimal("0.000001")) if value is not None else None


class Base(DeclarativeBase):
    pass


IdType = BigInteger().with_variant(Integer, "sqlite")
JsonType = JSON(none_as_null=True)


class Timestamps:
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


marche_user = Table(
    "marche_user",
    Base.metadata,
    Column("marche_id", IdType, ForeignKey("marches.id"), primary_key=True),
    Column("user_id", IdType, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
)


class User(Timestamps, Base):
    __tablename__ = "users"

    BUREAU_ORDRE: ClassVar[str] = "bureau_ordre"
    DIRECTION: ClassVar[str] = "direction"
    ROLES: ClassVar[tuple[str, ...]] = (BUREAU_ORDRE, DIRECTION)

    id: Mapped[int] = mapped_column(IdType, primary_key=True)
    name: Mapped[str] = mapped_column(Unicode(255))
    email: Mapped[str] = mapped_column(Unicode(255), unique=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    password: Mapped[str] = mapped_column(Unicode(255))
    role: Mapped[str | None] = mapped_column(Unicode(24))
    two_factor_secret: Mapped[str | None] = mapped_column(UnicodeText)
    two_factor_recovery_codes: Mapped[str | None] = mapped_column(UnicodeText)
    two_factor_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    marches: Mapped[list[Marche]] = relationship(secondary=marche_user, back_populates="users")

    @property
    def can_deposit(self) -> bool:
        return self.role == self.BUREAU_ORDRE

    @property
    def can_review(self) -> bool:
        return self.role == self.BUREAU_ORDRE

    @property
    def can_create_market(self) -> bool:
        return self.role == self.DIRECTION


class Marche(Timestamps, Base):
    __tablename__ = "marches"

    id: Mapped[int] = mapped_column(IdType, primary_key=True)
    reference: Mapped[str] = mapped_column(Unicode(64), unique=True)
    name: Mapped[str] = mapped_column(Unicode(255))
    client: Mapped[str | None] = mapped_column(Unicode(255))
    prestataire: Mapped[str | None] = mapped_column(Unicode(255))
    amount_ht: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    starts_on: Mapped[date | None] = mapped_column(Date)
    due_on: Mapped[date | None] = mapped_column(Date)
    users: Mapped[list[User]] = relationship(secondary=marche_user, back_populates="marches")
    versions: Mapped[list[MarcheVersion]] = relationship(
        back_populates="marche",
        order_by=lambda: (MarcheVersion.effective_on.desc(), MarcheVersion.number.desc()),
    )


class MarcheVersion(Timestamps, Base):
    __tablename__ = "marche_versions"
    __table_args__ = (
        UniqueConstraint("marche_id", "number"),
        Index("py_marche_versions_effective_idx", "marche_id", "effective_on"),
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True)
    marche_id: Mapped[int] = mapped_column(IdType, ForeignKey("marches.id"))
    number: Mapped[int] = mapped_column(Integer)
    effective_on: Mapped[date] = mapped_column(Date)
    source_file_name: Mapped[str | None] = mapped_column(Unicode(255))
    source_file_path: Mapped[str | None] = mapped_column(Unicode(255))
    source_sha256: Mapped[str | None] = mapped_column(Unicode(64))
    source_uploaded_by: Mapped[int | None] = mapped_column(IdType)
    source_uploader_name: Mapped[str | None] = mapped_column(Unicode(255))
    source_uploaded_at: Mapped[datetime | None] = mapped_column(DateTime)
    total_ht: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    marche: Mapped[Marche] = relationship(back_populates="versions")
    lines: Mapped[list[MarcheLine]] = relationship(
        back_populates="marche_version", order_by=lambda: MarcheLine.id
    )


class MarcheLine(Base):
    __tablename__ = "marche_lines"
    __table_args__ = (UniqueConstraint("marche_version_id", "code"),)

    id: Mapped[int] = mapped_column(IdType, primary_key=True)
    marche_version_id: Mapped[int] = mapped_column(IdType, ForeignKey("marche_versions.id"))
    code: Mapped[str] = mapped_column(Unicode(64))
    designation: Mapped[str] = mapped_column(Unicode(512))
    unit: Mapped[str] = mapped_column(Unicode(64))
    quantity: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    unit_price: Mapped[Decimal] = mapped_column(ExactDecimal())
    amount_ht: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    marche_version: Mapped[MarcheVersion] = relationship(back_populates="lines")


class Decompte(Timestamps, Base):
    __tablename__ = "decomptes"
    __table_args__ = (
        UniqueConstraint("marche_id", "period", "version"),
        Index("decomptes_effective_history_idx", "marche_id", "period", "status", "superseded_at"),
    )

    EXTRACTION_EN_COURS: ClassVar[str] = "EXTRACTION_EN_COURS"
    EXTRACTION_ECHOUEE: ClassVar[str] = "EXTRACTION_ECHOUEE"
    A_CONTROLER: ClassVar[str] = "A_CONTROLER"
    A_CORRIGER: ClassVar[str] = "A_CORRIGER"
    BLOQUE: ClassVar[str] = "BLOQUE"
    EN_ALERTE: ClassVar[str] = "EN_ALERTE"
    CONFORME: ClassVar[str] = "CONFORME"
    VALIDE: ClassVar[str] = "VALIDE"
    REJETE: ClassVar[str] = "REJETE"

    id: Mapped[int] = mapped_column(IdType, primary_key=True)
    marche_id: Mapped[int] = mapped_column(IdType, ForeignKey("marches.id"))
    marche_version_id: Mapped[int] = mapped_column(IdType, ForeignKey("marche_versions.id"))
    period: Mapped[str] = mapped_column(Unicode(7))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Unicode(24))
    extraction_attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    file_name: Mapped[str] = mapped_column(Unicode(255))
    file_path: Mapped[str] = mapped_column(Unicode(255), unique=True)
    sha256: Mapped[str] = mapped_column(Unicode(64))
    lines: Mapped[list[dict[str, Any]] | None] = mapped_column(JsonType)
    totals: Mapped[list[dict[str, Any]] | None] = mapped_column(JsonType)
    issues: Mapped[list[dict[str, Any] | str] | None] = mapped_column(JsonType)
    anomalies: Mapped[list[dict[str, Any]] | None] = mapped_column(JsonType)
    validated_at: Mapped[datetime | None] = mapped_column(DateTime)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime)
    marche: Mapped[Marche] = relationship()
    marche_version: Mapped[MarcheVersion] = relationship()
    events: Mapped[list[DecompteEvent]] = relationship(
        back_populates="decompte", order_by=lambda: DecompteEvent.id.desc()
    )
    invoices: Mapped[list[DecompteInvoice]] = relationship(
        back_populates="decompte", order_by=lambda: DecompteInvoice.id.desc()
    )

    @property
    def invoice(self) -> DecompteInvoice | None:
        return self.invoices[0] if self.invoices else None


class DecompteEvent(Base):
    __tablename__ = "decompte_events"
    __table_args__ = (Index("py_decompte_events_record_idx", "decompte_id", "id"),)

    id: Mapped[int] = mapped_column(IdType, primary_key=True)
    decompte_id: Mapped[int] = mapped_column(IdType, ForeignKey("decomptes.id"))
    actor_id: Mapped[int | None] = mapped_column(IdType)
    actor_name: Mapped[str | None] = mapped_column(Unicode(255))
    action: Mapped[str] = mapped_column(Unicode(48))
    justification: Mapped[str | None] = mapped_column(UnicodeText)
    details: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decompte: Mapped[Decompte] = relationship(back_populates="events")


class DecompteInvoice(Timestamps, Base):
    __tablename__ = "decompte_invoices"
    __table_args__ = (Index("py_decompte_invoices_record_idx", "decompte_id", "id"),)

    EN_ATTENTE: ClassVar[str] = "EN_ATTENTE"
    A_CONTROLER: ClassVar[str] = "A_CONTROLER"
    CONFORME: ClassVar[str] = "CONFORME"
    BLOQUE: ClassVar[str] = "BLOQUE"

    id: Mapped[int] = mapped_column(IdType, primary_key=True)
    decompte_id: Mapped[int] = mapped_column(IdType, ForeignKey("decomptes.id"))
    file_name: Mapped[str] = mapped_column(Unicode(180))
    file_path: Mapped[str] = mapped_column(Unicode(255), unique=True)
    sha256: Mapped[str] = mapped_column(Unicode(64))
    status: Mapped[str] = mapped_column(Unicode(24))
    results: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    decompte: Mapped[Decompte] = relationship(back_populates="invoices")


class PythonJob(Timestamps, Base):
    __tablename__ = "python_jobs"
    __table_args__ = (
        Index("py_jobs_ready_idx", "status", "available_at", "id"),
        Index("py_jobs_claimed_idx", "status", "claimed_at"),
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True)
    kind: Mapped[str] = mapped_column(Unicode(48))
    record_id: Mapped[int] = mapped_column(IdType)
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    status: Mapped[str] = mapped_column(Unicode(20), default="pending", server_default="pending")
    available_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime)
    lease_token: Mapped[str | None] = mapped_column(Unicode(36))
    last_error: Mapped[str | None] = mapped_column(UnicodeText)


class PythonTotpState(Base):
    __tablename__ = "python_totp_state"

    user_id: Mapped[int] = mapped_column(IdType, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    secret_digest: Mapped[str] = mapped_column(Unicode(64))
    last_step: Mapped[int] = mapped_column(BigInteger)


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
