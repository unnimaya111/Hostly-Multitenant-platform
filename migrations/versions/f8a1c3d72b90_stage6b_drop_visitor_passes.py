"""stage6b_drop_visitor_passes

Revision ID: f8a1c3d72b90
Revises: e4f8a2b91c30
Create Date: 2026-12-21 01:25:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'f8a1c3d72b90'
down_revision = 'e4f8a2b91c30'
branch_labels = None
depends_on = None

COMPANY_MATCH = "company_id = NULLIF(current_setting('app.company_id', true), '')::uuid"
VISITOR_MATCH = "visitor_id = NULLIF(current_setting('app.visitor_id', true), '')::uuid"
COMPANY_OR_VISITOR = f"{COMPANY_MATCH} OR {VISITOR_MATCH}"


def upgrade():
    for policy in (
        'visitor_passes_delete',
        'visitor_passes_update',
        'visitor_passes_insert',
        'visitor_passes_select',
    ):
        op.execute(f"DROP POLICY IF EXISTS {policy} ON visitor_passes")

    with op.batch_alter_table('visitor_passes', schema=None) as batch_op:
        batch_op.drop_index('uq_visitor_passes_active_appointment')
        batch_op.drop_index(batch_op.f('ix_visitor_passes_visitor_id'))
        batch_op.drop_index(batch_op.f('ix_visitor_passes_expires_at'))
        batch_op.drop_index(batch_op.f('ix_visitor_passes_consumed_visit_id'))
        batch_op.drop_index(batch_op.f('ix_visitor_passes_company_id'))
        batch_op.drop_index(batch_op.f('ix_visitor_passes_appointment_id'))

    op.drop_table('visitor_passes')


def downgrade():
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

    op.execute("ALTER TABLE visitor_passes ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE visitor_passes FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY visitor_passes_select ON visitor_passes FOR SELECT USING ({COMPANY_OR_VISITOR})")
    op.execute(f"CREATE POLICY visitor_passes_insert ON visitor_passes FOR INSERT WITH CHECK ({COMPANY_MATCH})")
    op.execute(
        f"CREATE POLICY visitor_passes_update ON visitor_passes FOR UPDATE "
        f"USING ({COMPANY_MATCH}) WITH CHECK ({COMPANY_MATCH})"
    )
    op.execute(f"CREATE POLICY visitor_passes_delete ON visitor_passes FOR DELETE USING ({COMPANY_MATCH})")
