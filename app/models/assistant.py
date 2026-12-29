"""Stage 8.1 unified AI assistant models: company knowledge, conversations, messages, and usage limits."""
import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin, check_in, utcnow


class KnowledgeVisibility(str, enum.Enum):
    PUBLIC = "public"
    VISITOR = "visitor"
    STAFF_ONLY = "staff_only"


class AssistantScope(str, enum.Enum):
    PUBLIC_SITE = "public_site"
    PUBLIC_COMPANY = "public_company"
    VISITOR = "visitor"
    STAFF = "staff"
    PLATFORM = "platform"


PERSISTED_SCOPES = (
    AssistantScope.VISITOR.value,
    AssistantScope.STAFF.value,
    AssistantScope.PLATFORM.value,
)


class AssistantMessageRole(str, enum.Enum):
    USER = "user"
    ASSISTANT = "assistant"
    REFUSAL = "refusal"


class CompanyKnowledgeItem(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    """Approved company FAQ/knowledge entry filtered strictly by visibility and full-text search."""

    __tablename__ = "company_knowledge_items"

    title: Mapped[str] = mapped_column(String(160), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    visibility: Mapped[str] = mapped_column(
        String(20), nullable=False, default=KnowledgeVisibility.PUBLIC.value, index=True
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    search_vector = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(content, ''))",
            persisted=True,
        ),
        nullable=True,
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "created_by_staff_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_company_knowledge_created_by_staff",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            check_in("visibility", KnowledgeVisibility),
            name="ck_company_knowledge_visibility",
        ),
        CheckConstraint(
            "length(btrim(title)) > 0", name="ck_company_knowledge_title_not_blank"
        ),
        CheckConstraint(
            "length(btrim(content)) > 0", name="ck_company_knowledge_content_not_blank"
        ),
        Index("ix_company_knowledge_search", "search_vector", postgresql_using="gin"),
    )

    @property
    def visibility_label(self) -> str:
        return {
            KnowledgeVisibility.PUBLIC.value: "Public",
            KnowledgeVisibility.VISITOR.value: "Visitor",
            KnowledgeVisibility.STAFF_ONLY.value: "Staff only",
        }[self.visibility]


class AssistantConversation(UUIDMixin, TimestampMixin, db.Model):
    """Persisted assistant conversation for authenticated visitor (30d), staff (90d), or platform (90d)."""

    __tablename__ = "assistant_conversations"

    scope: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("companies.id", ondelete="CASCADE"), nullable=True, index=True
    )
    visitor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="CASCADE"), nullable=True, index=True
    )
    staff_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    platform_manager_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("platform_managers.id", ondelete="CASCADE"), nullable=True, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )

    messages: Mapped[list["AssistantMessage"]] = relationship(
        back_populates="conversation",
        order_by="AssistantMessage.created_at.asc()",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "staff_user_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_assistant_conversations_staff",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "scope IN ('visitor', 'staff', 'platform')",
            name="ck_assistant_conversations_scope",
        ),
        CheckConstraint(
            "(scope = 'platform' AND company_id IS NULL) OR "
            "(scope = 'staff' AND company_id IS NOT NULL) OR "
            "(scope = 'visitor')",
            name="ck_assistant_conversations_company_scope",
        ),
        CheckConstraint(
            "(scope = 'visitor' AND visitor_id IS NOT NULL AND staff_user_id IS NULL AND platform_manager_id IS NULL) OR "
            "(scope = 'staff' AND staff_user_id IS NOT NULL AND visitor_id IS NULL AND platform_manager_id IS NULL) OR "
            "(scope = 'platform' AND platform_manager_id IS NOT NULL AND visitor_id IS NULL AND staff_user_id IS NULL)",
            name="ck_assistant_conversations_owner",
        ),
    )


class AssistantMessage(UUIDMixin, db.Model):
    """Single message turn inside an authenticated assistant conversation."""

    __tablename__ = "assistant_messages"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("assistant_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    scope: Mapped[str] = mapped_column(String(20), nullable=False)
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("companies.id", ondelete="CASCADE"), nullable=True, index=True
    )
    visitor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="CASCADE"), nullable=True, index=True
    )
    staff_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    platform_manager_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("platform_managers.id", ondelete="CASCADE"), nullable=True, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    sources_json: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    conversation: Mapped[AssistantConversation] = relationship(back_populates="messages")

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "staff_user_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_assistant_messages_staff",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "scope IN ('visitor', 'staff', 'platform')",
            name="ck_assistant_messages_scope",
        ),
        CheckConstraint(
            "(scope = 'platform' AND company_id IS NULL) OR "
            "(scope = 'staff' AND company_id IS NOT NULL) OR "
            "(scope = 'visitor')",
            name="ck_assistant_messages_company_scope",
        ),
        CheckConstraint(
            "(scope = 'visitor' AND visitor_id IS NOT NULL AND staff_user_id IS NULL AND platform_manager_id IS NULL) OR "
            "(scope = 'staff' AND staff_user_id IS NOT NULL AND visitor_id IS NULL AND platform_manager_id IS NULL) OR "
            "(scope = 'platform' AND platform_manager_id IS NOT NULL AND visitor_id IS NULL AND staff_user_id IS NULL)",
            name="ck_assistant_messages_owner",
        ),
        CheckConstraint(
            check_in("role", AssistantMessageRole),
            name="ck_assistant_messages_role",
        ),
        CheckConstraint(
            "length(btrim(content)) > 0",
            name="ck_assistant_messages_content_not_blank",
        ),
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0",
            name="ck_assistant_messages_tokens_non_neg",
        ),
    )


class AssistantUsage(UUIDMixin, TimestampMixin, db.Model):
    """Atomic PostgreSQL usage & spending counters (cross-worker user/hour, user/day, company/day, monthly INR)."""

    __tablename__ = "assistant_usage"

    bucket_type: Mapped[str] = mapped_column(String(24), nullable=False)
    bucket_key: Mapped[str] = mapped_column(String(100), nullable=False)
    period_key: Mapped[str] = mapped_column(String(20), nullable=False)
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("companies.id", ondelete="CASCADE"), nullable=True, index=True
    )
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_inr: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False, default=Decimal("0.0000"), server_default=text("0.0000")
    )

    __table_args__ = (
        UniqueConstraint(
            "bucket_type", "bucket_key", "period_key", name="uq_assistant_usage_bucket"
        ),
        CheckConstraint(
            "bucket_type IN ('user_hour', 'user_day', 'company_day', 'platform_month')",
            name="ck_assistant_usage_bucket_type",
        ),
        CheckConstraint(
            "message_count >= 0 AND input_tokens >= 0 AND output_tokens >= 0 AND cost_inr >= 0",
            name="ck_assistant_usage_non_neg",
        ),
    )


class ActionConfirmationStatus(str, enum.Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class AssistantActionConfirmation(UUIDMixin, TimestampMixin, db.Model):
    """Persistent single-use confirmation token for visitor AI assistant mutating actions."""

    __tablename__ = "assistant_action_confirmations"

    scope: Mapped[str] = mapped_column(String(20), nullable=False, default=AssistantScope.VISITOR.value)
    visitor_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("visitors.id", ondelete="CASCADE"), nullable=False, index=True
    )
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("assistant_conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    appointment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    result_appointment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("appointments.id", ondelete="SET NULL"), nullable=True, index=True
    )
    action_name: Mapped[str] = mapped_column(String(64), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    target_state_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    summary_title: Mapped[str] = mapped_column(String(160), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ActionConfirmationStatus.PENDING.value, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "appointment_id"],
            ["appointments.company_id", "appointments.id"],
            name="fk_action_conf_appointment",
            ondelete="CASCADE",
        ),
        CheckConstraint("scope = 'visitor'", name="ck_action_conf_scope"),
        CheckConstraint(
            "action_name IN ('request_appointment', 'reschedule_appointment', 'cancel_appointment')",
            name="ck_action_conf_action_name",
        ),
        CheckConstraint(
            check_in("status", ActionConfirmationStatus),
            name="ck_action_conf_status",
        ),
        CheckConstraint(
            "(status = 'pending' AND resolved_at IS NULL) OR "
            "(status != 'pending' AND resolved_at IS NOT NULL)",
            name="ck_action_conf_resolved_pair",
        ),
        CheckConstraint(
            "(action_name = 'request_appointment' AND appointment_id IS NULL) OR "
            "(action_name IN ('reschedule_appointment', 'cancel_appointment') AND appointment_id IS NOT NULL)",
            name="ck_action_conf_target_appt",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_action_conf_expiry_after_create",
        ),
    )
