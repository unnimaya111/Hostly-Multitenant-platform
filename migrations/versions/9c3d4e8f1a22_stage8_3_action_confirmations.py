"""stage8_3_action_confirmations

Revision ID: 9c3d4e8f1a22
Revises: 65a91b7e6ea6
Create Date: 2026-12-22 01:20:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "9c3d4e8f1a22"
down_revision = "65a91b7e6ea6"
branch_labels = None
depends_on = None

VISITOR_ACTION_OWNER_MATCH = (
    "scope = 'visitor' AND visitor_id = NULLIF(current_setting('app.visitor_id', true), '')::uuid"
)


def upgrade():
    op.create_table(
        "assistant_action_confirmations",
        sa.Column("scope", sa.String(length=20), nullable=False),
        sa.Column("visitor_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("appointment_id", sa.Uuid(), nullable=True),
        sa.Column("result_appointment_id", sa.Uuid(), nullable=True),
        sa.Column("action_name", sa.String(length=64), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("target_state_hash", sa.String(length=128), nullable=False),
        sa.Column("summary_title", sa.String(length=160), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("scope = 'visitor'", name="ck_action_conf_scope"),
        sa.CheckConstraint(
            "action_name IN ('request_appointment', 'reschedule_appointment', 'cancel_appointment')",
            name="ck_action_conf_action_name",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'cancelled', 'expired')",
            name="ck_action_conf_status",
        ),
        sa.CheckConstraint(
            "(status = 'pending' AND resolved_at IS NULL) OR "
            "(status != 'pending' AND resolved_at IS NOT NULL)",
            name="ck_action_conf_resolved_pair",
        ),
        sa.CheckConstraint(
            "(action_name = 'request_appointment' AND appointment_id IS NULL) OR "
            "(action_name IN ('reschedule_appointment', 'cancel_appointment') AND appointment_id IS NOT NULL)",
            name="ck_action_conf_target_appt",
        ),
        sa.CheckConstraint("expires_at > created_at", name="ck_action_conf_expiry_after_create"),
        sa.ForeignKeyConstraint(
            ["company_id", "appointment_id"],
            ["appointments.company_id", "appointments.id"],
            name="fk_action_conf_appointment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["conversation_id"], ["assistant_conversations.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["result_appointment_id"], ["appointments.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["visitor_id"], ["visitors.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    with op.batch_alter_table("assistant_action_confirmations", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_assistant_action_confirmations_appointment_id"),
            ["appointment_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_assistant_action_confirmations_company_id"),
            ["company_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_assistant_action_confirmations_conversation_id"),
            ["conversation_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_assistant_action_confirmations_expires_at"),
            ["expires_at"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_assistant_action_confirmations_result_appointment_id"),
            ["result_appointment_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_assistant_action_confirmations_status"),
            ["status"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_assistant_action_confirmations_visitor_id"),
            ["visitor_id"],
            unique=False,
        )

    op.execute("ALTER TABLE assistant_action_confirmations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE assistant_action_confirmations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY assistant_action_confirmations_owner_isolation "
        "ON assistant_action_confirmations "
        f"USING ({VISITOR_ACTION_OWNER_MATCH}) WITH CHECK ({VISITOR_ACTION_OWNER_MATCH})"
    )


def downgrade():
    op.execute(
        "DROP POLICY IF EXISTS assistant_action_confirmations_owner_isolation "
        "ON assistant_action_confirmations"
    )
    with op.batch_alter_table("assistant_action_confirmations", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_assistant_action_confirmations_visitor_id"))
        batch_op.drop_index(batch_op.f("ix_assistant_action_confirmations_status"))
        batch_op.drop_index(batch_op.f("ix_assistant_action_confirmations_result_appointment_id"))
        batch_op.drop_index(batch_op.f("ix_assistant_action_confirmations_expires_at"))
        batch_op.drop_index(batch_op.f("ix_assistant_action_confirmations_conversation_id"))
        batch_op.drop_index(batch_op.f("ix_assistant_action_confirmations_company_id"))
        batch_op.drop_index(batch_op.f("ix_assistant_action_confirmations_appointment_id"))
    op.drop_table("assistant_action_confirmations")
