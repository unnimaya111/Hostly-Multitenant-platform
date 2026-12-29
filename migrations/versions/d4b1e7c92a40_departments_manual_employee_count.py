"""departments manual_employee_count

Revision ID: d4b1e7c92a40
Revises: 9c3d4e8f1a22
Create Date: 2026-12-22 20:50:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d4b1e7c92a40"
down_revision = "9c3d4e8f1a22"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "departments",
        sa.Column(
            "manual_employee_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.create_check_constraint(
        "ck_departments_manual_employee_count",
        "departments",
        "manual_employee_count >= 0 AND manual_employee_count <= 10000",
    )


def downgrade():
    op.drop_constraint("ck_departments_manual_employee_count", "departments", type_="check")
    op.drop_column("departments", "manual_employee_count")
