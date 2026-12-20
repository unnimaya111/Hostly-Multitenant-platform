"""stage3_operating_hours_holidays_and_capacity

Revision ID: f6ff5c26f188
Revises: dc105ec57318
Create Date: 2026-12-19 21:46:48.821706

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'f6ff5c26f188'
down_revision = 'dc105ec57318'
branch_labels = None
depends_on = None

COMPANY_ONLY = "company_id = NULLIF(current_setting('app.company_id', true), '')::uuid"


def upgrade():
    op.create_table(
        'company_holidays',
        sa.Column('holiday_date', sa.Date(), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.CheckConstraint('length(btrim(name)) > 0', name='ck_company_holidays_name_not_blank'),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'holiday_date', name='uq_company_holidays_company_date'),
    )
    with op.batch_alter_table('company_holidays', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_company_holidays_company_id'), ['company_id'], unique=False)

    op.create_table(
        'company_hours',
        sa.Column('day_of_week', sa.Integer(), nullable=False),
        sa.Column('is_open', sa.Boolean(), nullable=False),
        sa.Column('open_time', sa.Time(), nullable=True),
        sa.Column('close_time', sa.Time(), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.CheckConstraint('NOT is_open OR (open_time IS NOT NULL AND close_time IS NOT NULL AND close_time > open_time)', name='ck_company_hours_open_window'),
        sa.CheckConstraint('day_of_week >= 0 AND day_of_week <= 6', name='ck_company_hours_day'),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'day_of_week', name='uq_company_hours_company_day'),
    )
    with op.batch_alter_table('company_hours', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_company_hours_company_id'), ['company_id'], unique=False)

    with op.batch_alter_table('companies', schema=None) as batch_op:
        batch_op.add_column(sa.Column('timezone', sa.String(length=64), server_default=sa.text("'UTC'"), nullable=False))
        batch_op.add_column(sa.Column('pending_expiry_hours', sa.Integer(), server_default=sa.text('48'), nullable=False))
        batch_op.add_column(sa.Column('slot_duration_minutes', sa.Integer(), server_default=sa.text('30'), nullable=False))
        batch_op.create_check_constraint('ck_companies_timezone_not_blank', 'length(btrim(timezone)) > 0')
        batch_op.create_check_constraint('ck_companies_pending_expiry_hours', 'pending_expiry_hours >= 1 AND pending_expiry_hours <= 336')
        batch_op.create_check_constraint('ck_companies_slot_duration_minutes', 'slot_duration_minutes IN (15, 20, 30, 45, 60)')

    with op.batch_alter_table('departments', schema=None) as batch_op:
        batch_op.add_column(sa.Column('slot_capacity', sa.Integer(), server_default=sa.text('1'), nullable=False))
        batch_op.create_check_constraint('ck_departments_slot_capacity', 'slot_capacity >= 1 AND slot_capacity <= 500')

    # Strict D2 forced RLS on new company scheduling tables (Platform Manager cannot read/write).
    for table in ('company_hours', 'company_holidays'):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({COMPANY_ONLY}) WITH CHECK ({COMPANY_ONLY})"
        )


def downgrade():
    for table in ('company_hours', 'company_holidays'):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")

    with op.batch_alter_table('departments', schema=None) as batch_op:
        batch_op.drop_constraint('ck_departments_slot_capacity', type_='check')
        batch_op.drop_column('slot_capacity')

    with op.batch_alter_table('companies', schema=None) as batch_op:
        batch_op.drop_constraint('ck_companies_slot_duration_minutes', type_='check')
        batch_op.drop_constraint('ck_companies_pending_expiry_hours', type_='check')
        batch_op.drop_constraint('ck_companies_timezone_not_blank', type_='check')
        batch_op.drop_column('slot_duration_minutes')
        batch_op.drop_column('pending_expiry_hours')
        batch_op.drop_column('timezone')

    with op.batch_alter_table('company_hours', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_company_hours_company_id'))

    op.drop_table('company_hours')
    with op.batch_alter_table('company_holidays', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_company_holidays_company_id'))

    op.drop_table('company_holidays')
