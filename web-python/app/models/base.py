from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Integer, JSON, Numeric, Table, Unicode
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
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
