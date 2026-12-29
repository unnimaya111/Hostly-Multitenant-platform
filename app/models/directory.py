"""Company directory: departments and the employees who belong to them.

Employees are directory records, not accounts. They never sign in, and they are not a fifth
user category. Neither table ever loses rows: records are made inactive, never deleted (a
database trigger refuses DELETE, see the departments_and_employees migration).
"""
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin


class Department(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    __tablename__ = "departments"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500))
    # Additional hires wanted per department (distinct from Employee directory headcount and any published team size).
    employees_needed: Mapped[int | None] = mapped_column(Integer)
    # Manually maintained current department headcount (distinct from individual Employee directory rows and employees_needed).
    manual_employee_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # Maximum concurrent approved appointments allowed per time slot for this department (D5).
    slot_capacity: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    employees: Mapped[list["Employee"]] = relationship(back_populates="department")

    __table_args__ = (
        # Names are unique per company ignoring case. Inactive departments keep their name reserved.
        Index("uq_departments_company_name", "company_id", func.lower(name), unique=True),
        # Target of the composite foreign key from employees (blocks cross-company links).
        UniqueConstraint("company_id", "id", name="uq_departments_company_id_id"),
        CheckConstraint("length(btrim(name)) > 0", name="ck_departments_name_not_blank"),
        CheckConstraint(
            "employees_needed IS NULL OR (employees_needed >= 0 AND employees_needed <= 10000)",
            name="ck_departments_employees_needed",
        ),
        CheckConstraint(
            "manual_employee_count >= 0 AND manual_employee_count <= 10000",
            name="ck_departments_manual_employee_count",
        ),
        CheckConstraint(
            "slot_capacity >= 1 AND slot_capacity <= 500",
            name="ck_departments_slot_capacity",
        ),
    )


class Employee(UUIDMixin, TimestampMixin, TenantMixin, db.Model):
    __tablename__ = "employees"

    department_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    job_application_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    staff_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    employee_code: Mapped[str | None] = mapped_column(String(50))  # shown as "Employee ID"
    job_title: Mapped[str | None] = mapped_column(String(120))
    work_email: Mapped[str | None] = mapped_column(String(254))
    work_phone: Mapped[str | None] = mapped_column(String(30))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    department: Mapped[Department] = relationship(back_populates="employees")

    __table_args__ = (
        # An employee can only belong to a department of the same company.
        ForeignKeyConstraint(
            ["company_id", "department_id"],
            ["departments.company_id", "departments.id"],
            name="fk_employees_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "job_application_id"],
            ["job_applications.company_id", "job_applications.id"],
            name="fk_employees_job_application",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "staff_user_id"],
            ["staff_users.company_id", "staff_users.id"],
            name="fk_employees_staff_user",
            ondelete="RESTRICT",
        ),
        Index(
            "uq_employees_company_job_application",
            "company_id",
            "job_application_id",
            unique=True,
            postgresql_where=text("job_application_id IS NOT NULL"),
        ),
        Index(
            "uq_employees_company_staff_user",
            "company_id",
            "staff_user_id",
            unique=True,
            postgresql_where=text("staff_user_id IS NOT NULL"),
        ),
        # Employee ID is optional; when given it is unique per company (NULLs never collide).
        Index(
            "uq_employees_company_employee_code", "company_id", func.lower(employee_code), unique=True
        ),
        CheckConstraint("length(btrim(full_name)) > 0", name="ck_employees_full_name_not_blank"),
        CheckConstraint(
            "employee_code IS NULL OR length(btrim(employee_code)) > 0",
            name="ck_employees_employee_code_not_blank",
        ),
    )
