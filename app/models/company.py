"""Companies and their registration applications.

Two separate statuses are kept on purpose:
- Company.status is the operational state of the tenant (inactive until approved).
- CompanyApplication.status is where the registration review stands.
"""
import enum
import uuid
from datetime import date, datetime, time

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    Time,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin, check_in, utcnow


class CompanyStatus(str, enum.Enum):
    INACTIVE = "inactive"  # exists (so its status page works) but is not approved yet
    ACTIVE = "active"
    SUSPENDED = "suspended"
    CANCELLED = "cancelled"


class ApplicationStatus(str, enum.Enum):
    PENDING = "pending"
    UNDER_REVIEW = "under_review"
    INFORMATION_REQUESTED = "information_requested"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class ReviewAction(str, enum.Enum):
    SUBMITTED = "submitted"
    REVIEW_STARTED = "review_started"
    INFORMATION_REQUESTED = "information_requested"
    INFORMATION_PROVIDED = "information_provided"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class Company(UUIDMixin, TimestampMixin, db.Model):
    """The tenant. Holds identity only; it has no RLS so a company's public status page can be found by slug."""

    __tablename__ = "companies"

    slug: Mapped[str] = mapped_column(String(63), nullable=False, unique=True)
    legal_name: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=CompanyStatus.INACTIVE.value
    )
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    logo_stored_name: Mapped[str | None] = mapped_column(String(80))
    logo_content_type: Mapped[str | None] = mapped_column(String(100))
    cover_stored_name: Mapped[str | None] = mapped_column(String(80))
    cover_content_type: Mapped[str | None] = mapped_column(String(100))
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="UTC", server_default=text("'UTC'")
    )
    pending_expiry_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=48, server_default=text("48")
    )
    slot_duration_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30, server_default=text("30")
    )
    close_second_saturdays: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    accepts_general_cvs: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    application: Mapped["CompanyApplication | None"] = relationship(
        back_populates="company", uselist=False
    )

    __table_args__ = (
        UniqueConstraint("logo_stored_name", name="uq_companies_logo_stored_name"),
        UniqueConstraint("cover_stored_name", name="uq_companies_cover_stored_name"),
        CheckConstraint(check_in("status", CompanyStatus), name="ck_companies_status"),
        CheckConstraint(
            "slug ~ '^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$'", name="ck_companies_slug_format"
        ),
        CheckConstraint(
            "(logo_stored_name IS NULL) = (logo_content_type IS NULL)",
            name="ck_companies_logo_pair",
        ),
        CheckConstraint(
            "(cover_stored_name IS NULL) = (cover_content_type IS NULL)",
            name="ck_companies_cover_pair",
        ),
        CheckConstraint(
            "length(btrim(timezone)) > 0",
            name="ck_companies_timezone_not_blank",
        ),
        CheckConstraint(
            "pending_expiry_hours >= 1 AND pending_expiry_hours <= 336",
            name="ck_companies_pending_expiry_hours",
        ),
        CheckConstraint(
            "slot_duration_minutes IN (15, 20, 30, 45, 60)",
            name="ck_companies_slot_duration_minutes",
        ),
    )


class CompanyApplication(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    __tablename__ = "company_applications"

    reference: Mapped[str] = mapped_column(String(24), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default=ApplicationStatus.PENDING.value
    )
    # Company details as submitted
    company_type: Mapped[str] = mapped_column(String(60), nullable=False)
    industry: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    website: Mapped[str | None] = mapped_column(String(255))
    business_email: Mapped[str] = mapped_column(String(254), nullable=False)
    business_phone: Mapped[str | None] = mapped_column(String(30))
    country: Mapped[str] = mapped_column(String(80), nullable=False)
    state_region: Mapped[str | None] = mapped_column(String(80))
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    address: Mapped[str] = mapped_column(Text, nullable=False)
    # Authorised representative (becomes the first Company Admin)
    rep_name: Mapped[str] = mapped_column(String(120), nullable=False)
    rep_designation: Mapped[str] = mapped_column(String(80), nullable=False)
    rep_email: Mapped[str] = mapped_column(String(254), nullable=False)
    rep_phone: Mapped[str | None] = mapped_column(String(30))
    proposed_departments: Mapped[str | None] = mapped_column(Text)
    staffing_needs: Mapped[str | None] = mapped_column(Text)
    # JSON list of {"department": str, "employees_needed": int} additional hires requested at onboarding.
    department_staffing: Mapped[str | None] = mapped_column(Text)
    employee_count: Mapped[int | None] = mapped_column(Integer)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    company: Mapped[Company] = relationship(back_populates="application")
    documents: Mapped[list["ApplicationDocument"]] = relationship(back_populates="application")
    reviews: Mapped[list["ApplicationReview"]] = relationship(
        back_populates="application", order_by="ApplicationReview.created_at"
    )
    response_tokens: Mapped[list["ApplicationResponseToken"]] = relationship(
        back_populates="application"
    )

    @property
    def logo_document(self) -> "ApplicationDocument | None":
        for doc in self.documents:
            if doc.doc_type == "company_logo":
                return doc
        return None

    @property
    def cover_document(self) -> "ApplicationDocument | None":
        for doc in self.documents:
            if doc.doc_type == "company_cover":
                return doc
        return None

    @property
    def supporting_documents(self) -> list["ApplicationDocument"]:
        return [
            doc
            for doc in self.documents
            if doc.doc_type not in ("company_logo", "company_cover")
        ]

    __table_args__ = (
        UniqueConstraint("company_id", name="uq_company_applications_company"),
        UniqueConstraint("company_id", "id", name="uq_company_applications_company_id_id"),
        CheckConstraint(check_in("status", ApplicationStatus), name="ck_company_applications_status"),
        CheckConstraint(
            "employee_count IS NULL OR employee_count >= 1",
            name="ck_company_applications_employee_count",
        ),
    )


class ApplicationDocument(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """Metadata only. The file itself is stored outside the web root under stored_name."""

    __tablename__ = "application_documents"

    application_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    doc_type: Mapped[str] = mapped_column(String(40), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)

    application: Mapped[CompanyApplication] = relationship(back_populates="documents")

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "application_id"],
            ["company_applications.company_id", "company_applications.id"],
            name="fk_application_documents_application",
        ),
        CheckConstraint("size_bytes > 0", name="ck_application_documents_size"),
    )


class ApplicationReview(UUIDMixin, TenantMixin, db.Model):
    """Append-only history of everything that happened to an application."""

    __tablename__ = "application_reviews"

    application_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("platform_managers.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    application: Mapped[CompanyApplication] = relationship(back_populates="reviews")

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "application_id"],
            ["company_applications.company_id", "company_applications.id"],
            name="fk_application_reviews_application",
        ),
        CheckConstraint(check_in("action", ReviewAction), name="ck_application_reviews_action"),
        # A rejection reason or an information request can never be empty.
        CheckConstraint(
            "action NOT IN ('rejected', 'information_requested') "
            "OR (message IS NOT NULL AND length(btrim(message)) > 0)",
            name="ck_application_reviews_message_required",
        ),
    )


class ApplicationResponseToken(UUIDMixin, TenantMixin, db.Model):
    """Single-use, expiring (168h) response token for information requests."""

    __tablename__ = "application_response_tokens"

    application_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    issued_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("platform_managers.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    application: Mapped[CompanyApplication] = relationship(back_populates="response_tokens")

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "application_id"],
            ["company_applications.company_id", "company_applications.id"],
            name="fk_application_response_tokens_application",
            ondelete="CASCADE",
        ),
    )


class CompanyHour(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """Weekly operating hours (0=Monday..6=Sunday) evaluated in Company.timezone."""

    __tablename__ = "company_hours"

    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    open_time: Mapped[time | None] = mapped_column(Time)
    close_time: Mapped[time | None] = mapped_column(Time)

    __table_args__ = (
        UniqueConstraint("company_id", "day_of_week", name="uq_company_hours_company_day"),
        CheckConstraint("day_of_week >= 0 AND day_of_week <= 6", name="ck_company_hours_day"),
        CheckConstraint(
            "NOT is_open OR (open_time IS NOT NULL AND close_time IS NOT NULL AND close_time > open_time)",
            name="ck_company_hours_open_window",
        ),
    )


class CompanyHoliday(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """Company-specific holiday dates (evaluated in Company.timezone)."""

    __tablename__ = "company_holidays"

    holiday_date: Mapped[date] = mapped_column(Date, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)

    __table_args__ = (
        UniqueConstraint("company_id", "holiday_date", name="uq_company_holidays_company_date"),
        CheckConstraint("length(btrim(name)) > 0", name="ck_company_holidays_name_not_blank"),
    )