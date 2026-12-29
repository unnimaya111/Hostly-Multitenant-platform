"""link receptionist staff_users to employee directory records

Revision ID: c9d1e2f3a456
Revises: a8c4f1d2e930
Create Date: 2026-12-27 21:45:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "c9d1e2f3a456"
down_revision = "a8c4f1d2e930"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("staff_user_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_employees_staff_user",
        "employees",
        "staff_users",
        ["company_id", "staff_user_id"],
        ["company_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "uq_employees_company_staff_user",
        "employees",
        ["company_id", "staff_user_id"],
        unique=True,
        postgresql_where=sa.text("staff_user_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_employees_company_staff_user", table_name="employees")
    op.drop_constraint("fk_employees_staff_user", "employees", type_="foreignkey")
    op.drop_column("employees", "staff_user_id")
