"""stage7a offers, hiring link, second saturday closure, and read-only platform schedule RLS

Revision ID: e9f2a4b6c810
Revises: d4b1e7c92a40
Create Date: 2026-12-23 00:25:00.000000

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "e9f2a4b6c810"
down_revision = "d4b1e7c92a40"
branch_labels = None
depends_on = None

COMPANY_MATCH = "company_id = NULLIF(current_setting('app.company_id', true), '')::uuid"
VISITOR_MATCH = "visitor_id = NULLIF(current_setting('app.visitor_id', true), '')::uuid"
PLATFORM_READ_MATCH = (
    "current_setting('app.is_platform', true) = 'on' "
    "AND NULLIF(current_setting('app.platform_manager_id', true), '')::uuid IS NOT NULL"
)

OLD_STATUSES = "'Received', 'In review', 'Shortlisted', 'Not selected'"
NEW_STATUSES = (
    "'Received', 'In review', 'Shortlisted', 'Offer sent', "
    "'Offer accepted', 'Offer declined', 'Hired', 'Not selected'"
)
CLOSED_STATUSES = "'Not selected', 'Offer declined', 'Hired'"


def upgrade():
    # 1. Company recurring Second Saturday closure setting (default false preserves existing companies)
    with op.batch_alter_table("companies", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "close_second_saturdays",
                sa.Boolean(),
                server_default=sa.text("false"),
                nullable=False,
            )
        )

    # 2. Recruitment offer / acceptance / hiring columns & status expansion
    with op.batch_alter_table("job_applications", schema=None) as batch_op:
        batch_op.add_column(sa.Column("offer_message", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("offer_sent_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("offer_responded_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("hired_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("hired_department_id", sa.Uuid(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_job_applications_hired_department_id"),
            ["hired_department_id"],
            unique=False,
        )
        batch_op.create_foreign_key(
            "fk_job_applications_hired_department",
            "departments",
            ["company_id", "hired_department_id"],
            ["company_id", "id"],
            ondelete="RESTRICT",
        )
        batch_op.drop_constraint("ck_job_applications_status", type_="check")
        batch_op.create_check_constraint(
            "ck_job_applications_status",
            f"status IN ({NEW_STATUSES})",
        )
        batch_op.drop_constraint("ck_job_applications_closed_pair", type_="check")
        batch_op.create_check_constraint(
            "ck_job_applications_closed_pair",
            f"(status IN ({CLOSED_STATUSES})) = (closed_at IS NOT NULL)",
        )
        batch_op.drop_index("uq_job_applications_active_vacancy")
        batch_op.create_index(
            "uq_job_applications_active_vacancy",
            ["company_id", "vacancy_id", "visitor_id"],
            unique=True,
            postgresql_where=sa.text(
                f"vacancy_id IS NOT NULL AND status NOT IN ({CLOSED_STATUSES})"
            ),
        )
        batch_op.drop_index("uq_job_applications_active_general")
        batch_op.create_index(
            "uq_job_applications_active_general",
            ["company_id", "visitor_id"],
            unique=True,
            postgresql_where=sa.text(
                f"is_general_interest IS TRUE AND status NOT IN ({CLOSED_STATUSES})"
            ),
        )

    with op.batch_alter_table("job_application_updates", schema=None) as batch_op:
        batch_op.drop_constraint("ck_job_application_updates_to_status", type_="check")
        batch_op.create_check_constraint(
            "ck_job_application_updates_to_status",
            f"to_status IS NULL OR to_status IN ({NEW_STATUSES})",
        )

    # Narrow visitor-owned offer response RLS policy: only the candidate can transition Offer sent -> Offer accepted / Offer declined
    op.execute(
        "CREATE POLICY job_applications_update_visitor_offer ON job_applications FOR UPDATE "
        f"USING (({VISITOR_MATCH}) AND status = 'Offer sent') "
        f"WITH CHECK (({VISITOR_MATCH}) AND status IN ('Offer accepted', 'Offer declined'))"
    )

    # 3. Employee-to-application link with DB-level duplicate-hire prevention
    with op.batch_alter_table("employees", schema=None) as batch_op:
        batch_op.add_column(sa.Column("job_application_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            "fk_employees_job_application",
            "job_applications",
            ["company_id", "job_application_id"],
            ["company_id", "id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index(
            "uq_employees_company_job_application",
            ["company_id", "job_application_id"],
            unique=True,
            postgresql_where=sa.text("job_application_id IS NOT NULL"),
        )

    # 4. Read-only Platform Manager inspection RLS on company_hours & company_holidays
    for table in ("company_hours", "company_holidays"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(
            f"CREATE POLICY {table}_select ON {table} FOR SELECT "
            f"USING (({COMPANY_MATCH}) OR ({PLATFORM_READ_MATCH}))"
        )
        op.execute(
            f"CREATE POLICY {table}_insert ON {table} FOR INSERT "
            f"WITH CHECK ({COMPANY_MATCH})"
        )
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
            f"USING ({COMPANY_MATCH}) WITH CHECK ({COMPANY_MATCH})"
        )
        op.execute(
            f"CREATE POLICY {table}_delete ON {table} FOR DELETE "
            f"USING ({COMPANY_MATCH})"
        )


def downgrade():
    for table in ("company_hours", "company_holidays"):
        op.execute(f"DROP POLICY IF EXISTS {table}_delete ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_update ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_insert ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_select ON {table}")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({COMPANY_MATCH}) WITH CHECK ({COMPANY_MATCH})"
        )

    with op.batch_alter_table("employees", schema=None) as batch_op:
        batch_op.drop_index("uq_employees_company_job_application")
        batch_op.drop_constraint("fk_employees_job_application", type_="foreignkey")
        batch_op.drop_column("job_application_id")

    op.execute("DROP POLICY IF EXISTS job_applications_update_visitor_offer ON job_applications")

    with op.batch_alter_table("job_application_updates", schema=None) as batch_op:
        batch_op.drop_constraint("ck_job_application_updates_to_status", type_="check")
        batch_op.create_check_constraint(
            "ck_job_application_updates_to_status",
            f"to_status IS NULL OR to_status IN ({OLD_STATUSES})",
        )

    with op.batch_alter_table("job_applications", schema=None) as batch_op:
        batch_op.drop_index("uq_job_applications_active_general")
        batch_op.create_index(
            "uq_job_applications_active_general",
            ["company_id", "visitor_id"],
            unique=True,
            postgresql_where=sa.text("is_general_interest IS TRUE AND status <> 'Not selected'"),
        )
        batch_op.drop_index("uq_job_applications_active_vacancy")
        batch_op.create_index(
            "uq_job_applications_active_vacancy",
            ["company_id", "vacancy_id", "visitor_id"],
            unique=True,
            postgresql_where=sa.text("vacancy_id IS NOT NULL AND status <> 'Not selected'"),
        )
        batch_op.drop_constraint("ck_job_applications_closed_pair", type_="check")
        batch_op.create_check_constraint(
            "ck_job_applications_closed_pair",
            "(status = 'Not selected') = (closed_at IS NOT NULL)",
        )
        batch_op.drop_constraint("ck_job_applications_status", type_="check")
        batch_op.create_check_constraint(
            "ck_job_applications_status",
            f"status IN ({OLD_STATUSES})",
        )
        batch_op.drop_constraint("fk_job_applications_hired_department", type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_job_applications_hired_department_id"))
        batch_op.drop_column("hired_department_id")
        batch_op.drop_column("hired_at")
        batch_op.drop_column("offer_responded_at")
        batch_op.drop_column("offer_sent_at")
        batch_op.drop_column("offer_message")

    with op.batch_alter_table("companies", schema=None) as batch_op:
        batch_op.drop_column("close_second_saturdays")
