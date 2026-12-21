"""stage6_qr_passes_and_visits

Revision ID: e4f8a2b91c30
Revises: c2e7b4d91a10
Create Date: 2026-12-21 00:25:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'e4f8a2b91c30'
down_revision = 'c2e7b4d91a10'
branch_labels = None
depends_on = None

COMPANY_MATCH = "company_id = NULLIF(current_setting('app.company_id', true), '')::uuid"
VISITOR_MATCH = "visitor_id = NULLIF(current_setting('app.visitor_id', true), '')::uuid"
COMPANY_OR_VISITOR = f"{COMPANY_MATCH} OR {VISITOR_MATCH}"


def upgrade():
    op.create_table(
        'visits',
        sa.Column('appointment_id', sa.Uuid(), nullable=True),
        sa.Column('visitor_id', sa.Uuid(), nullable=True),
        sa.Column('department_id', sa.Uuid(), nullable=False),
        sa.Column('visit_type', sa.String(length=20), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('visitor_name', sa.String(length=120), nullable=False),
        sa.Column('visitor_email', sa.String(length=254), nullable=True),
        sa.Column('visitor_phone', sa.String(length=30), nullable=True),
        sa.Column('purpose', sa.String(length=300), nullable=False),
        sa.Column('checked_in_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('checked_in_by_staff_id', sa.Uuid(), nullable=True),
        sa.Column('meeting_started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('meeting_started_by_staff_id', sa.Uuid(), nullable=True),
        sa.Column('checked_out_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('checked_out_by_staff_id', sa.Uuid(), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.CheckConstraint("visit_type IN ('appointment', 'walk_in')", name='ck_visits_visit_type'),
        sa.CheckConstraint("status IN ('checked_in', 'meeting_started', 'checked_out')", name='ck_visits_status'),
        sa.CheckConstraint(
            "visit_type <> 'walk_in' OR (appointment_id IS NULL AND visitor_id IS NULL)",
            name='ck_visits_walk_in_unlinked',
        ),
        sa.CheckConstraint(
            "visit_type <> 'appointment' OR appointment_id IS NOT NULL",
            name='ck_visits_appointment_required',
        ),
        sa.CheckConstraint('length(btrim(visitor_name)) > 0', name='ck_visits_visitor_name_not_blank'),
        sa.CheckConstraint('length(btrim(purpose)) > 0', name='ck_visits_purpose_not_blank'),
        sa.CheckConstraint(
            "(status = 'checked_out') = (checked_out_at IS NOT NULL)",
            name='ck_visits_checked_out_pair',
        ),
        sa.CheckConstraint(
            'meeting_started_at IS NULL OR meeting_started_at >= checked_in_at',
            name='ck_visits_meeting_after_checkin',
        ),
        sa.CheckConstraint(
            'checked_out_at IS NULL OR checked_out_at >= checked_in_at',
            name='ck_visits_checkout_after_checkin',
        ),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['visitor_id'], ['visitors.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(
            ['company_id', 'appointment_id'],
            ['appointments.company_id', 'appointments.id'],
            name='fk_visits_appointment',
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'department_id'],
            ['departments.company_id', 'departments.id'],
            name='fk_visits_department',
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'checked_in_by_staff_id'],
            ['staff_users.company_id', 'staff_users.id'],
            name='fk_visits_checked_in_by',
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'meeting_started_by_staff_id'],
            ['staff_users.company_id', 'staff_users.id'],
            name='fk_visits_meeting_started_by',
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'checked_out_by_staff_id'],
            ['staff_users.company_id', 'staff_users.id'],
            name='fk_visits_checked_out_by',
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'id', name='uq_visits_company_id_id'),
    )
    with op.batch_alter_table('visits', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_visits_appointment_id'), ['appointment_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_visits_checked_in_at'), ['checked_in_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_visits_checked_out_at'), ['checked_out_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_visits_company_id'), ['company_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_visits_department_id'), ['department_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_visits_status'), ['status'], unique=False)
        batch_op.create_index(batch_op.f('ix_visits_visitor_id'), ['visitor_id'], unique=False)
        batch_op.create_index(
            'uq_visits_open_visitor_company',
            ['company_id', 'visitor_id'],
            unique=True,
            postgresql_where=sa.text('visitor_id IS NOT NULL AND checked_out_at IS NULL'),
        )
        batch_op.create_index(
            'uq_visits_open_appointment',
            ['company_id', 'appointment_id'],
            unique=True,
            postgresql_where=sa.text('appointment_id IS NOT NULL AND checked_out_at IS NULL'),
        )

    op.create_table(
        'visitor_passes',
        sa.Column('appointment_id', sa.Uuid(), nullable=False),
        sa.Column('visitor_id', sa.Uuid(), nullable=False),
        sa.Column('manual_code', sa.String(length=20), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('issued_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revocation_reason', sa.String(length=120), nullable=True),
        sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('consumed_visit_id', sa.Uuid(), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            'length(btrim(manual_code)) > 0',
            name='ck_visitor_passes_manual_code_not_blank',
        ),
        sa.CheckConstraint('length(token_hash) = 64', name='ck_visitor_passes_token_hash_len'),
        sa.CheckConstraint('expires_at > issued_at', name='ck_visitor_passes_expires_after_issued'),
        sa.CheckConstraint(
            '(consumed_at IS NULL) = (consumed_visit_id IS NULL)',
            name='ck_visitor_passes_consumed_pair',
        ),
        sa.CheckConstraint(
            'revoked_at IS NULL OR consumed_at IS NULL',
            name='ck_visitor_passes_not_revoked_and_consumed',
        ),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['visitor_id'], ['visitors.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(
            ['company_id', 'appointment_id'],
            ['appointments.company_id', 'appointments.id'],
            name='fk_visitor_passes_appointment',
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'consumed_visit_id'],
            ['visits.company_id', 'visits.id'],
            name='fk_visitor_passes_consumed_visit',
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('manual_code'),
        sa.UniqueConstraint('token_hash'),
    )
    with op.batch_alter_table('visitor_passes', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_visitor_passes_appointment_id'), ['appointment_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_visitor_passes_company_id'), ['company_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_visitor_passes_consumed_visit_id'), ['consumed_visit_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_visitor_passes_expires_at'), ['expires_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_visitor_passes_visitor_id'), ['visitor_id'], unique=False)
        batch_op.create_index(
            'uq_visitor_passes_active_appointment',
            ['company_id', 'appointment_id'],
            unique=True,
            postgresql_where=sa.text('revoked_at IS NULL AND consumed_at IS NULL'),
        )

    # Strict forced RLS: company staff can read/write own-company records;
    # visitors may only read their own passes and own non-walkin visits; D2 platform context has zero access.
    for table in ('visits', 'visitor_passes'):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select ON {table} FOR SELECT USING ({COMPANY_OR_VISITOR})")
        op.execute(f"CREATE POLICY {table}_insert ON {table} FOR INSERT WITH CHECK ({COMPANY_MATCH})")
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
            f"USING ({COMPANY_MATCH}) WITH CHECK ({COMPANY_MATCH})"
        )
        op.execute(f"CREATE POLICY {table}_delete ON {table} FOR DELETE USING ({COMPANY_MATCH})")


def downgrade():
    for table in ('visitor_passes', 'visits'):
        op.execute(f"DROP POLICY IF EXISTS {table}_delete ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_update ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_insert ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_select ON {table}")

    with op.batch_alter_table('visitor_passes', schema=None) as batch_op:
        batch_op.drop_index('uq_visitor_passes_active_appointment')
        batch_op.drop_index(batch_op.f('ix_visitor_passes_visitor_id'))
        batch_op.drop_index(batch_op.f('ix_visitor_passes_expires_at'))
        batch_op.drop_index(batch_op.f('ix_visitor_passes_consumed_visit_id'))
        batch_op.drop_index(batch_op.f('ix_visitor_passes_company_id'))
        batch_op.drop_index(batch_op.f('ix_visitor_passes_appointment_id'))

    op.drop_table('visitor_passes')
    with op.batch_alter_table('visits', schema=None) as batch_op:
        batch_op.drop_index('uq_visits_open_appointment')
        batch_op.drop_index('uq_visits_open_visitor_company')
        batch_op.drop_index(batch_op.f('ix_visits_visitor_id'))
        batch_op.drop_index(batch_op.f('ix_visits_status'))
        batch_op.drop_index(batch_op.f('ix_visits_department_id'))
        batch_op.drop_index(batch_op.f('ix_visits_company_id'))
        batch_op.drop_index(batch_op.f('ix_visits_checked_out_at'))
        batch_op.drop_index(batch_op.f('ix_visits_checked_in_at'))
        batch_op.drop_index(batch_op.f('ix_visits_appointment_id'))

    op.drop_table('visits')
