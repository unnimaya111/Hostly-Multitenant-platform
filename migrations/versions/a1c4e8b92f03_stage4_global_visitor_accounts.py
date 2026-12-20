"""stage4_global_visitor_accounts

Revision ID: a1c4e8b92f03
Revises: f6ff5c26f188
Create Date: 2026-12-20 12:35:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'a1c4e8b92f03'
down_revision = 'f6ff5c26f188'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'visitors',
        sa.Column('email', sa.String(length=254), nullable=False),
        sa.Column('full_name', sa.String(length=120), nullable=False),
        sa.Column('phone', sa.String(length=30), nullable=True),
        sa.Column('password_hash', sa.String(length=255), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('failed_attempts', sa.Integer(), nullable=False),
        sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('length(btrim(email)) > 0', name='ck_visitors_email_not_blank'),
        sa.CheckConstraint('length(btrim(full_name)) > 0', name='ck_visitors_full_name_not_blank'),
        sa.CheckConstraint("status IN ('active', 'disabled')", name='ck_visitors_status'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('visitors', schema=None) as batch_op:
        batch_op.create_index('uq_visitors_email', [sa.literal_column('lower(email)')], unique=True)


def downgrade():
    with op.batch_alter_table('visitors', schema=None) as batch_op:
        batch_op.drop_index('uq_visitors_email')

    op.drop_table('visitors')
