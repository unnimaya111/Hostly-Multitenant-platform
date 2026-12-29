"""Stage 7A recruitment models: vacancies, applications, private CV metadata, and update history."""
import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin, check_in, utcnow

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
CV_MAX_BYTES = 5 * 1024 * 1024
CV_RETENTION_DAYS = 90


class VacancyStatus(str, enum.Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    CLOSED = "closed"


class RecruitmentApplicationStatus(str, enum.Enum):
    RECEIVED = "Received"
    IN_REVIEW = "In review"
    SHORTLISTED = "Shortlisted"
    OFFER_SENT = "Offer sent"
    OFFER_ACCEPTED = "Offer accepted"
    OFFER_DECLINED = "Offer declined"
    HIRED = "Hired"
    NOT_SELECTED = "Not selected"


CLOSED_RECRUITMENT_STATUSES = (
    RecruitmentApplicationStatus.NOT_SELECTED.value,
    RecruitmentApplicationStatus.OFFER_DECLINED.value,
    RecruitmentApplicationStatus.HIRED.value,
)

ACTIVE_RECRUITMENT_STATUSES = (
    RecruitmentApplicationStatus.RECEIVED.value,
    RecruitmentApplicationStatus.IN_REVIEW.value,
    RecruitmentApplicationStatus.SHORTLISTED.value,
    RecruitmentApplicationStatus.OFFER_SENT.value,
    RecruitmentApplicationStatus.OFFER_ACCEPTED.value,
)


class RecruitmentUpdateKind(str, enum.Enum):
    SUBMITTED = "submitted"
    STATUS_CHANGED = "status_changed"
    MESSAGE = "message"


class JobVacancy(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """Published, draft, or closed vacancy owned by one company."""

    __tablename__ = "job_vacancies"

    department_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    title: Mapped[str] = mapped_column(String(140), nullable=False)
    location: Mapped[str | None] = mapped_column(String(120))
    employment_type: Mapped[str] = mapped_column(
        String(40), nullable=False, default="Full-time"
    )
    positions_needed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=VacancyStatus.DRAFT.value, index=True
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    company = relationship("Company")
    department = relationship("Department", overlaps="company")

    __table_args__ = (
        UniqueConstraint("company_id", "id", name="uq_job_vacancies_company_id_id"),
        ForeignKeyConstraint(
            ["company_id", "department_id"],
            ["departments.company_id", "departments.id"],
            name="fk_job_vacancies_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "created_by_staff_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_job_vacancies_created_by_staff",
            ondelete="RESTRICT",
        ),
        CheckConstraint(check_in("status", VacancyStatus), name="ck_job_vacancies_status"),
        CheckConstraint("length(btrim(title)) > 0", name="ck_job_vacancies_title_not_blank"),
        CheckConstraint(
            "length(btrim(employment_type)) > 0",
            name="ck_job_vacancies_employment_type_not_blank",
        ),
        CheckConstraint(
            "positions_needed >= 1 AND positions_needed <= 1000",
            name="ck_job_vacancies_positions_needed",
        ),
        CheckConstraint(
            "length(btrim(description)) > 0", name="ck_job_vacancies_description_not_blank"
        ),
    )

    @property
    def status_label(self) -> str:
        return self.status.capitalize()


class JobApplication(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """Vacancy-specific application or general-interest CV submission for an authenticated visitor."""

    __tablename__ = "job_applications"

    vacancy_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    visitor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    reference: Mapped[str] = mapped_column(String(24), nullable=False, unique=True)
    is_general_interest: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    applicant_name: Mapped[str] = mapped_column(String(120), nullable=False)
    applicant_email: Mapped[str] = mapped_column(String(254), nullable=False)
    applicant_phone: Mapped[str | None] = mapped_column(String(30))
    cover_note: Mapped[str | None] = mapped_column(Text)
    consent_acknowledged: Mapped[bool] = mapped_column(Boolean, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=RecruitmentApplicationStatus.RECEIVED.value,
        index=True,
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    offer_message: Mapped[str | None] = mapped_column(Text)
    offer_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    offer_responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hired_department_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    reviewed_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    company = relationship("Company")
    vacancy = relationship("JobVacancy", overlaps="company")
    visitor = relationship("Visitor")
    hired_department = relationship(
        "Department",
        foreign_keys=[hired_department_id],
        overlaps="company,vacancy",
    )
    hired_employee = relationship(
        "Employee",
        primaryjoin="and_(JobApplication.company_id==Employee.company_id, JobApplication.id==Employee.job_application_id)",
        foreign_keys="[Employee.job_application_id]",
        uselist=False,
        viewonly=True,
    )
    cv_file: Mapped["JobApplicationFile | None"] = relationship(
        back_populates="application", uselist=False, overlaps="company,visitor"
    )
    updates: Mapped[list["JobApplicationUpdate"]] = relationship(
        back_populates="application",
        order_by="JobApplicationUpdate.created_at.asc()",
        overlaps="company,visitor",
    )

    __table_args__ = (
        UniqueConstraint("company_id", "id", name="uq_job_applications_company_id_id"),
        ForeignKeyConstraint(
            ["company_id", "hired_department_id"],
            ["departments.company_id", "departments.id"],
            name="fk_job_applications_hired_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "vacancy_id"],
            ["job_vacancies.company_id", "job_vacancies.id"],
            name="fk_job_applications_vacancy",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "reviewed_by_staff_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_job_applications_reviewed_by_staff",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            check_in("status", RecruitmentApplicationStatus),
            name="ck_job_applications_status",
        ),
        CheckConstraint(
            "is_general_interest = (vacancy_id IS NULL)",
            name="ck_job_applications_kind_pair",
        ),
        CheckConstraint(
            "(status IN ('Not selected', 'Offer declined', 'Hired')) = (closed_at IS NOT NULL)",
            name="ck_job_applications_closed_pair",
        ),
        CheckConstraint("consent_acknowledged IS TRUE", name="ck_job_applications_consent"),
        CheckConstraint(
            "length(btrim(applicant_name)) > 0",
            name="ck_job_applications_name_not_blank",
        ),
        CheckConstraint(
            "length(btrim(applicant_email)) > 0",
            name="ck_job_applications_email_not_blank",
        ),
        Index(
            "uq_job_applications_vacancy_once",
            "company_id",
            "vacancy_id",
            "visitor_id",
            unique=True,
            postgresql_where=text("vacancy_id IS NOT NULL"),
        ),
        Index(
            "uq_job_applications_active_general",
            "company_id",
            "visitor_id",
            unique=True,
            postgresql_where=text(
                "is_general_interest IS TRUE AND status NOT IN ('Not selected', 'Offer declined', 'Hired')"
            ),
        ),
    )

    @property
    def target_title(self) -> str:
        if self.is_general_interest or self.vacancy is None:
            return "General interest"
        return self.vacancy.title


class JobApplicationFile(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """Metadata and 90-day post-closure purge record for a privately stored CV (cvs/)."""

    __tablename__ = "job_application_files"

    application_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    visitor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    is_purged: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    purge_reason: Mapped[str | None] = mapped_column(String(120))

    application: Mapped[JobApplication] = relationship(
        back_populates="cv_file", overlaps="company,visitor"
    )

    __table_args__ = (
        UniqueConstraint(
            "company_id", "application_id", name="uq_job_application_files_application"
        ),
        ForeignKeyConstraint(
            ["company_id", "application_id"],
            ["job_applications.company_id", "job_applications.id"],
            name="fk_job_application_files_application",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            f"content_type IN ('application/pdf', '{DOCX_MIME}')",
            name="ck_job_application_files_content_type",
        ),
        CheckConstraint(
            f"size_bytes > 0 AND size_bytes <= {CV_MAX_BYTES}",
            name="ck_job_application_files_size",
        ),
        CheckConstraint("length(sha256) = 64", name="ck_job_application_files_sha256_len"),
        CheckConstraint(
            "is_purged = (purged_at IS NOT NULL)",
            name="ck_job_application_files_purged_pair",
        ),
    )


class JobApplicationUpdate(UUIDMixin, TenantMixin, db.Model):
    """Append-only status transitions and staff-to-applicant messages."""

    __tablename__ = "job_application_updates"

    application_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    visitor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    message: Mapped[str | None] = mapped_column(Text)
    actor_audience: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    application: Mapped[JobApplication] = relationship(
        back_populates="updates", overlaps="company,visitor"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "application_id"],
            ["job_applications.company_id", "job_applications.id"],
            name="fk_job_application_updates_application",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            check_in("kind", RecruitmentUpdateKind), name="ck_job_application_updates_kind"
        ),
        CheckConstraint(
            "actor_audience IN ('visitor', 'staff')",
            name="ck_job_application_updates_actor_audience",
        ),
        CheckConstraint(
            "to_status IS NULL OR "
            + check_in("to_status", RecruitmentApplicationStatus),
            name="ck_job_application_updates_to_status",
        ),
        CheckConstraint(
            "kind <> 'message' OR (message IS NOT NULL AND length(btrim(message)) > 0)",
            name="ck_job_application_updates_message_required",
        ),
    )
