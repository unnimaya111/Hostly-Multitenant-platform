"""Departments and employees: validation, rules and audit entries for the Company Admin directory.

Every function takes the company from the signed-in staff user's company context, never from a
form. Records are never deleted. A department or employee is made inactive instead, and the
database refuses DELETE as a second wall (see the departments_and_employees migration).

Rules kept here (and repeated by database triggers as a backstop):
- Department names are unique per company ignoring case; an inactive department keeps its name.
- A department with active employees cannot be made inactive. Nothing is deactivated for you.
- An employee must be placed in an active department when created, moved or reactivated.
  An employee who is already inactive keeps their department even if it later becomes inactive.
"""
import json
import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models.directory import Department, Employee
from app.services import audit

PAGE_SIZE = 25
STATUSES = ("all", "active", "inactive")

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_PATTERN = re.compile(r"^[0-9+().\-\s]+$")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

DEPARTMENT_FIELDS = ("name", "description")
EMPLOYEE_FIELDS = ("full_name", "employee_code", "job_title", "work_email", "work_phone")

# Additional hires wanted per department (distinct from Employee directory headcount and any published team size).
STAFFING_MAX = 10000
PREDEFINED_DEPARTMENTS = (
    "Administration",
    "Customer Support",
    "Engineering",
    "Facilities",
    "Finance",
    "Human Resources",
    "IT & Security",
    "Legal",
    "Marketing",
    "Operations",
    "Procurement",
    "Sales",
)


# ---------------------------------------------------------------- small helpers

def parse_uuid(raw) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(raw))
    except (ValueError, AttributeError, TypeError):
        return None


def clean_filter(raw, maximum: int = 100) -> str:
    return " ".join((raw or "").split())[:maximum]


def clean_status(raw) -> str:
    return raw if raw in STATUSES else "all"


def like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


_like = like_pattern


def _text(form, name, label, maximum, errors, required=False) -> str | None:
    """One single-line text field: trimmed, inner spaces collapsed, no control characters."""
    raw = form.get(name, "") or ""
    if CONTROL_CHARS.search(raw.replace("\t", " ").replace("\r", " ").replace("\n", " ")):
        errors[name] = f"{label} contains characters that are not allowed."
        return None
    value = " ".join(raw.split())
    if not value:
        if required:
            errors[name] = f"{label} is required."
        return None
    if len(value) > maximum:
        errors[name] = f"{label} must be at most {maximum} characters."
        return None
    return value


def _constraint(error: IntegrityError) -> str | None:
    return getattr(getattr(error.orig, "diag", None), "constraint_name", None)


def _log(user, company, action, target_type, target, detail=None) -> None:
    audit.record(
        action,
        actor_audience="staff",
        actor_id=user.id,
        company_id=company.id,
        target_type=target_type,
        target_id=target.id,
        detail=detail or {},
    )


# ---------------------------------------------------------------- departments

def clean_department(form) -> tuple[dict, dict]:
    errors: dict = {}
    values = {
        "name": _text(form, "name", "Department name", 100, errors, required=True),
        "description": _text(form, "description", "Description", 500, errors),
    }
    if "employees_needed" in form:
        raw_needed = (form.get("employees_needed") or "").strip()
        if raw_needed == "":
            values["employees_needed"] = 0
        else:
            try:
                parsed = int(raw_needed)
                if parsed < 0 or parsed > STAFFING_MAX:
                    errors["employees_needed"] = f"Needed must be between 0 and {STAFFING_MAX}."
                else:
                    values["employees_needed"] = parsed
            except ValueError:
                errors["employees_needed"] = "Needed must be a whole number."
    return values, errors


def list_departments(company_id, q: str = "", status: str = "all"):
    """Departments with their real active and total employee counts."""
    active = func.count(Employee.id).filter(Employee.is_active.is_(True))
    stmt = (
        select(Department, active.label("active_count"), func.count(Employee.id).label("total_count"))
        .outerjoin(
            Employee,
            (Employee.department_id == Department.id) & (Employee.company_id == Department.company_id),
        )
        .where(Department.company_id == company_id)
        .group_by(Department.id)
        .order_by(func.lower(Department.name), Department.id)
    )
    if q:
        pattern = _like(q)
        stmt = stmt.where(
            Department.name.ilike(pattern, escape="\\")
            | Department.description.ilike(pattern, escape="\\")
        )
    if status == "active":
        stmt = stmt.where(Department.is_active.is_(True))
    elif status == "inactive":
        stmt = stmt.where(Department.is_active.is_(False))
    return db.session.execute(stmt).all()


def get_department(company_id, department_id) -> Department | None:
    return db.session.execute(
        select(Department).where(Department.company_id == company_id, Department.id == department_id)
    ).scalar_one_or_none()


def _name_problem(company_id, name: str, exclude_id=None) -> str | None:
    stmt = select(Department.is_active).where(
        Department.company_id == company_id, func.lower(Department.name) == func.lower(name)
    )
    if exclude_id is not None:
        stmt = stmt.where(Department.id != exclude_id)
    found = db.session.execute(stmt).first()
    if found is None:
        return None
    if found[0]:
        return "A department with this name already exists."
    return "An inactive department already uses this name. Inactive names stay reserved."


def _flush(errors: dict, constraints: dict) -> bool:
    """Write pending changes. A unique-constraint race becomes a field error, not a crash."""
    try:
        with db.session.begin_nested():
            db.session.flush()
    except IntegrityError as error:
        field_and_message = constraints.get(_constraint(error))
        if field_and_message is None:
            raise
        errors[field_and_message[0]] = field_and_message[1]
        return False
    return True


DEPARTMENT_CONSTRAINTS = {
    "uq_departments_company_name": ("name", "A department with this name already exists."),
}
EMPLOYEE_CONSTRAINTS = {
    "uq_employees_company_employee_code": (
        "employee_code",
        "Another employee in this company already has this Employee ID.",
    ),
}


def create_department(user, company, form) -> tuple[Department | None, dict, dict]:
    """Returns (department or None, field errors, the cleaned values for re-display)."""
    values, errors = clean_department(form)
    if not errors and (problem := _name_problem(company.id, values["name"])):
        errors["name"] = problem
    if errors:
        return None, errors, values
    department = Department(company_id=company.id, **values, is_active=True)
    db.session.add(department)
    if not _flush(errors, DEPARTMENT_CONSTRAINTS):
        db.session.rollback()
        return None, errors, values
    _log(user, company, "department.created", "department", department)
    db.session.commit()
    return department, {}, values


def update_department(user, company, department, form) -> tuple[dict, list[str], dict]:
    """Returns (field errors, names of the fields that changed, the cleaned values)."""
    values, errors = clean_department(form)
    if not errors and (problem := _name_problem(company.id, values["name"], department.id)):
        errors["name"] = problem
    if errors:
        return errors, [], values
    changed = [f for f in DEPARTMENT_FIELDS if getattr(department, f) != values[f]]
    if "employees_needed" in values and department.employees_needed != values["employees_needed"]:
        changed.append("employees_needed")
    if not changed:
        return {}, [], values
    for field in changed:
        setattr(department, field, values[field])
    if not _flush(errors, DEPARTMENT_CONSTRAINTS):
        db.session.rollback()
        return errors, [], values
    _log(user, company, "department.updated", "department", department, {"changed": changed})
    db.session.commit()
    return {}, changed, values


def set_department_active(user, company, department, active: bool) -> str | None:
    """Returns a plain-language reason if the change is not allowed, otherwise None."""
    # Lock the department row so a request that is adding an employee cannot slip past this check.
    db.session.refresh(department, with_for_update=True)
    if department.is_active == active:
        db.session.rollback()
        return None
    if not active:
        active_employees = db.session.scalar(
            select(func.count(Employee.id)).where(
                Employee.company_id == company.id,
                Employee.department_id == department.id,
                Employee.is_active.is_(True),
            )
        )
        if active_employees:
            db.session.rollback()
            noun = "employee" if active_employees == 1 else "employees"
            return (
                f"{department.name} still has {active_employees} active {noun}. "
                "Move or deactivate them first. Nothing was changed."
            )
    department.is_active = active
    db.session.flush()
    _log(
        user, company, "department.activated" if active else "department.deactivated",
        "department", department,
    )
    db.session.commit()
    return None


# ---------------------------------------------------------------- employees

def clean_employee(form) -> tuple[dict, dict]:
    errors: dict = {}
    values = {
        "full_name": _text(form, "full_name", "Full name", 120, errors, required=True),
        "employee_code": _text(form, "employee_code", "Employee ID", 50, errors),
        "job_title": _text(form, "job_title", "Job title", 120, errors),
        "work_email": _text(form, "work_email", "Work email", 254, errors),
        "work_phone": _text(form, "work_phone", "Work phone", 30, errors),
    }
    email = values["work_email"]
    if email and "work_email" not in errors:
        if not EMAIL_PATTERN.match(email):
            errors["work_email"] = "Enter a valid work email address."
        else:
            values["work_email"] = email.lower()
    phone = values["work_phone"]
    if (
        phone
        and "work_phone" not in errors
        and (not PHONE_PATTERN.match(phone) or sum(c.isdigit() for c in phone) < 5)
    ):
        errors["work_phone"] = "Enter a phone number with at least 5 digits."
    return values, errors


def list_employees(company_id, q="", department_id=None, status="all", page=1):
    """One page of employees plus the total count and the page actually shown."""
    conditions = [Employee.company_id == company_id]
    if q:
        pattern = _like(q)
        conditions.append(
            Employee.full_name.ilike(pattern, escape="\\")
            | Employee.employee_code.ilike(pattern, escape="\\")
            | Employee.job_title.ilike(pattern, escape="\\")
            | Employee.work_email.ilike(pattern, escape="\\")
        )
    if department_id is not None:
        conditions.append(Employee.department_id == department_id)
    if status == "active":
        conditions.append(Employee.is_active.is_(True))
    elif status == "inactive":
        conditions.append(Employee.is_active.is_(False))
    total = db.session.scalar(select(func.count(Employee.id)).where(*conditions)) or 0
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, page), pages)
    rows = db.session.scalars(
        select(Employee)
        .options(joinedload(Employee.department))
        .where(*conditions)
        .order_by(func.lower(Employee.full_name), Employee.id)
        .limit(PAGE_SIZE)
        .offset((page - 1) * PAGE_SIZE)
    ).all()
    return rows, total, page, pages


def get_employee(company_id, employee_id) -> Employee | None:
    return db.session.execute(
        select(Employee)
        .options(joinedload(Employee.department))
        .where(Employee.company_id == company_id, Employee.id == employee_id)
    ).scalar_one_or_none()


def all_departments(company_id) -> list[Department]:
    return list(
        db.session.scalars(
            select(Department)
            .where(Department.company_id == company_id)
            .order_by(func.lower(Department.name), Department.id)
        )
    )


def department_choices(company_id, current: Department | None = None) -> list[Department]:
    """Departments an employee can be placed in: the active ones, plus the one they already have."""
    return [
        d for d in all_departments(company_id)
        if d.is_active or (current is not None and d.id == current.id)
    ]


def _lock_target_department(company_id, raw_id, current_id, errors) -> Department | None:
    """Find the chosen department in this company and lock it so it stays active until we commit.

    An unchanged department is accepted as it is (an inactive employee may keep an inactive one).
    Any other choice must be an active department of this company.
    """
    department_id = parse_uuid(raw_id)
    department = None
    if department_id is not None:
        department = db.session.execute(
            select(Department)
            .where(Department.company_id == company_id, Department.id == department_id)
            .with_for_update(read=True)
        ).scalar_one_or_none()
    if department is None:
        errors["department_id"] = "Choose a department from the list."
        return None
    if department.id != current_id and not department.is_active:
        errors["department_id"] = "Choose an active department. Inactive departments cannot receive employees."
        return None
    return department


def create_employee(user, company, form) -> tuple[Employee | None, dict, dict]:
    values, errors = clean_employee(form)
    department = _lock_target_department(company.id, form.get("department_id"), None, errors)
    if errors:
        db.session.rollback()
        return None, errors, values
    employee = Employee(company_id=company.id, department_id=department.id, is_active=True, **values)
    db.session.add(employee)
    if not _flush(errors, EMPLOYEE_CONSTRAINTS):
        db.session.rollback()
        return None, errors, values
    _log(user, company, "employee.created", "employee", employee, {"department_id": str(department.id)})
    db.session.commit()
    return employee, {}, values


def update_employee(user, company, employee, form) -> tuple[dict, list[str], dict]:
    """Edit details. Status is changed only by set_employee_active."""
    values, errors = clean_employee(form)
    department = _lock_target_department(
        company.id, form.get("department_id"), employee.department_id, errors
    )
    if errors:
        db.session.rollback()
        return errors, [], values
    old_department_id = employee.department_id
    changed = [f for f in EMPLOYEE_FIELDS if getattr(employee, f) != values[f]]
    if department.id != old_department_id:
        changed.append("department")
    if not changed:
        db.session.rollback()
        return {}, [], values
    for field in EMPLOYEE_FIELDS:
        setattr(employee, field, values[field])
    employee.department_id = department.id
    if not _flush(errors, EMPLOYEE_CONSTRAINTS):
        db.session.rollback()
        return errors, [], values
    detail = {"changed": changed}
    if department.id != old_department_id:
        detail |= {"from_department_id": str(old_department_id), "to_department_id": str(department.id)}
    _log(user, company, "employee.updated", "employee", employee, detail)
    db.session.commit()
    return {}, changed, values


def set_employee_active(user, company, employee, active: bool) -> str | None:
    """Returns a plain-language reason if the change is not allowed, otherwise None."""
    if employee.is_active == active:
        return None
    if active:
        department = db.session.execute(
            select(Department)
            .where(Department.company_id == company.id, Department.id == employee.department_id)
            .with_for_update(read=True)
        ).scalar_one()
        if not department.is_active:
            db.session.rollback()
            return (
                f"The department {department.name} is inactive. Activate it first, or edit this "
                "employee and choose an active department."
            )
    employee.is_active = active
    db.session.flush()
    _log(user, company, "employee.activated" if active else "employee.deactivated", "employee", employee)
    db.session.commit()
    return None


# ---------------------------------------------------------------- department staffing needs


def parse_staffing_json(raw: str | None) -> list[dict]:
    """Decode saved onboarding department_staffing JSON safely."""
    if not raw:
        return []
    try:
        loaded = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(loaded, list):
        return []
    rows = []
    for item in loaded:
        if not isinstance(item, dict):
            continue
        dept = str(item.get("department") or "").strip()
        try:
            needed = int(item.get("employees_needed", 0))
        except (TypeError, ValueError):
            needed = 0
        if dept and 0 <= needed <= STAFFING_MAX:
            rows.append({"department": dept, "employees_needed": needed})
    return rows


def extract_raw_staffing_rows(form) -> list[dict]:
    """Read submitted staff_dept / staff_needed lists into row dicts preserving user input."""
    depts = form.getlist("staff_dept") if hasattr(form, "getlist") else []
    counts = form.getlist("staff_needed") if hasattr(form, "getlist") else []
    total = max(len(depts), len(counts))
    if total == 0:
        return [{"department": "", "employees_needed": 0}]
    rows = []
    for idx in range(total):
        dept = (depts[idx] if idx < len(depts) else "") or ""
        needed = (counts[idx] if idx < len(counts) else "0") or "0"
        rows.append({"department": dept.strip(), "employees_needed": needed.strip()})
    return rows


def apply_staffing_row_action(rows: list[dict], action: str | None) -> list[dict]:
    """Server-rendered Add/Remove row support so staffing works without JavaScript."""
    updated = [dict(r) for r in rows] or [{"department": "", "employees_needed": 0}]
    if action == "add":
        updated.append({"department": "", "employees_needed": 0})
    elif action and action.startswith("remove:") and len(updated) > 1:
        try:
            idx = int(action.split(":", 1)[1])
            if 0 <= idx < len(updated):
                updated.pop(idx)
        except ValueError:
            pass
    return updated


def clean_staffing_rows(
    form, allowed_names, *, require_counts: bool = True
) -> tuple[list[dict], list[dict], dict[str, str]]:
    """Validate submitted dynamic department rows against allowed departments (and optional staffing counts)."""
    raw_rows = extract_raw_staffing_rows(form)
    allowed_map = {name.lower(): name for name in allowed_names}
    errors: dict[str, str] = {}
    if not raw_rows:
        errors["departments"] = "Select at least one planned department."
        return [], [{"department": "", "employees_needed": 0}], errors

    seen: set[str] = set()
    cleaned: list[dict] = []
    for row in raw_rows:
        dept_raw = row["department"]
        key = dept_raw.lower()
        canonical = allowed_map.get(key)
        if not dept_raw:
            errors["departments"] = (
                "Select a department for every staffing row."
                if require_counts
                else "Select a planned department for every row."
            )
            break
        if canonical is None:
            errors["departments"] = "Only allowed department options may be selected."
            break
        if key in seen:
            errors["departments"] = f"Select each department only once (duplicate: {canonical})."
            break
        seen.add(key)

        if require_counts:
            try:
                needed = int(str(row["employees_needed"]))
            except ValueError:
                errors["departments"] = f"Enter a whole number between 0 and {STAFFING_MAX:,} for {canonical}."
                break
            if needed < 0 or needed > STAFFING_MAX:
                errors["departments"] = f"Enter a whole number between 0 and {STAFFING_MAX:,} for {canonical}."
                break
            cleaned.append({"department": canonical, "employees_needed": needed})
        else:
            cleaned.append({"department": canonical, "employees_needed": None})

    if errors:
        return [], raw_rows, errors
    return cleaned, cleaned, {}


DEPARTMENT_NAME_MAX = 100


def clean_custom_department_name(raw_name: str | None) -> tuple[str, str | None]:
    """Validate and normalize a custom department name for registration."""
    cleaned = " ".join((raw_name or "").split())
    if not cleaned:
        return "", "Enter a department name."
    if len(cleaned) > DEPARTMENT_NAME_MAX:
        return "", f"Department name must be at most {DEPARTMENT_NAME_MAX} characters."
    if CONTROL_CHARS.search(cleaned):
        return "", "Department name contains invalid characters."
    if "," in cleaned:
        return "", "Enter one department per entry (commas are not allowed)."
    return cleaned, None


def extract_custom_departments(form) -> list[str]:
    """Read submitted custom_departments values preserving trimmed user input."""
    raw = form.getlist("custom_departments") if hasattr(form, "getlist") else []
    result: list[str] = []
    for item in raw:
        cleaned = " ".join((item or "").split())
        if cleaned:
            result.append(cleaned)
    return result


def apply_custom_department_action(
    form, staffing_rows: list[dict], action: str | None
) -> tuple[list[str], str, str]:
    """Handle non-JS add_custom / remove_custom actions preserving existing custom departments."""
    custom_depts = extract_custom_departments(form)
    pending_input = " ".join((form.get("custom_dept_input") or "").split())
    if action == "add_custom":
        cleaned, err = clean_custom_department_name(pending_input)
        if err:
            return custom_depts, pending_input, err
        selected_keys = {
            " ".join((r.get("department") or "").split()).lower()
            for r in staffing_rows
            if (r.get("department") or "").strip()
        }
        custom_keys = {c.lower() for c in custom_depts}
        if cleaned.lower() in selected_keys or cleaned.lower() in custom_keys:
            return custom_depts, pending_input, f"Department '{cleaned}' has already been added."
        return [*custom_depts, cleaned], "", ""
    if action and action.startswith("remove_custom:"):
        try:
            idx = int(action.split(":", 1)[1])
            if 0 <= idx < len(custom_depts):
                custom_depts.pop(idx)
        except ValueError:
            pass
        return custom_depts, pending_input, ""
    return custom_depts, pending_input, ""


def clean_onboarding_departments(
    form,
) -> tuple[list[str], list[dict], list[str], str, dict[str, str]]:
    """Validate selected predefined departments plus optional custom departments for company onboarding."""
    raw_rows = extract_raw_staffing_rows(form)
    raw_custom = extract_custom_departments(form)
    pending_raw = " ".join((form.get("custom_dept_input") or "").split())
    allowed_map = {name.lower(): name for name in PREDEFINED_DEPARTMENTS}
    errors: dict[str, str] = {}

    selected_predefined: list[str] = []
    seen_keys: set[str] = set()
    for row in raw_rows:
        dept_raw = " ".join((row.get("department") or "").split())
        if not dept_raw:
            continue
        key = dept_raw.lower()
        canonical = allowed_map.get(key)
        if canonical is None:
            errors["departments"] = "Only allowed department options may be selected."
            break
        if key in seen_keys:
            errors["departments"] = f"Select each department only once (duplicate: {canonical})."
            break
        seen_keys.add(key)
        selected_predefined.append(canonical)

    cleaned_custom: list[str] = []
    if not errors:
        for item in raw_custom:
            cleaned, err = clean_custom_department_name(item)
            if err:
                errors["custom_dept"] = err
                break
            if cleaned.lower() in seen_keys:
                errors["custom_dept"] = f"Department '{cleaned}' has already been added."
                break
            seen_keys.add(cleaned.lower())
            cleaned_custom.append(cleaned)

    if not errors and pending_raw:
        cleaned_pending, err = clean_custom_department_name(pending_raw)
        if err:
            errors["custom_dept"] = err
        elif cleaned_pending.lower() in seen_keys:
            errors["custom_dept"] = f"Department '{cleaned_pending}' has already been added."
        else:
            seen_keys.add(cleaned_pending.lower())
            cleaned_custom.append(cleaned_pending)
            pending_raw = ""

    combined = [*selected_predefined, *cleaned_custom]
    if not errors and not combined:
        errors["departments"] = "Select at least one planned department."

    if errors:
        return [], raw_rows, raw_custom, pending_raw, errors
    return combined, raw_rows, cleaned_custom, pending_raw, {}


def staffing_department_options(company) -> list[str]:
    """Return predefined departments merged with any active custom company departments."""
    existing_active = db.session.scalars(
        select(Department.name).where(
            Department.company_id == company.id,
            Department.is_active.is_(True),
        )
    ).all()
    seen = {name.lower() for name in PREDEFINED_DEPARTMENTS}
    options = list(PREDEFINED_DEPARTMENTS)
    for name in existing_active:
        if name.lower() not in seen:
            seen.add(name.lower())
            options.append(name)
    return options


def ensure_onboarding_staffing(company) -> None:
    """Seed Department rows once an approved admin enters workspace."""
    has_depts = db.session.execute(
        select(Department.id).where(Department.company_id == company.id).limit(1)
    ).scalar_one_or_none()
    if has_depts is not None:
        return
    application = company.application
    if application is None:
        return
    rows = parse_staffing_json(application.department_staffing)
    if not rows and application.proposed_departments:
        rows = [
            {"department": part.strip(), "employees_needed": None}
            for part in application.proposed_departments.split(",")
            if part.strip()
        ]
    if not rows:
        return
    seen: set[str] = set()
    for row in rows:
        key = row["department"].lower()
        if key in seen:
            continue
        seen.add(key)
        db.session.add(
            Department(
                company_id=company.id,
                name=row["department"][:100],
                employees_needed=row["employees_needed"],
                is_active=True,
            )
        )
    db.session.commit()


def list_staffing_rows(company) -> list[dict]:
    """Return saved department staffing rows (additional hires needed per department)."""
    ensure_onboarding_staffing(company)
    depts = db.session.scalars(
        select(Department)
        .where(
            Department.company_id == company.id,
            Department.employees_needed.is_not(None),
        )
        .order_by(Department.name.asc())
    ).all()
    if not depts:
        return [{"department": "", "employees_needed": 0}]
    return [{"department": d.name, "employees_needed": d.employees_needed} for d in depts]


def save_staffing_rows(user, company, form) -> tuple[list[dict], dict[str, str]]:
    """Save department staffing rows inside tenant context without ever deleting department rows."""
    ensure_onboarding_staffing(company)
    allowed = staffing_department_options(company)
    rows, raw_rows, errors = clean_staffing_rows(form, allowed)
    if errors:
        return raw_rows, errors

    existing = db.session.scalars(
        select(Department).where(Department.company_id == company.id)
    ).all()
    by_lower = {d.name.lower(): d for d in existing}
    keep_keys: set[str] = set()
    for row in rows:
        key = row["department"].lower()
        keep_keys.add(key)
        dept = by_lower.get(key)
        if dept is None:
            db.session.add(
                Department(
                    company_id=company.id,
                    name=row["department"],
                    employees_needed=row["employees_needed"],
                    is_active=True,
                )
            )
        else:
            dept.employees_needed = row["employees_needed"]
            if not dept.is_active:
                dept.is_active = True

    for key, dept in by_lower.items():
        if key not in keep_keys and dept.employees_needed is not None:
            dept.employees_needed = None

    db.session.flush()
    audit.record(
        "company.staffing_updated",
        actor_audience="staff",
        actor_id=user.id,
        company_id=company.id,
        detail={"departments": [r["department"] for r in rows], "count": len(rows)},
    )
    db.session.commit()
    return rows, {}


def active_employee_count(company_id) -> int:
    """Actual number of active employee directory records for this company."""
    return (
        db.session.scalar(
            select(func.count(Employee.id)).where(
                Employee.company_id == company_id,
                Employee.is_active.is_(True),
            )
        )
        or 0
    )


def list_department_staffing(company) -> list:
    """Return active (or already-staffed) departments with actual active employee counts."""
    ensure_onboarding_staffing(company)
    rows = list_departments(company.id)
    return [
        row
        for row in rows
        if row.Department.is_active or row.Department.employees_needed is not None
    ]


def list_department_headcounts(company) -> list[Department]:
    """Return all configured company departments ordered by name for manual headcount entry."""
    ensure_onboarding_staffing(company)
    return all_departments(company.id)


def _update_department_integer_fields(
    user,
    company,
    form,
    *,
    prefix: str,
    attr: str,
    audit_action: str,
) -> tuple[dict[str, str], dict[str, str], int]:
    """Validate and update an integer (0..10,000) column across company-owned departments."""
    depts = all_departments(company.id)
    submitted_values: dict[str, str] = {}
    parsed_updates: list[tuple[Department, int]] = []
    errors: dict[str, str] = {}

    for dept in depts:
        field_name = f"{prefix}{dept.id}"
        if field_name not in form:
            continue
        raw = (form.get(field_name) or "").strip()
        submitted_values[str(dept.id)] = raw
        if not raw or not raw.isascii() or not raw.isdigit():
            errors[str(dept.id)] = f"Enter a whole number between 0 and {STAFFING_MAX:,} for {dept.name}."
            continue
        val = int(raw)
        if val < 0 or val > STAFFING_MAX:
            errors[str(dept.id)] = f"Value for {dept.name} must be between 0 and {STAFFING_MAX:,}."
            continue
        parsed_updates.append((dept, val))

    if errors:
        return submitted_values, errors, 0

    changed_names: list[str] = []
    for dept, val in parsed_updates:
        if getattr(dept, attr) != val:
            setattr(dept, attr, val)
            changed_names.append(dept.name)

    if changed_names:
        db.session.flush()
        audit.record(
            audit_action,
            actor_audience="staff",
            actor_id=user.id,
            company_id=company.id,
            detail={"departments": changed_names, "count": len(changed_names)},
        )
        db.session.commit()
    return submitted_values, {}, len(changed_names)


def update_department_staffing(user, company, form) -> tuple[dict[str, str], dict[str, str], int]:
    """Validate and update Department.employees_needed (0..10000) for company-owned departments."""
    return _update_department_integer_fields(
        user,
        company,
        form,
        prefix="needed_",
        attr="employees_needed",
        audit_action="company.staffing_updated",
    )


def update_department_manual_counts(user, company, form) -> tuple[dict[str, str], dict[str, str], int]:
    """Validate and update Department.manual_employee_count (0..10000) for company-owned departments."""
    return _update_department_integer_fields(
        user,
        company,
        form,
        prefix="headcount_",
        attr="manual_employee_count",
        audit_action="company.department_headcount_updated",
    )
