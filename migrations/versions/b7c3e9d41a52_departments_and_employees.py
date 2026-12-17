"""departments and employees: directory tables, row level security, delete protection

Revision ID: b7c3e9d41a52
Revises: 6a0a81b0a1f1
Create Date: 2026-12-16 09:00:00.000000

Adds two tenant tables. Protection follows the initial schema:
- row level security enabled AND forced, same tenant policy as staff_users;
- a composite foreign key so an employee can only point at a department of its own company;
- triggers so that records can never be deleted (make them inactive instead) and so that the
  "active employees need an active department" rule holds even for code that skips the app.
TRUNCATE is not a row-level event, so test cleanup and controlled maintenance are unaffected.
"""
import sqlalchemy as sa
from alembic import op

TENANT_TABLES = ("departments", "employees")
TENANT_MATCH = (
    "company_id = NULLIF(current_setting('app.company_id', true), '')::uuid "
    "OR current_setting('app.is_platform', true) = 'on'"
)

# revision identifiers, used by Alembic.
revision = 'b7c3e9d41a52'
down_revision = '6a0a81b0a1f1'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('departments',
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('description', sa.String(length=500), nullable=True),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('company_id', sa.Uuid(), nullable=False),
    sa.CheckConstraint('length(btrim(name)) > 0', name='ck_departments_name_not_blank'),
    sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('company_id', 'id', name='uq_departments_company_id_id')
    )
    with op.batch_alter_table('departments', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_departments_company_id'), ['company_id'], unique=False)
        batch_op.create_index('uq_departments_company_name', ['company_id', sa.literal_column('lower(name)')], unique=True)

    op.create_table('employees',
    sa.Column('department_id', sa.Uuid(), nullable=False),
    sa.Column('full_name', sa.String(length=120), nullable=False),
    sa.Column('employee_code', sa.String(length=50), nullable=True),
    sa.Column('job_title', sa.String(length=120), nullable=True),
    sa.Column('work_email', sa.String(length=254), nullable=True),
    sa.Column('work_phone', sa.String(length=30), nullable=True),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('company_id', sa.Uuid(), nullable=False),
    sa.CheckConstraint('employee_code IS NULL OR length(btrim(employee_code)) > 0', name='ck_employees_employee_code_not_blank'),
    sa.CheckConstraint('length(btrim(full_name)) > 0', name='ck_employees_full_name_not_blank'),
    sa.ForeignKeyConstraint(['company_id', 'department_id'], ['departments.company_id', 'departments.id'], name='fk_employees_department', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('employees', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_employees_company_id'), ['company_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_employees_department_id'), ['department_id'], unique=False)
        batch_op.create_index('uq_employees_company_employee_code', ['company_id', sa.literal_column('lower(employee_code)')], unique=True)

    # --- Row level security, exactly as for the other tenant tables. ---
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({TENANT_MATCH}) WITH CHECK ({TENANT_MATCH})"
        )

    # --- Records are never deleted. ---
    op.execute(
        "CREATE FUNCTION forbid_delete() RETURNS trigger AS $$ "
        "BEGIN RAISE EXCEPTION '% records cannot be deleted; make them inactive instead', "
        "TG_TABLE_NAME; END; $$ LANGUAGE plpgsql"
    )
    for table in TENANT_TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_delete()"
        )

    # --- An active employee needs an active department; a department with active employees
    # cannot be made inactive. FOR SHARE keeps the two checks safe against concurrent requests.
    op.execute(
        "CREATE FUNCTION employees_need_active_department() RETURNS trigger AS $$ "
        "BEGIN "
        "IF NEW.is_active AND (TG_OP = 'INSERT' OR NOT OLD.is_active "
        "OR OLD.department_id IS DISTINCT FROM NEW.department_id) THEN "
        "PERFORM 1 FROM departments d WHERE d.id = NEW.department_id "
        "AND d.company_id = NEW.company_id AND d.is_active FOR SHARE; "
        "IF NOT FOUND THEN "
        "RAISE EXCEPTION 'An active employee must belong to an active department'; "
        "END IF; END IF; RETURN NEW; END; $$ LANGUAGE plpgsql"
    )
    op.execute(
        "CREATE TRIGGER employees_active_department BEFORE INSERT OR UPDATE ON employees "
        "FOR EACH ROW EXECUTE FUNCTION employees_need_active_department()"
    )
    op.execute(
        "CREATE FUNCTION departments_keep_active_with_employees() RETURNS trigger AS $$ "
        "BEGIN "
        "IF OLD.is_active AND NOT NEW.is_active AND EXISTS ("
        "SELECT 1 FROM employees e WHERE e.department_id = NEW.id "
        "AND e.company_id = NEW.company_id AND e.is_active) THEN "
        "RAISE EXCEPTION 'A department with active employees cannot be made inactive'; "
        "END IF; RETURN NEW; END; $$ LANGUAGE plpgsql"
    )
    op.execute(
        "CREATE TRIGGER departments_active_employees BEFORE UPDATE ON departments "
        "FOR EACH ROW EXECUTE FUNCTION departments_keep_active_with_employees()"
    )


def downgrade():
    op.execute("DROP TRIGGER departments_active_employees ON departments")
    op.execute("DROP FUNCTION departments_keep_active_with_employees()")
    op.execute("DROP TRIGGER employees_active_department ON employees")
    op.execute("DROP FUNCTION employees_need_active_department()")
    for table in TENANT_TABLES:
        op.execute(f"DROP TRIGGER {table}_no_delete ON {table}")
    op.execute("DROP FUNCTION forbid_delete()")

    with op.batch_alter_table('employees', schema=None) as batch_op:
        batch_op.drop_index('uq_employees_company_employee_code')
        batch_op.drop_index(batch_op.f('ix_employees_department_id'))
        batch_op.drop_index(batch_op.f('ix_employees_company_id'))

    op.drop_table('employees')
    with op.batch_alter_table('departments', schema=None) as batch_op:
        batch_op.drop_index('uq_departments_company_name')
        batch_op.drop_index(batch_op.f('ix_departments_company_id'))

    op.drop_table('departments')
