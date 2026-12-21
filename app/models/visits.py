"""Physical reception visits (Stage 6)."""
import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin, check_in, utcnow


class VisitType(str, enum.Enum):
    APPOINTMENT = "appointment"
    WALK_IN = "walk_in"


class VisitStatus(str, enum.Enum):
    CHECKED_IN = "checked_in"
    MEETING_STARTED = "meeting_started"
    CHECKED_OUT = "checked_out"


VISIT_STATUS_LABELS = {
    VisitStatus.CHECKED_IN.value: "Checked in",
    VisitStatus.MEETING_STARTED.value: "Meeting started",
    VisitStatus.CHECKED_OUT.value: "Checked out",
}


class Visit(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """A physical reception check-in, either from an approved appointment or an independent walk-in."""

    __tablename__ = "visits"

    appointment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    # CRITICAL D1 RULE: walk-ins NEVER set visitor_id or auto-link to global visitor accounts.
    visitor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="RESTRICT"), index=True
    )
    department_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    visit_type: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=VisitStatus.CHECKED_IN.value, index=True
    )
    visitor_name: Mapped[str] = mapped_column(String(120), nullable=False)
    visitor_email: Mapped[str | None] = mapped_column(String(254))
    visitor_phone: Mapped[str | None] = mapped_column(String(30))
    purpose: Mapped[str] = mapped_column(String(300), nullable=False)
    checked_in_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    checked_in_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    meeting_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    meeting_started_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    checked_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    checked_out_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    company = relationship("Company")
    department = relationship("Department", overlaps="company")
    appointment = relationship("Appointment", overlaps="company,department")
    visitor = relationship("Visitor")
    checked_in_by = relationship(
        "StaffUser", foreign_keys=[checked_in_by_staff_id], overlaps="company,department,appointment"
    )
    meeting_started_by = relationship(
        "StaffUser",
        foreign_keys=[meeting_started_by_staff_id],
        overlaps="company,department,appointment,checked_in_by",
    )
    checked_out_by = relationship(
        "StaffUser",
        foreign_keys=[checked_out_by_staff_id],
        overlaps="company,department,appointment,checked_in_by,meeting_started_by",
    )

    __table_args__ = (
        UniqueConstraint("company_id", "id", name="uq_visits_company_id_id"),
        Index(
            "uq_visits_open_visitor_company",
            "company_id",
            "visitor_id",
            unique=True,
            postgresql_where=text("visitor_id IS NOT NULL AND checked_out_at IS NULL"),
        ),
        Index(
            "uq_visits_open_appointment",
            "company_id",
            "appointment_id",
            unique=True,
            postgresql_where=text("appointment_id IS NOT NULL AND checked_out_at IS NULL"),
        ),
        ForeignKeyConstraint(
            ["company_id", "appointment_id"],
            ["appointments.company_id", "appointments.id"],
            name="fk_visits_appointment",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "department_id"],
            ["departments.company_id", "departments.id"],
            name="fk_visits_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "checked_in_by_staff_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_visits_checked_in_by",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "meeting_started_by_staff_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_visits_meeting_started_by",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "checked_out_by_staff_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_visits_checked_out_by",
            ondelete="RESTRICT",
        ),
        CheckConstraint(check_in("visit_type", VisitType), name="ck_visits_visit_type"),
        CheckConstraint(check_in("status", VisitStatus), name="ck_visits_status"),
        CheckConstraint(
            "visit_type <> 'walk_in' OR (appointment_id IS NULL AND visitor_id IS NULL)",
            name="ck_visits_walk_in_unlinked",
        ),
        CheckConstraint(
            "visit_type <> 'appointment' OR appointment_id IS NOT NULL",
            name="ck_visits_appointment_required",
        ),
        CheckConstraint("length(btrim(visitor_name)) > 0", name="ck_visits_visitor_name_not_blank"),
        CheckConstraint("length(btrim(purpose)) > 0", name="ck_visits_purpose_not_blank"),
        CheckConstraint(
            "(status = 'checked_out') = (checked_out_at IS NOT NULL)",
            name="ck_visits_checked_out_pair",
        ),
        CheckConstraint(
            "meeting_started_at IS NULL OR meeting_started_at >= checked_in_at",
            name="ck_visits_meeting_after_checkin",
        ),
        CheckConstraint(
            "checked_out_at IS NULL OR checked_out_at >= checked_in_at",
            name="ck_visits_checkout_after_checkin",
        ),
    )

    @property
    def status_label(self) -> str:
        return VISIT_STATUS_LABELS.get(self.status, self.status)
