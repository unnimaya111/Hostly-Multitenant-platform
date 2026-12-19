"""stage2_workflow_corrections_staff_and_staffing

Revision ID: dc105ec57318
Revises: 4eed65dfcf34
Create Date: 2026-12-19 14:45:57.504527

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'dc105ec57318'
down_revision = '4eed65dfcf34'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('company_applications', schema=None) as batch_op:
        batch_op.add_column(sa.Column('department_staffing', sa.Text(), nullable=True))

    with op.batch_alter_table('departments', schema=None) as batch_op:
        batch_op.add_column(sa.Column('employees_needed', sa.Integer(), nullable=True))
        batch_op.create_check_constraint(
            'ck_departments_employees_needed',
            'employees_needed IS NULL OR (employees_needed >= 0 AND employees_needed <= 10000)',
        )

    with op.batch_alter_table('staff_users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('login_id', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('must_change_password', sa.Boolean(), server_default=sa.text('false'), nullable=False))
        batch_op.alter_column('email', existing_type=sa.VARCHAR(length=254), nullable=True)

    # Backfill login_id for any existing receptionist rows under forced RLS before adding constraints.
    op.execute(
        """
        DO $$
        DECLARE
            comp RECORD;
            rec RECORD;
            base_id TEXT;
            candidate TEXT;
            suffix INT;
        BEGIN
            PERFORM set_config('app.is_platform', 'on', true);
            FOR comp IN SELECT id FROM companies LOOP
                PERFORM set_config('app.company_id', comp.id::text, true);
                FOR rec IN
                    SELECT id, email
                    FROM staff_users
                    WHERE company_id = comp.id AND role = 'receptionist' AND login_id IS NULL
                    ORDER BY created_at, id
                LOOP
                    base_id := regexp_replace(
                        lower(split_part(coalesce(rec.email, 'desk'), '@', 1)),
                        '[^a-z0-9._-]+',
                        '-',
                        'g'
                    );
                    base_id := trim(both '-' from left(base_id, 28));
                    IF length(base_id) < 3 THEN
                        base_id := 'desk-' || substr(replace(rec.id::text, '-', ''), 1, 6);
                    END IF;
                    candidate := left(base_id, 32);
                    suffix := 1;
                    WHILE EXISTS (
                        SELECT 1 FROM staff_users
                        WHERE company_id = comp.id AND lower(login_id) = lower(candidate)
                    ) LOOP
                        suffix := suffix + 1;
                        candidate := left(base_id, 32 - length('-' || suffix::text)) || '-' || suffix::text;
                    END LOOP;
                    UPDATE staff_users SET login_id = candidate WHERE id = rec.id;
                END LOOP;
            END LOOP;
            PERFORM set_config('app.company_id', '', true);
            PERFORM set_config('app.is_platform', '', true);
        END $$;
        """
    )

    with op.batch_alter_table('staff_users', schema=None) as batch_op:
        batch_op.create_index(
            'uq_staff_users_company_login_id',
            ['company_id', sa.literal_column('lower(login_id)')],
            unique=True,
            postgresql_where=sa.text('login_id IS NOT NULL'),
        )
        batch_op.create_check_constraint(
            'ck_staff_users_admin_email',
            "role <> 'company_admin' OR (email IS NOT NULL AND length(btrim(email)) > 0)",
        )
        batch_op.create_check_constraint(
            'ck_staff_users_receptionist_login_id',
            "role <> 'receptionist' OR (login_id IS NOT NULL AND login_id ~ '^[a-z0-9._-]{3,32}$')",
        )
        batch_op.create_check_constraint(
            'ck_staff_users_login_id_format',
            "login_id IS NULL OR login_id ~ '^[a-z0-9._-]{3,32}$'",
        )


def downgrade():
    with op.batch_alter_table('staff_users', schema=None) as batch_op:
        batch_op.drop_constraint('ck_staff_users_login_id_format', type_='check')
        batch_op.drop_constraint('ck_staff_users_receptionist_login_id', type_='check')
        batch_op.drop_constraint('ck_staff_users_admin_email', type_='check')
        batch_op.drop_index('uq_staff_users_company_login_id', postgresql_where=sa.text('login_id IS NOT NULL'))
        batch_op.alter_column('email', existing_type=sa.VARCHAR(length=254), nullable=False)
        batch_op.drop_column('must_change_password')
        batch_op.drop_column('login_id')

    with op.batch_alter_table('departments', schema=None) as batch_op:
        batch_op.drop_constraint('ck_departments_employees_needed', type_='check')
        batch_op.drop_column('employees_needed')

    with op.batch_alter_table('company_applications', schema=None) as batch_op:
        batch_op.drop_column('department_staffing')
