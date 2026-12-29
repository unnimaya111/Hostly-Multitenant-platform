"""Department-based appointments, immutable history, and visitor in-app notifications (Stage 5)."""
import enum
import uuid
from datetime import date, datetime, time

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    Text,
    Time,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.orm.exc import DetachedInstanceError

from app.extensions import db
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin, check_in, utcnow


class AppointmentStatus(str, enum.Enum):
    PENDING = "Pending"
    APPROVED = "Approved"
    REJECTED = "Rejected"
    RESCHEDULE_REQUESTED = "Reschedule Requested"
    CANCELLED = "Cancelled"
    NOT_ATTENDED = "Not Attended"
    COMPLETED = "Completed"


class Appointment(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """A visitor appointment request or confirmed visit for a company department."""

    __tablename__ = "appointments"

    visitor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="RESTRICT"), index=True
    )
    department_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    reference: Mapped[str] = mapped_column(String(24), nullable=False, unique=True)
    purpose: Mapped[str] = mapped_column(String(300), nullable=False)
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time] = mapped_column(Time, nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default=AppointmentStatus.PENDING.value, index=True
    )
    decision_reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    company = relationship("Company")
    department = relationship("Department", overlaps="company")
    visitor = relationship("Visitor")
    history: Mapped[list["AppointmentHistory"]] = relationship(
        back_populates="appointment", order_by="AppointmentHistory.created_at.asc()"
    )

    __table_args__ = (
        UniqueConstraint("company_id", "id", name="uq_appointments_company_id_id"),
        ForeignKeyConstraint(
            ["company_id", "department_id"],
            ["departments.company_id", "departments.id"],
            name="fk_appointments_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "decided_by_staff_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_appointments_decided_by_staff",
            ondelete="RESTRICT",
        ),
        CheckConstraint(check_in("status", AppointmentStatus), name="ck_appointments_status"),
        CheckConstraint("length(btrim(purpose)) > 0", name="ck_appointments_purpose_not_blank"),
        CheckConstraint(
            "end_time > start_time AND ends_at > starts_at",
            name="ck_appointments_time_window",
        ),
    )

    @property
    def display_status(self) -> str:
        if (
            self.status == AppointmentStatus.CANCELLED.value
            and self.decision_reason == "Cancelled (expired)"
        ):
            return "Cancelled (expired)"
        return self.status

    @property
    def progress_status(self) -> str:
        live = getattr(self, "_live_visit_status", None)
        if self.status == AppointmentStatus.APPROVED.value:
            if live == "checked_in":
                return "Checked in"
            if live == "meeting_started":
                return "Meeting started"
        return self.display_status

    @property
    def department_name(self) -> str:
        cached = getattr(self, "_department_name", None)
        if cached:
            return str(cached)
        try:
            dept = self.department
        except (DetachedInstanceError, AttributeError):
            dept = None
        if dept is not None and getattr(dept, "name", None):
            return str(dept.name)
        return "—"


class AppointmentHistory(UUIDMixin, TenantMixin, db.Model):
    """Append-only transition log for every appointment state change."""

    __tablename__ = "appointment_history"

    appointment_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    visitor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    from_status: Mapped[str | None] = mapped_column(String(30))
    to_status: Mapped[str] = mapped_column(String(30), nullable=False)
    actor_audience: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    note: Mapped[str | None] = mapped_column(Text)
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    appointment: Mapped[Appointment] = relationship(back_populates="history")

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "appointment_id"],
            ["appointments.company_id", "appointments.id"],
            name="fk_appointment_history_appointment",
            ondelete="CASCADE",
        ),
        CheckConstraint(check_in("to_status", AppointmentStatus), name="ck_appointment_history_to_status"),
        CheckConstraint(
            "actor_audience IN ('visitor', 'staff', 'system')",
            name="ck_appointment_history_actor_audience",
        ),
    )


class VisitorNotification(UUIDMixin, db.Model):
    """In-app notification inbox for a registered visitor (no external email delivery)."""

    __tablename__ = "visitor_notifications"

    visitor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="CASCADE"), nullable=False, index=True
    )
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    appointment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True)
    category: Mapped[str] = mapped_column(String(40), nullable=False, default="appointment")
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    __table_args__ = (
        CheckConstraint("length(btrim(title)) > 0", name="ck_visitor_notifications_title_not_blank"),
        CheckConstraint(
            "length(btrim(message)) > 0", name="ck_visitor_notifications_message_not_blank"
        ),
    )
