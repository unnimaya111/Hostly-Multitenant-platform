"""Stage 8 multi-role human communication threads & messages with strict participant isolation."""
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
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin, check_in, utcnow


class CommunicationChannel(str, enum.Enum):
    VISITOR_RECEPTION = "visitor_reception"
    RECEPTION_ADMIN = "reception_admin"
    COMPANY_PLATFORM = "company_platform"


class CommunicationThreadStatus(str, enum.Enum):
    WAITING = "waiting"
    OPEN = "open"
    CLOSED = "closed"


class CommunicationThread(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """Persistent human communication thread scoped strictly by company and authorized channel."""

    __tablename__ = "communication_threads"

    channel_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    visitor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="CASCADE"), nullable=True, index=True
    )
    created_by_role: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=CommunicationThreadStatus.WAITING.value, index=True
    )
    subject: Mapped[str] = mapped_column(String(160), nullable=False)
    assistant_conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("assistant_conversations.id", ondelete="SET NULL"), nullable=True
    )
    last_message_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    company = relationship("Company")
    visitor = relationship("Visitor")
    messages: Mapped[list["CommunicationMessage"]] = relationship(
        back_populates="thread",
        order_by="CommunicationMessage.created_at.asc()",
        cascade="all, delete-orphan",
        overlaps="company",
    )

    __table_args__ = (
        UniqueConstraint("company_id", "id", name="uq_communication_threads_company_id_id"),
        CheckConstraint(
            check_in("channel_type", CommunicationChannel),
            name="ck_communication_threads_channel",
        ),
        CheckConstraint(
            "created_by_role IN ('visitor', 'receptionist', 'company_admin', 'platform_manager')",
            name="ck_communication_threads_creator_role",
        ),
        CheckConstraint(
            check_in("status", CommunicationThreadStatus),
            name="ck_communication_threads_status",
        ),
        CheckConstraint(
            "length(btrim(subject)) > 0",
            name="ck_communication_threads_subject_not_blank",
        ),
        CheckConstraint(
            "(channel_type = 'visitor_reception') = (visitor_id IS NOT NULL)",
            name="ck_communication_threads_visitor_channel_pair",
        ),
        Index(
            "ix_communication_threads_company_channel_last",
            "company_id",
            "channel_type",
            "last_message_at",
        ),
    )


class CommunicationMessage(UUIDMixin, TenantMixin, db.Model):
    """Individual message in a human communication thread with explicit sender attribution."""

    __tablename__ = "communication_messages"

    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    sender_role: Mapped[str] = mapped_column(String(24), nullable=False)
    sender_visitor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="CASCADE"), nullable=True
    )
    sender_staff_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    sender_platform_manager_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("platform_managers.id", ondelete="CASCADE"), nullable=True
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    thread: Mapped[CommunicationThread] = relationship(
        back_populates="messages",
        overlaps="company",
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "thread_id"],
            ["communication_threads.company_id", "communication_threads.id"],
            name="fk_communication_messages_thread",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["company_id", "sender_staff_user_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_communication_messages_staff",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "sender_role IN ('visitor', 'receptionist', 'company_admin', 'platform_manager')",
            name="ck_communication_messages_sender_role",
        ),
        CheckConstraint(
            "length(btrim(body)) > 0",
            name="ck_communication_messages_body_not_blank",
        ),
        CheckConstraint(
            "(sender_role = 'visitor' AND sender_visitor_id IS NOT NULL "
            "AND sender_staff_user_id IS NULL AND sender_platform_manager_id IS NULL) OR "
            "(sender_role IN ('receptionist', 'company_admin') AND sender_staff_user_id IS NOT NULL "
            "AND sender_visitor_id IS NULL AND sender_platform_manager_id IS NULL) OR "
            "(sender_role = 'platform_manager' AND sender_platform_manager_id IS NOT NULL "
            "AND sender_visitor_id IS NULL AND sender_staff_user_id IS NULL)",
            name="ck_communication_messages_sender_owner",
        ),
    )
