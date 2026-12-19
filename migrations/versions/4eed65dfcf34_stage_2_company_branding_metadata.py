"""stage 2 company branding metadata

Revision ID: 4eed65dfcf34
Revises: bf99e1e4e132
Create Date: 2026-12-19 13:16:47.728111

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '4eed65dfcf34'
down_revision = 'bf99e1e4e132'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('companies', schema=None) as batch_op:
        batch_op.add_column(sa.Column('logo_stored_name', sa.String(length=80), nullable=True))
        batch_op.add_column(sa.Column('logo_content_type', sa.String(length=100), nullable=True))
        batch_op.add_column(sa.Column('cover_stored_name', sa.String(length=80), nullable=True))
        batch_op.add_column(sa.Column('cover_content_type', sa.String(length=100), nullable=True))
        batch_op.create_unique_constraint('uq_companies_logo_stored_name', ['logo_stored_name'])
        batch_op.create_unique_constraint('uq_companies_cover_stored_name', ['cover_stored_name'])
        batch_op.create_check_constraint(
            'ck_companies_logo_pair',
            '(logo_stored_name IS NULL) = (logo_content_type IS NULL)',
        )
        batch_op.create_check_constraint(
            'ck_companies_cover_pair',
            '(cover_stored_name IS NULL) = (cover_content_type IS NULL)',
        )


def downgrade():
    with op.batch_alter_table('companies', schema=None) as batch_op:
        batch_op.drop_constraint('ck_companies_cover_pair', type_='check')
        batch_op.drop_constraint('ck_companies_logo_pair', type_='check')
        batch_op.drop_constraint('uq_companies_cover_stored_name', type_='unique')
        batch_op.drop_constraint('uq_companies_logo_stored_name', type_='unique')
        batch_op.drop_column('cover_content_type')
        batch_op.drop_column('cover_stored_name')
        batch_op.drop_column('logo_content_type')
        batch_op.drop_column('logo_stored_name')
