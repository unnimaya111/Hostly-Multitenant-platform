"""Company Admin directory: departments and employees.

Every route is Company Admin only. The company always comes from the URL slug that was checked
against the signed-in session, never from a form field. Receptionists get 403, signed-out people
(and Platform Manager or Visitor sessions, which are different cookies) go to the staff sign-in.
"""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy import func, select

from app.extensions import db
from app.models.accounts import StaffRole
from app.models.directory import Employee
from app.security.permissions import staff_required
from app.services import directory as directory_service
from app.services.timefmt import DEFAULT_DISPLAY_TIMEZONE, format_datetime_12h
from app.web.company_portal import add_slug, load_company, workspace_context

bp = Blueprint("directory", __name__, url_prefix="/c/<slug>/app")
bp.url_value_preprocessor(load_company)  # same tenant lookup as the rest of the company portal
bp.url_defaults(add_slug)

admin_only = staff_required(StaffRole.COMPANY_ADMIN.value)


def _when(moment) -> str:
    tz = getattr(getattr(g, "company", None), "timezone", None) or DEFAULT_DISPLAY_TIMEZONE
    return format_datetime_12h(moment, tz, include_tz=True) if moment else ""


def _flash_result(reason: str | None, done: str) -> None:
    flash(reason or done, "error" if reason else "success")


# ---------------------------------------------------------------- departments

def _departments_page(
    form,
    errors=None,
    editing=None,
    edit_form=None,
    edit_errors=None,
    code=200,
):
    q = directory_service.clean_filter(request.values.get("q"))
    status = directory_service.clean_status(request.values.get("status"))
    rows = directory_service.list_departments(g.company.id, q, status)
    selected_dept_id = directory_service.parse_uuid(request.values.get("dept"))
    selected_dept = None
    selected_dept_employees: list[Employee] = []
    if selected_dept_id is not None:
        selected_dept = directory_service.get_department(g.company.id, selected_dept_id)
        if selected_dept is not None:
            selected_dept_employees = list(
                db.session.scalars(
                    select(Employee)
                    .where(
                        Employee.company_id == g.company.id,
                        Employee.department_id == selected_dept.id,
                    )
                    .order_by(func.lower(Employee.full_name), Employee.id)
                ).all()
            )
    resolved_edit_form = edit_form
    if resolved_edit_form is None and editing is not None:
        resolved_edit_form = {
            "name": editing.name,
            "description": editing.description or "",
            "employees_needed": str(editing.employees_needed if editing.employees_needed is not None else 0),
        }
    page = render_template(
        "company/departments.html",
        page_title="Employees & Departments",
        rows=rows,
        selected_dept=selected_dept,
        selected_dept_employees=selected_dept_employees,
        active_employees_count=directory_service.active_employee_count(g.company.id),
        q=q,
        status=status,
        form=form,
        errors=errors or {},
        editing=editing,
        edit_form=resolved_edit_form or {"name": "", "description": "", "employees_needed": "0"},
        edit_errors=edit_errors or {},
        **workspace_context("departments"),
    )
    return page, code


@bp.get("/departments")
@admin_only
def departments():
    editing = None
    if request.args.get("edit"):
        edit_id = directory_service.parse_uuid(request.args["edit"])
        editing = directory_service.get_department(g.company.id, edit_id) if edit_id else None
        if editing is None:
            abort(404)
    return _departments_page({"name": "", "description": ""}, editing=editing)


@bp.post("/departments")
@admin_only
def department_create():
    department, errors, _ = directory_service.create_department(g.staff_user, g.company, request.form)
    if department is None:
        return _departments_page(
            {f: request.form.get(f, "") for f in directory_service.DEPARTMENT_FIELDS}, errors, code=422
        )
    flash(f"Department {department.name} was added.", "success")
    return redirect(url_for("directory.departments"))


def _department_or_404(department_id):
    department = directory_service.get_department(g.company.id, department_id)
    if department is None:
        abort(404)
    return department


@bp.post("/departments/<uuid:department_id>")
@admin_only
def department_update(department_id):
    department = _department_or_404(department_id)
    errors, changed, _ = directory_service.update_department(
        g.staff_user, g.company, department, request.form
    )
    if errors:
        edit_form = {
            f: request.form.get(f, "")
            for f in (*directory_service.DEPARTMENT_FIELDS, "employees_needed")
        }
        return _departments_page(
            {"name": "", "description": ""},
            editing=_department_or_404(department_id),
            edit_form=edit_form,
            edit_errors=errors,
            code=422,
        )
    flash("Department details were saved." if changed else "No changes to save.", "success")
    q = directory_service.clean_filter(request.form.get("q"))
    status = directory_service.clean_status(request.form.get("status"))
    return redirect(
        url_for(
            "directory.departments",
            q=q or None,
            status=status if status != "all" else None,
        )
    )


@bp.post("/departments/<uuid:department_id>/activate")
@admin_only
def department_activate(department_id):
    department = _department_or_404(department_id)
    reason = directory_service.set_department_active(g.staff_user, g.company, department, True)
    _flash_result(reason, "Department was activated.")
    return redirect(url_for("directory.departments"))


@bp.post("/departments/<uuid:department_id>/deactivate")
@admin_only
def department_deactivate(department_id):
    department = _department_or_404(department_id)
    reason = directory_service.set_department_active(g.staff_user, g.company, department, False)
    _flash_result(reason, "Department was deactivated.")
    return redirect(url_for("directory.departments"))


# ---------------------------------------------------------------- employees

def _employees_page(*, headcount_values=None, headcount_errors=None, code=200):
    q = directory_service.clean_filter(request.values.get("q"))
    status = directory_service.clean_status(request.values.get("status"))
    department_id = directory_service.parse_uuid(request.values.get("department"))
    selected_department = (
        directory_service.get_department(g.company.id, department_id)
        if department_id is not None
        else None
    )
    page = request.values.get("page", type=int) or 1
    rows, total, page, pages = directory_service.list_employees(
        g.company.id, q, department_id, status, page
    )
    dept_rows = directory_service.list_departments(g.company.id, "", "all")
    active_count = directory_service.active_employee_count(g.company.id)
    return (
        render_template(
            "company/employees.html",
            page_title="Employees",
            rows=rows,
            total=total,
            selected_department=selected_department,
            active_employees_count=active_count,
            dept_counts=dept_rows,
            page=page,
            pages=pages,
            q=q,
            status=status,
            department=str(department_id) if department_id else "",
            filtered=bool(q or department_id or status != "all"),
            **workspace_context("departments"),
        ),
        code,
    )


@bp.get("/employees")
@admin_only
def employees():
    return _employees_page()


@bp.post("/employees/headcounts")
@admin_only
def employees_headcounts():
    target_dept_id = directory_service.parse_uuid(request.form.get("save_department"))
    form_data = request.form
    if target_dept_id is not None:
        key = f"headcount_{target_dept_id}"
        form_data = {key: request.form.get(key, "")}
    submitted_values, errors, changed = directory_service.update_department_manual_counts(
        g.staff_user, g.company, form_data
    )
    if errors:
        return _employees_page(
            headcount_values=submitted_values,
            headcount_errors=errors,
            code=422,
        )
    flash(
        "Department employee counts were saved." if changed else "No department employee count changes to save.",
        "success",
    )
    return redirect(url_for("directory.employees"))


@bp.post("/employees/staffing")
@admin_only
def employees_staffing():
    _submitted_values, errors, changed = directory_service.update_department_staffing(
        g.staff_user, g.company, request.form
    )
    if errors:
        return _employees_page(code=422)
    flash(
        "Department staffing requirements were saved." if changed else "No staffing changes to save.",
        "success",
    )
    q = directory_service.clean_filter(request.form.get("q"))
    status = directory_service.clean_status(request.form.get("status"))
    department_id = directory_service.parse_uuid(request.form.get("department"))
    return redirect(
        url_for(
            "directory.employees",
            q=q or None,
            department=str(department_id) if department_id else None,
            status=status if status != "all" else None,
        )
    )


def _employee_form_page(*, employee, form, errors, code=200):
    choices = directory_service.department_choices(
        g.company.id, employee.department if employee else None
    )
    return render_template(
        "company/employee_form.html",
        page_title="Edit employee" if employee else "Add employee",
        employee=employee,
        form=form,
        errors=errors,
        department_options=[("", "Choose a department")]
        + [(str(d.id), d.name if d.is_active else f"{d.name} (inactive)") for d in choices],
        has_departments=bool(directory_service.all_departments(g.company.id)),
        **workspace_context("employees"),
    ), code


def _form_values(employee=None) -> dict:
    fields = directory_service.EMPLOYEE_FIELDS
    if employee is not None:
        values = {f: getattr(employee, f) or "" for f in fields}
        values["department_id"] = str(employee.department_id)
        return values
    values = {f: "" for f in fields}
    values["department_id"] = ""
    return values


def _submitted() -> dict:
    values = {f: request.form.get(f, "") for f in directory_service.EMPLOYEE_FIELDS}
    values["department_id"] = request.form.get("department_id", "")
    return values


def _employee_or_404(employee_id):
    employee = directory_service.get_employee(g.company.id, employee_id)
    if employee is None:
        abort(404)
    return employee


@bp.get("/employees/new")
@admin_only
def employee_new():
    form = _form_values()
    dept_id = directory_service.parse_uuid(request.args.get("department"))
    if dept_id is not None and directory_service.get_department(g.company.id, dept_id) is not None:
        form["department_id"] = str(dept_id)
    return _employee_form_page(employee=None, form=form, errors={})


@bp.post("/employees/new")
@admin_only
def employee_create():
    employee, errors, _ = directory_service.create_employee(g.staff_user, g.company, request.form)
    if employee is None:
        return _employee_form_page(employee=None, form=_submitted(), errors=errors, code=422)
    flash(f"{employee.full_name} was added.", "success")
    return redirect(url_for("directory.employee_detail", employee_id=employee.id))


@bp.get("/employees/<uuid:employee_id>")
@admin_only
def employee_detail(employee_id):
    employee = _employee_or_404(employee_id)
    return render_template(
        "company/employee_detail.html",
        page_title=employee.full_name,
        employee=employee,
        created=_when(employee.created_at),
        updated=_when(employee.updated_at),
        **workspace_context("employees"),
    )


@bp.get("/employees/<uuid:employee_id>/edit")
@admin_only
def employee_edit(employee_id):
    employee = _employee_or_404(employee_id)
    return _employee_form_page(employee=employee, form=_form_values(employee), errors={})


@bp.post("/employees/<uuid:employee_id>/edit")
@admin_only
def employee_update(employee_id):
    employee = _employee_or_404(employee_id)
    errors, changed, _ = directory_service.update_employee(
        g.staff_user, g.company, employee, request.form
    )
    if errors:
        return _employee_form_page(
            employee=_employee_or_404(employee_id), form=_submitted(), errors=errors, code=422
        )
    flash("Employee details were saved." if changed else "No changes to save.", "success")
    return redirect(url_for("directory.employee_detail", employee_id=employee_id))


def _after_status_change(employee_id):
    if request.form.get("return_to") == "list":
        return redirect(url_for("directory.employees"))
    return redirect(url_for("directory.employee_detail", employee_id=employee_id))


@bp.post("/employees/<uuid:employee_id>/activate")
@admin_only
def employee_activate(employee_id):
    employee = _employee_or_404(employee_id)
    reason = directory_service.set_employee_active(g.staff_user, g.company, employee, True)
    _flash_result(reason, "Employee was activated.")
    return _after_status_change(employee_id)


@bp.post("/employees/<uuid:employee_id>/deactivate")
@admin_only
def employee_deactivate(employee_id):
    employee = _employee_or_404(employee_id)
    reason = directory_service.set_employee_active(g.staff_user, g.company, employee, False)
    _flash_result(reason, "Employee was deactivated.")
    return _after_status_change(employee_id)
