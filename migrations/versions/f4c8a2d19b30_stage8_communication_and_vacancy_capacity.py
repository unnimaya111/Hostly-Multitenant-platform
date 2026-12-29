"""stage8 communication threads/messages, vacancy positions_needed, and permanent duplicate application prevention

Revision ID: f4c8a2d19b30
Revises: e9f2a4b6c810
Create Date: 2026-12-27 14:00:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "f4c8a2d19b30"
down_revision = "e9f2a4b6c810"
branch_labels = None
depends_on = None

COMPANY_MATCH = "company_id = NULLIF(current_setting('app.company_id', true), '')::uuid"
VISITOR_MATCH = "NULLIF(current_setting('app.visitor_id', true), '')::uuid"
PLATFORM_MATCH = (
    "current_setting('app.is_platform', true) = 'on' "
    "AND NULLIF(current_setting('app.platform_manager_id', true), '')::uuid IS NOT NULL"
)
PLATFORM_MANAGER_UUID = "NULLIF(current_setting('app.platform_manager_id', true), '')::uuid"
CLOSED_STATUSES = "'Not selected', 'Offer declined', 'Hired'"


def upgrade():
    # 1. Per-vacancy required openings + permanent one-application-per-visitor-per-vacancy uniqueness
    with op.batch_alter_table("job_vacancies", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "positions_needed",
                sa.Integer(),
                server_default=sa.text("1"),
                nullable=False,
            )
        )
        batch_op.create_check_constraint(
            "ck_job_vacancies_positions_needed",
            "positions_needed >= 1 AND positions_needed <= 1000",
        )

    with op.batch_alter_table("job_applications", schema=None) as batch_op:
        batch_op.drop_index("uq_job_applications_active_vacancy")
        batch_op.create_index(
            "uq_job_applications_vacancy_once",
            ["company_id", "vacancy_id", "visitor_id"],
            unique=True,
            postgresql_where=sa.text("vacancy_id IS NOT NULL"),
        )

    # 2. Persistent multi-role human communication tables with forced PostgreSQL RLS
    op.create_table(
        "communication_threads",
        sa.Column("channel_type", sa.String(length=24), nullable=False),
        sa.Column("visitor_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_role", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("subject", sa.String(length=160), nullable=False),
        sa.Column("assistant_conversation_id", sa.Uuid(), nullable=True),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["visitor_id"], ["visitors.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["assistant_conversation_id"],
            ["assistant_conversations.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "id", name="uq_communication_threads_company_id_id"),
        sa.CheckConstraint(
            "channel_type IN ('visitor_reception', 'reception_admin', 'company_platform')",
            name="ck_communication_threads_channel",
        ),
        sa.CheckConstraint(
            "created_by_role IN ('visitor', 'receptionist', 'company_admin', 'platform_manager')",
            name="ck_communication_threads_creator_role",
        ),
        sa.CheckConstraint(
            "status IN ('waiting', 'open', 'closed')",
            name="ck_communication_threads_status",
        ),
        sa.CheckConstraint(
            "length(btrim(subject)) > 0",
            name="ck_communication_threads_subject_not_blank",
        ),
        sa.CheckConstraint(
            "(channel_type = 'visitor_reception') = (visitor_id IS NOT NULL)",
            name="ck_communication_threads_visitor_channel_pair",
        ),
    )
    op.create_index(
        "ix_communication_threads_channel_type",
        "communication_threads",
        ["channel_type"],
        unique=False,
    )
    op.create_index(
        "ix_communication_threads_visitor_id",
        "communication_threads",
        ["visitor_id"],
        unique=False,
    )
    op.create_index(
        "ix_communication_threads_status",
        "communication_threads",
        ["status"],
        unique=False,
    )
    op.create_index(
        "ix_communication_threads_last_message_at",
        "communication_threads",
        ["last_message_at"],
        unique=False,
    )
    op.create_index(
        "ix_communication_threads_company_id",
        "communication_threads",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        "ix_communication_threads_company_channel_last",
        "communication_threads",
        ["company_id", "channel_type", "last_message_at"],
        unique=False,
    )

    op.create_table(
        "communication_messages",
        sa.Column("thread_id", sa.Uuid(), nullable=False),
        sa.Column("sender_role", sa.String(length=24), nullable=False),
        sa.Column("sender_visitor_id", sa.Uuid(), nullable=True),
        sa.Column("sender_staff_user_id", sa.Uuid(), nullable=True),
        sa.Column("sender_platform_manager_id", sa.Uuid(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["company_id", "thread_id"],
            ["communication_threads.company_id", "communication_threads.id"],
            name="fk_communication_messages_thread",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["sender_visitor_id"],
            ["visitors.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "sender_staff_user_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_communication_messages_staff",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["sender_platform_manager_id"],
            ["platform_managers.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "sender_role IN ('visitor', 'receptionist', 'company_admin', 'platform_manager')",
            name="ck_communication_messages_sender_role",
        ),
        sa.CheckConstraint(
            "length(btrim(body)) > 0",
            name="ck_communication_messages_body_not_blank",
        ),
        sa.CheckConstraint(
            "(sender_role = 'visitor' AND sender_visitor_id IS NOT NULL "
            "AND sender_staff_user_id IS NULL AND sender_platform_manager_id IS NULL) OR "
            "(sender_role IN ('receptionist', 'company_admin') AND sender_staff_user_id IS NOT NULL "
            "AND sender_visitor_id IS NULL AND sender_platform_manager_id IS NULL) OR "
            "(sender_role = 'platform_manager' AND sender_platform_manager_id IS NOT NULL "
            "AND sender_visitor_id IS NULL AND sender_staff_user_id IS NULL)",
            name="ck_communication_messages_sender_owner",
        ),
    )
    op.create_index(
        "ix_communication_messages_company_id",
        "communication_messages",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        "ix_communication_messages_thread_id",
        "communication_messages",
        ["thread_id"],
        unique=False,
    )
    op.create_index(
        "ix_communication_messages_created_at",
        "communication_messages",
        ["created_at"],
        unique=False,
    )

    op.execute("ALTER TABLE communication_threads ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE communication_threads FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY communication_threads_select ON communication_threads FOR SELECT "
        f"USING (({COMPANY_MATCH}) "
        f"OR (channel_type = 'visitor_reception' AND visitor_id = {VISITOR_MATCH}) "
        f"OR (channel_type = 'company_platform' AND {PLATFORM_MATCH}))"
    )
    op.execute(
        "CREATE POLICY communication_threads_insert ON communication_threads FOR INSERT "
        f"WITH CHECK ((({COMPANY_MATCH}) AND channel_type IN ('visitor_reception', 'reception_admin', 'company_platform')) "
        f"OR (channel_type = 'visitor_reception' AND visitor_id = {VISITOR_MATCH}) "
        f"OR (channel_type = 'company_platform' AND {PLATFORM_MATCH}))"
    )
    op.execute(
        "CREATE POLICY communication_threads_update ON communication_threads FOR UPDATE "
        f"USING (({COMPANY_MATCH}) "
        f"OR (channel_type = 'visitor_reception' AND visitor_id = {VISITOR_MATCH}) "
        f"OR (channel_type = 'company_platform' AND {PLATFORM_MATCH})) "
        f"WITH CHECK (({COMPANY_MATCH}) "
        f"OR (channel_type = 'visitor_reception' AND visitor_id = {VISITOR_MATCH}) "
        f"OR (channel_type = 'company_platform' AND {PLATFORM_MATCH}))"
    )

    op.execute("ALTER TABLE communication_messages ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE communication_messages FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY communication_messages_select ON communication_messages FOR SELECT "
        f"USING (({COMPANY_MATCH}) "
        "OR EXISTS (SELECT 1 FROM communication_threads t "
        "WHERE t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        "AND ((t.channel_type = 'visitor_reception' "
        f"AND t.visitor_id = {VISITOR_MATCH}) "
        f"OR (t.channel_type = 'company_platform' AND {PLATFORM_MATCH}))))"
    )
    op.execute(
        "CREATE POLICY communication_messages_insert ON communication_messages FOR INSERT "
        f"WITH CHECK ((({COMPANY_MATCH}) AND sender_role IN ('receptionist', 'company_admin')) "
        "OR (sender_role = 'visitor' "
        f"AND sender_visitor_id = {VISITOR_MATCH} "
        "AND EXISTS (SELECT 1 FROM communication_threads t "
        "WHERE t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        "AND t.channel_type = 'visitor_reception' "
        f"AND t.visitor_id = {VISITOR_MATCH})) "
        "OR (sender_role = 'platform_manager' "
        f"AND {PLATFORM_MATCH} "
        f"AND sender_platform_manager_id = {PLATFORM_MANAGER_UUID} "
        "AND EXISTS (SELECT 1 FROM communication_threads t "
        "WHERE t.company_id = communication_messages.company_id "
        "AND t.id = communication_messages.thread_id "
        "AND t.channel_type = 'company_platform')))"
    )


def downgrade():
    op.execute("DROP POLICY IF EXISTS communication_messages_insert ON communication_messages")
    op.execute("DROP POLICY IF EXISTS communication_messages_select ON communication_messages")
    op.execute("DROP POLICY IF EXISTS communication_threads_update ON communication_threads")
    op.execute("DROP POLICY IF EXISTS communication_threads_insert ON communication_threads")
    op.execute("DROP POLICY IF EXISTS communication_threads_select ON communication_threads")
    op.drop_index("ix_communication_messages_created_at", table_name="communication_messages")
    op.drop_index("ix_communication_messages_thread_id", table_name="communication_messages")
    op.drop_index("ix_communication_messages_company_id", table_name="communication_messages")
    op.drop_table("communication_messages")
    op.drop_index("ix_communication_threads_company_channel_last", table_name="communication_threads")
    op.drop_index("ix_communication_threads_company_id", table_name="communication_threads")
    op.drop_index("ix_communication_threads_last_message_at", table_name="communication_threads")
    op.drop_index("ix_communication_threads_status", table_name="communication_threads")
    op.drop_index("ix_communication_threads_visitor_id", table_name="communication_threads")
    op.drop_index("ix_communication_threads_channel_type", table_name="communication_threads")
    op.drop_table("communication_threads")

    with op.batch_alter_table("job_applications", schema=None) as batch_op:
        batch_op.drop_index("uq_job_applications_vacancy_once")
        batch_op.create_index(
            "uq_job_applications_active_vacancy",
            ["company_id", "vacancy_id", "visitor_id"],
            unique=True,
            postgresql_where=sa.text(
                f"vacancy_id IS NOT NULL AND status NOT IN ({CLOSED_STATUSES})"
            ),
        )

    with op.batch_alter_table("job_vacancies", schema=None) as batch_op:
        batch_op.drop_constraint("ck_job_vacancies_positions_needed", type_="check")
        batch_op.drop_column("positions_needed")
