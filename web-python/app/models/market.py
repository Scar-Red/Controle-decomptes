from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, Unicode, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, ExactDecimal, IdType, Timestamps, marche_user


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
