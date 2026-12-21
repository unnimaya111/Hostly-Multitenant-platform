"""People who sign in: Platform Managers (internal role super_admin) and company staff."""
import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin, check_in, utcnow


class PlatformRole(str, enum.Enum):
    SUPER_ADMIN = "super_admin"  # internal identifier, shown to people as "Platform Manager"


class StaffRole(str, enum.Enum):
    COMPANY_ADMIN = "company_admin"
    RECEPTIONIST = "receptionist"


class AccountStatus(str, enum.Enum):
    PENDING = "pending"  # created at registration, enabled only after company approval
    ACTIVE = "active"
    DISABLED = "disabled"


class TokenPurpose(str, enum.Enum):
    INVITE = "invite"
    RESET = "reset"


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

    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    login_id: Mapped[str | None] = mapped_column(String(32))
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=AccountStatus.PENDING.value
    )
    can_manage_recruitment: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("uq_staff_users_company_email", "company_id", func.lower(email), unique=True),
        Index(
            "uq_staff_users_company_login_id",
            "company_id",
            func.lower(login_id),
            unique=True,
            postgresql_where=text("login_id IS NOT NULL"),
        ),
        UniqueConstraint("company_id", "id", name="uq_staff_users_company_id_id"),
        CheckConstraint(check_in("role", StaffRole), name="ck_staff_users_role"),
        CheckConstraint(check_in("status", AccountStatus), name="ck_staff_users_status"),
        CheckConstraint(
            "role <> 'company_admin' OR (email IS NOT NULL AND length(btrim(email)) > 0)",
            name="ck_staff_users_admin_email",
        ),
        CheckConstraint(
            "role <> 'receptionist' OR (login_id IS NOT NULL AND login_id ~ '^[a-z0-9._-]{3,32}$')",
            name="ck_staff_users_receptionist_login_id",
        ),
        CheckConstraint(
            "login_id IS NULL OR login_id ~ '^[a-z0-9._-]{3,32}$'",
            name="ck_staff_users_login_id_format",
        ),
    )

    @property
    def role_label(self) -> str:
        return ROLE_LABELS[self.role]

    @property
    def has_recruitment_access(self) -> bool:
        if self.status != AccountStatus.ACTIVE.value:
            return False
        return self.role == StaffRole.COMPANY_ADMIN.value or bool(self.can_manage_recruitment)


class StaffToken(UUIDMixin, TenantMixin, db.Model):
    """Single-use hashed token for staff invitations (72h) and password resets (1h)."""

    __tablename__ = "staff_tokens"

    staff_user_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String(20), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    issued_by_audience: Mapped[str] = mapped_column(String(20), nullable=False)
    issued_by_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "staff_user_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_staff_tokens_staff_user",
            ondelete="CASCADE",
        ),
        CheckConstraint(check_in("purpose", TokenPurpose), name="ck_staff_tokens_purpose"),
        CheckConstraint(
            "issued_by_audience IN ('platform', 'staff')",
            name="ck_staff_tokens_issued_by_audience",
        ),
    )


class Visitor(UUIDMixin, TimestampMixin, db.Model):
    """Global self-registered visitor account shared across companies (D1)."""

    __tablename__ = "visitors"

    email: Mapped[str] = mapped_column(String(254), nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(30))
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=AccountStatus.ACTIVE.value
    )
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("uq_visitors_email", func.lower(email), unique=True),
        CheckConstraint("length(btrim(email)) > 0", name="ck_visitors_email_not_blank"),
        CheckConstraint("length(btrim(full_name)) > 0", name="ck_visitors_full_name_not_blank"),
        CheckConstraint(
            check_in("status", [AccountStatus.ACTIVE, AccountStatus.DISABLED]),
            name="ck_visitors_status",
        ),
    )

    @property
    def role_label(self) -> str:
        return "Visitor"