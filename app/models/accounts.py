"""People who sign in: Platform Managers (internal role super_admin) and company staff."""
import enum
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin, check_in


class PlatformRole(str, enum.Enum):
    SUPER_ADMIN = "super_admin"  # internal identifier, shown to people as "Platform Manager"


class StaffRole(str, enum.Enum):
    COMPANY_ADMIN = "company_admin"
    RECEPTIONIST = "receptionist"


class AccountStatus(str, enum.Enum):
    PENDING = "pending"  # created at registration, enabled only after company approval
    ACTIVE = "active"
    DISABLED = "disabled"


ROLE_LABELS = {
    PlatformRole.SUPER_ADMIN.value: "Platform Manager",
    StaffRole.COMPANY_ADMIN.value: "Company Admin",
    StaffRole.RECEPTIONIST.value: "Receptionist",
}


class PlatformManager(UUIDMixin, TimestampMixin, db.Model):
    __tablename__ = "platform_managers"

    email: Mapped[str] = mapped_column(String(254), nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        String(20), nullable=False, default=PlatformRole.SUPER_ADMIN.value
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=AccountStatus.ACTIVE.value
    )
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("uq_platform_managers_email", func.lower(email), unique=True),
        CheckConstraint(check_in("role", PlatformRole), name="ck_platform_managers_role"),
        CheckConstraint(
            check_in("status", [AccountStatus.ACTIVE, AccountStatus.DISABLED]),
            name="ck_platform_managers_status",
        ),
    )

    @property
    def role_label(self) -> str:
        return ROLE_LABELS[self.role]


class StaffUser(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """A Company Admin or Receptionist. Employees are records, not accounts."""

    __tablename__ = "staff_users"

    email: Mapped[str] = mapped_column(String(254), nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=AccountStatus.PENDING.value
    )
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("uq_staff_users_company_email", "company_id", func.lower(email), unique=True),
        UniqueConstraint("company_id", "id", name="uq_staff_users_company_id_id"),
        CheckConstraint(check_in("role", StaffRole), name="ck_staff_users_role"),
        CheckConstraint(check_in("status", AccountStatus), name="ck_staff_users_status"),
    )

    @property
    def role_label(self) -> str:
        return ROLE_LABELS[self.role]