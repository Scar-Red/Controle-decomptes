from __future__ import annotations

from datetime import datetime
from typing import ClassVar

from sqlalchemy import BigInteger, DateTime, ForeignKey, Unicode, UnicodeText
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, IdType, Timestamps, marche_user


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


class PythonTotpState(Base):
    __tablename__ = "python_totp_state"

    user_id: Mapped[int] = mapped_column(IdType, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    secret_digest: Mapped[str] = mapped_column(Unicode(64))
    last_step: Mapped[int] = mapped_column(BigInteger)
