"""Shared column mixins. Tenant-owned tables use TenantMixin (company_id on every row)."""
import uuid
from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Uuid
from sqlalchemy.orm import Mapped, declared_attr, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


def check_in(column: str, values) -> str:
    """SQL text for a CHECK constraint limiting a column to a set of enum values."""
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class UUIDMixin:
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class TenantMixin:
    """Every company-owned record carries company_id, enforced by a foreign key.

    PostgreSQL row level security policies (see the first migration) additionally
    restrict every tenant table to the company set for the current request.
    """

    @declared_attr
    def company_id(cls) -> Mapped[uuid.UUID]:
        return mapped_column(
            Uuid, ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False, index=True
        )