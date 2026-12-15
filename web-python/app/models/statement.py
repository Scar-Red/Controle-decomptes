from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import DateTime, ForeignKey, Index, Integer, Unicode, UnicodeText, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, IdType, JsonType, Timestamps, utcnow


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
