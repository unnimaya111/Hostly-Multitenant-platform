"""stage5_appointments_and_visitor_notifications

Revision ID: c2e7b4d91a10
Revises: a1c4e8b92f03
Create Date: 2026-12-20 14:15:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c2e7b4d91a10'
down_revision = 'a1c4e8b92f03'
branch_labels = None
depends_on = None

COMPANY_MATCH = "company_id = NULLIF(current_setting('app.company_id', true), '')::uuid"
VISITOR_MATCH = "visitor_id = NULLIF(current_setting('app.visitor_id', true), '')::uuid"
COMPANY_OR_VISITOR = f"{COMPANY_MATCH} OR {VISITOR_MATCH}"


def upgrade():
    op.create_table(
        'appointments',
        sa.Column('visitor_id', sa.Uuid(), nullable=True),
        sa.Column('department_id', sa.Uuid(), nullable=False),
        sa.Column('reference', sa.String(length=24), nullable=False),
        sa.Column('purpose', sa.String(length=300), nullable=False),
        sa.Column('scheduled_date', sa.Date(), nullable=False),
        sa.Column('start_time', sa.Time(), nullable=False),
        sa.Column('end_time', sa.Time(), nullable=False),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.String(length=30), nullable=False),
        sa.Column('decision_reason', sa.Text(), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('decided_by_staff_id', sa.Uuid(), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "status IN ('Pending', 'Approved', 'Rejected', 'Reschedule Requested', 'Cancelled', 'Not Attended', 'Completed')",
            name='ck_appointments_status',
        ),
        sa.CheckConstraint('length(btrim(purpose)) > 0', name='ck_appointments_purpose_not_blank'),
        sa.CheckConstraint('end_time > start_time AND ends_at > starts_at', name='ck_appointments_time_window'),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(
            ['company_id', 'decided_by_staff_id'],
            ['staff_users.company_id', 'staff_users.id'],
            name='fk_appointments_decided_by_staff',
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'department_id'],
            ['departments.company_id', 'departments.id'],
            name='fk_appointments_department',
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(['visitor_id'], ['visitors.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'id', name='uq_appointments_company_id_id'),
        sa.UniqueConstraint('reference'),
    )
    with op.batch_alter_table('appointments', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_appointments_company_id'), ['company_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_appointments_department_id'), ['department_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_appointments_expires_at'), ['expires_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_appointments_scheduled_date'), ['scheduled_date'], unique=False)
        batch_op.create_index(batch_op.f('ix_appointments_starts_at'), ['starts_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_appointments_status'), ['status'], unique=False)
        batch_op.create_index(batch_op.f('ix_appointments_visitor_id'), ['visitor_id'], unique=False)

    op.create_table(
        'appointment_history',
        sa.Column('appointment_id', sa.Uuid(), nullable=False),
        sa.Column('visitor_id', sa.Uuid(), nullable=True),
        sa.Column('from_status', sa.String(length=30), nullable=True),
        sa.Column('to_status', sa.String(length=30), nullable=False),
        sa.Column('actor_audience', sa.String(length=20), nullable=False),
        sa.Column('actor_id', sa.Uuid(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('scheduled_date', sa.Date(), nullable=False),
        sa.Column('start_time', sa.Time(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "actor_audience IN ('visitor', 'staff', 'system')",
            name='ck_appointment_history_actor_audience',
        ),
        sa.CheckConstraint(
            "to_status IN ('Pending', 'Approved', 'Rejected', 'Reschedule Requested', 'Cancelled', 'Not Attended', 'Completed')",
            name='ck_appointment_history_to_status',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'appointment_id'],
            ['appointments.company_id', 'appointments.id'],
            name='fk_appointment_history_appointment',
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('appointment_history', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_appointment_history_appointment_id'), ['appointment_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_appointment_history_company_id'), ['company_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_appointment_history_visitor_id'), ['visitor_id'], unique=False)

    op.create_table(
        'visitor_notifications',
        sa.Column('visitor_id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=True),
        sa.Column('appointment_id', sa.Uuid(), nullable=True),
        sa.Column('category', sa.String(length=40), nullable=False),
        sa.Column('title', sa.String(length=160), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('is_read', sa.Boolean(), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.CheckConstraint('length(btrim(message)) > 0', name='ck_visitor_notifications_message_not_blank'),
        sa.CheckConstraint('length(btrim(title)) > 0', name='ck_visitor_notifications_title_not_blank'),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['visitor_id'], ['visitors.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('visitor_notifications', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_visitor_notifications_appointment_id'), ['appointment_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_visitor_notifications_company_id'), ['company_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_visitor_notifications_created_at'), ['created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_visitor_notifications_visitor_id'), ['visitor_id'], unique=False)

    # Strict forced RLS & append-only enforcement: D2 platform context has zero access.
    for table in ('appointments', 'appointment_history'):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY appointment_isolation ON {table} "
            f"USING ({COMPANY_OR_VISITOR}) WITH CHECK ({COMPANY_OR_VISITOR})"
        )

    op.execute(
        "CREATE TRIGGER appointment_history_append_only BEFORE UPDATE OR DELETE ON appointment_history "
        "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
    )

    op.execute("ALTER TABLE visitor_notifications ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE visitor_notifications FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY visitor_notif_select ON visitor_notifications FOR SELECT USING ({VISITOR_MATCH})")
    op.execute(f"CREATE POLICY visitor_notif_insert ON visitor_notifications FOR INSERT WITH CHECK ({COMPANY_OR_VISITOR})")
    op.execute(
        f"CREATE POLICY visitor_notif_update ON visitor_notifications FOR UPDATE "
        f"USING ({VISITOR_MATCH}) WITH CHECK ({VISITOR_MATCH})"
    )


def downgrade():
    op.execute("DROP POLICY IF EXISTS visitor_notif_update ON visitor_notifications")
    op.execute("DROP POLICY IF EXISTS visitor_notif_insert ON visitor_notifications")
    op.execute("DROP POLICY IF EXISTS visitor_notif_select ON visitor_notifications")
    op.execute("DROP TRIGGER IF EXISTS appointment_history_append_only ON appointment_history")
    for table in ('appointment_history', 'appointments'):
        op.execute(f"DROP POLICY IF EXISTS appointment_isolation ON {table}")

    with op.batch_alter_table('visitor_notifications', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_visitor_notifications_visitor_id'))
        batch_op.drop_index(batch_op.f('ix_visitor_notifications_created_at'))
        batch_op.drop_index(batch_op.f('ix_visitor_notifications_company_id'))
        batch_op.drop_index(batch_op.f('ix_visitor_notifications_appointment_id'))

    op.drop_table('visitor_notifications')
    with op.batch_alter_table('appointment_history', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_appointment_history_visitor_id'))
        batch_op.drop_index(batch_op.f('ix_appointment_history_company_id'))
        batch_op.drop_index(batch_op.f('ix_appointment_history_appointment_id'))

    op.drop_table('appointment_history')
    with op.batch_alter_table('appointments', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_appointments_visitor_id'))
        batch_op.drop_index(batch_op.f('ix_appointments_status'))
        batch_op.drop_index(batch_op.f('ix_appointments_starts_at'))
        batch_op.drop_index(batch_op.f('ix_appointments_scheduled_date'))
        batch_op.drop_index(batch_op.f('ix_appointments_expires_at'))
        batch_op.drop_index(batch_op.f('ix_appointments_department_id'))
        batch_op.drop_index(batch_op.f('ix_appointments_company_id'))

    op.drop_table('appointments')
