"""Departments and employees: rules, pages, permissions, tenant isolation and database protection."""
import re
import uuid

import pytest
from sqlalchemy import exc, select

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import AuditLog, Department, Employee
from app.security.auth import start_session
from app.security.tenancy import platform_context, tenant_context
from tests.conftest import PASSWORD, login_platform, login_staff

BASE = "/c/acme/app"


# ---------------------------------------------------------------- helpers

@pytest.fixture()
def acme(seed, client):
    """Company 'acme' with a Company Admin signed in."""
    company = seed.company("acme", name="Acme Ltd")
    seed.staff(company, "admin@acme.test", "company_admin", name="Ada Admin")
    seed.staff(company, "desk@acme.test", "receptionist", name="Rita Reception")
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302
    return company


@pytest.fixture()
def two(seed, client, acme):
    """Acme (admin signed in) plus a second company with its own department and employee."""
    beta = seed.company("beta", name="Beta Ltd")
    seed.staff(beta, "admin@beta.test", "company_admin")
    beta_dept = seed.department(beta, "Beta Dept")
    beta_emp = seed.employee(beta, beta_dept, "Bea Beta", employee_code="B-1")
    return acme, beta, beta_dept, beta_emp


def audit_rows(seed, action):
    results = []
    for cid in seed._companies:
        results.extend(
            seed.read(
                lambda: list(
                    db.session.scalars(
                        select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.created_at)
                    )
                ),
                company_id=cid,
            )
        )
    return results


def rows(seed, model):
    results = []
    for cid in seed._companies:
        results.extend(
            seed.read(
                lambda: list(db.session.scalars(select(model).order_by(model.created_at))),
                company_id=cid,
            )
        )
    return results


def get(seed, model, record_id):
    return seed.read(lambda: db.session.get(model, record_id), company_id=seed._owners[record_id])


def page(response):
    return response.get_data(as_text=True)


def new_employee(client, **data):
    data.setdefault("full_name", "Nina New")
    return client.post(f"{BASE}/employees/new", data=data)


# ---------------------------------------------------------------- departments

def test_admin_creates_a_department_with_an_audit_entry(client, acme, seed):
    response = client.post(f"{BASE}/departments", data={"name": "  Human   Resources ", "description": "People team"})
    assert response.status_code == 302 and response.headers["Location"].endswith("/departments")
    (department,) = rows(seed, Department)
    assert (department.name, department.description, department.is_active) == ("Human Resources", "People team", True)
    assert department.company_id == acme
    (entry,) = audit_rows(seed, "department.created")
    assert entry.company_id == acme and entry.actor_audience == "staff" and entry.target_id == str(department.id)
    html = page(client.get(f"{BASE}/departments"))
    assert "Human Resources" in html and "was added" in html


def test_department_form_rejects_bad_input(client, acme, seed):
    for data in ({"name": ""}, {"name": "   "}, {"name": "x" * 101}, {"name": "ok", "description": "y" * 501}, {"name": "bad\x00name"}):
        assert client.post(f"{BASE}/departments", data=data).status_code == 422
    assert rows(seed, Department) == []


def test_department_names_are_unique_per_company_ignoring_case(client, acme, seed):
    client.post(f"{BASE}/departments", data={"name": "Sales"})
    response = client.post(f"{BASE}/departments", data={"name": "  sALES "})
    assert response.status_code == 422 and "already exists" in page(response)
    assert len(rows(seed, Department)) == 1
    other = seed.company("other")
    seed.department(other, "Sales")  # the same name in another company is fine
    assert len(rows(seed, Department)) == 2


def test_inactive_department_names_stay_reserved(client, acme, seed):
    dept = seed.department(acme, "Legacy", active=False)
    response = client.post(f"{BASE}/departments", data={"name": "legacy"})
    assert response.status_code == 422 and "Inactive names stay reserved" in page(response)
    other = seed.department(acme, "Other")
    response = client.post(f"{BASE}/departments/{other}", data={"name": "LEGACY"})
    assert response.status_code == 422 and "Inactive names stay reserved" in page(response)
    assert get(seed, Department, dept).name == "Legacy"


def test_admin_edits_a_department_and_it_is_audited(client, acme, seed):
    dept = seed.department(acme, "Sales")
    other = seed.department(acme, "Support")
    edit_html = page(client.get(f"{BASE}/departments?edit={dept}"))
    # Only the chosen row becomes editable inline; unrelated rows stay static and Cancel exits edit mode
    assert f'id="edit-dept-name-{dept}"' in edit_html
    assert f'id="edit-dept-name-{other}"' not in edit_html
    assert ">Save<" in edit_html and ">Cancel<" in edit_html
    cancel_html = page(client.get(f"{BASE}/departments"))
    assert f'id="edit-dept-name-{dept}"' not in cancel_html

    response = client.post(f"{BASE}/departments/{dept}", data={"name": "SALES", "description": "Revenue"})
    assert response.status_code == 302  # changing only the case of its own name is allowed
    saved = get(seed, Department, dept)
    assert (saved.name, saved.description) == ("SALES", "Revenue")
    (entry,) = audit_rows(seed, "department.updated")
    assert entry.detail == {"changed": ["name", "description"]}
    client.post(f"{BASE}/departments/{dept}", data={"name": "SALES", "description": "Revenue"})
    assert len(audit_rows(seed, "department.updated")) == 1  # nothing changed, nothing logged

    # Validation errors re-open inline editing for that row with 422
    bad_edit = client.post(f"{BASE}/departments/{dept}", data={"name": "   "})
    assert bad_edit.status_code == 422
    assert f'id="edit-dept-name-{dept}"' in page(bad_edit)


def test_department_can_be_deactivated_and_reactivated_with_audit(client, acme, seed):
    dept = seed.department(acme, "Sales")
    assert client.post(f"{BASE}/departments/{dept}/deactivate").status_code == 302
    assert get(seed, Department, dept).is_active is False
    assert client.post(f"{BASE}/departments/{dept}/activate").status_code == 302
    assert get(seed, Department, dept).is_active is True
    assert len(audit_rows(seed, "department.deactivated")) == 1
    assert len(audit_rows(seed, "department.activated")) == 1


def test_department_with_active_employees_cannot_be_deactivated(client, acme, seed):
    dept = seed.department(acme, "Sales")
    emp = seed.employee(acme, dept, "Sam Sales")
    response = client.post(f"{BASE}/departments/{dept}/deactivate", follow_redirects=True)
    assert "still has 1 active employee" in page(response)
    assert get(seed, Department, dept).is_active is True
    assert get(seed, Employee, emp).is_active is True  # nothing was deactivated for them
    assert audit_rows(seed, "department.deactivated") == []


def test_deactivating_a_department_never_touches_its_inactive_employees(client, acme, seed):
    dept = seed.department(acme, "Sales")
    emp = seed.employee(acme, dept, "Old Hand", active=False)
    assert client.post(f"{BASE}/departments/{dept}/deactivate").status_code == 302
    kept = get(seed, Employee, emp)
    assert kept.department_id == dept and kept.is_active is False


def test_department_counts_come_from_real_records(client, acme, seed):
    dept = seed.department(acme, "Sales")
    empty_dept = seed.department(acme, "Empty")
    seed.employee(acme, dept, "A")
    seed.employee(acme, dept, "B")
    seed.employee(acme, dept, "C", active=False)
    # Set a different manual_employee_count to prove the Department table uses real Employee counts
    client.post(f"{BASE}/employees/headcounts", data={f"headcount_{dept}": "99", f"headcount_{empty_dept}": "5"})

    html = page(client.get(f"{BASE}/departments"))
    assert '<th>Department</th><th class="num">Employees</th><th>Status</th><th>Actions</th>' in html
    assert "Active employees" not in html and "Total employees" not in html
    assert re.search(r'<td class="num">\s*2\s*of\s*0\s*needed\s*</td>', html)
    assert re.search(r'<td class="num">\s*0\s*of\s*0\s*needed\s*</td>', html)
    assert ">99<" not in html
    assert "data-confirm=\"Deactivate department Empty?" in html

    # Company Admin sidebar omits Staffing and Employees navigation links
    sidebar = html.split('<aside class="sidebar">', 1)[1].split("</aside>", 1)[0]
    assert f'href="{BASE}/departments"' in sidebar
    assert f'href="{BASE}/employees"' not in sidebar
    assert f'href="{BASE}/staffing"' not in sidebar

    # Clicking Employees from a department filters to only that department and shows empty state when 0
    sales_emp_html = page(client.get(f"{BASE}/employees?department={dept}"))
    assert "Sales employees" in sales_emp_html and "Back to departments" in sales_emp_html
    assert ">A<" in sales_emp_html and ">B<" in sales_emp_html
    empty_emp_html = page(client.get(f"{BASE}/employees?department={empty_dept}"))
    assert "Empty employees" in empty_emp_html and "No employees in Empty" in empty_emp_html


def test_department_search_and_status_filter(client, acme, seed):
    seed.department(acme, "Sales", description="Revenue team")
    seed.department(acme, "Finance")
    seed.department(acme, "Archive", active=False)
    assert "Finance" not in page(client.get(f"{BASE}/departments?q=sal"))
    assert "Sales" in page(client.get(f"{BASE}/departments?q=REVENUE"))
    inactive = page(client.get(f"{BASE}/departments?status=inactive"))
    assert "Archive" in inactive and "Sales" not in inactive
    active = page(client.get(f"{BASE}/departments?status=active"))
    assert "Archive" not in active and "Finance" in active
    assert "No departments match" in page(client.get(f"{BASE}/departments?q=%25"))  # % is not a wildcard


# ---------------------------------------------------------------- employees

def test_admin_creates_an_employee_and_lands_on_the_detail_page(client, acme, seed):
    dept = seed.department(acme, "Sales")
    response = new_employee(
        client, full_name="  Nina   New ", employee_code="E-100", job_title="Manager",
        department_id=str(dept), work_email="Nina@Acme.TEST", work_phone="+91 484 555 0100",
    )
    assert response.status_code == 302
    (emp,) = rows(seed, Employee)
    assert response.headers["Location"].endswith(f"/employees/{emp.id}")
    assert (emp.full_name, emp.employee_code, emp.job_title, emp.work_email, emp.work_phone, emp.is_active) == (
        "Nina New", "E-100", "Manager", "nina@acme.test", "+91 484 555 0100", True,
    )
    assert emp.company_id == acme and emp.department_id == dept
    (entry,) = audit_rows(seed, "employee.created")
    assert entry.target_id == str(emp.id) and entry.company_id == acme
    assert "nina@acme.test" not in str(entry.detail)  # personal details stay out of the audit log


def test_optional_fields_may_be_blank_and_ids_may_be_missing_on_many_employees(client, acme, seed):
    dept = seed.department(acme, "Sales")
    for name in ("One", "Two", "Three"):
        assert new_employee(client, full_name=name, department_id=str(dept), employee_code="  ").status_code == 302
    employees = rows(seed, Employee)
    assert len(employees) == 3
    assert all(e.employee_code is None and e.job_title is None and e.work_email is None for e in employees)


def test_employee_form_validation(client, acme, seed):
    dept = str(seed.department(acme, "Sales"))
    bad = [
        {"full_name": "", "department_id": dept},
        {"full_name": "x" * 121, "department_id": dept},
        {"full_name": "Ok", "department_id": ""},
        {"full_name": "Ok", "department_id": "not-a-uuid"},
        {"full_name": "Ok", "department_id": dept, "work_email": "nope"},
        {"full_name": "Ok", "department_id": dept, "work_phone": "abc"},
        {"full_name": "Ok", "department_id": dept, "work_phone": "12"},
        {"full_name": "Ok", "department_id": dept, "employee_code": "z" * 51},
        {"full_name": "Ok\x00", "department_id": dept},
    ]
    for data in bad:
        assert new_employee(client, **data).status_code == 422, data
    assert rows(seed, Employee) == []
    keeps_input = page(new_employee(client, full_name="Keep Me", department_id=dept, work_email="nope"))
    assert 'value="Keep Me"' in keeps_input and "Enter a valid work email" in keeps_input


def test_employee_id_is_unique_per_company_ignoring_case(client, acme, seed):
    dept = str(seed.department(acme, "Sales"))
    assert new_employee(client, full_name="A", employee_code="EMP-1", department_id=dept).status_code == 302
    response = new_employee(client, full_name="B", employee_code="emp-1", department_id=dept)
    assert response.status_code == 422 and "already has this Employee ID" in page(response)
    assert len(rows(seed, Employee)) == 1
    other = seed.company("other")
    seed.employee(other, seed.department(other, "Ops"), "C", employee_code="EMP-1")  # other company: fine


def test_employee_must_join_an_active_department_of_their_own_company(client, two, seed):
    acme, _, beta_dept, _ = two
    inactive = seed.department(acme, "Closed", active=False)
    for department_id, message in (
        (inactive, "Choose an active department"),
        (beta_dept, "Choose a department from the list"),  # another company's department
        (uuid.uuid4(), "Choose a department from the list"),
    ):
        response = new_employee(client, full_name="Nope", department_id=str(department_id))
        assert response.status_code == 422 and message in page(response)
    assert [e.full_name for e in rows(seed, Employee)] == ["Bea Beta"]


def test_employee_edit_changes_details_and_department_with_audit(client, acme, seed):
    sales, finance = seed.department(acme, "Sales"), seed.department(acme, "Finance")
    emp = seed.employee(acme, sales, "Sam Sales", employee_code="S-1")
    form = client.get(f"{BASE}/employees/{emp}/edit")
    assert form.status_code == 200 and 'name="full_name"' in page(form)
    response = client.post(
        f"{BASE}/employees/{emp}/edit",
        data={"full_name": "Samuel Sales", "employee_code": "S-1", "job_title": "Lead",
              "department_id": str(finance), "work_email": "", "work_phone": ""},
    )
    assert response.status_code == 302 and response.headers["Location"].endswith(f"/employees/{emp}")
    saved = get(seed, Employee, emp)
    assert (saved.full_name, saved.job_title, saved.department_id, saved.is_active) == ("Samuel Sales", "Lead", finance, True)
    (entry,) = audit_rows(seed, "employee.updated")
    assert set(entry.detail["changed"]) == {"full_name", "job_title", "department"}
    assert entry.detail["from_department_id"] == str(sales) and entry.detail["to_department_id"] == str(finance)


def test_employee_edit_cannot_change_status_or_company(client, acme, seed):
    dept = seed.department(acme, "Sales")
    emp = seed.employee(acme, dept, "Sam")
    client.post(f"{BASE}/employees/{emp}/edit", data={"full_name": "Sam", "department_id": str(dept),
                                                        "is_active": "", "company_id": str(uuid.uuid4())})
    saved = get(seed, Employee, emp)
    assert saved.is_active is True and saved.company_id == acme
    assert audit_rows(seed, "employee.updated") == []  # nothing changed


def test_employee_edit_cannot_move_to_an_inactive_department(client, acme, seed):
    sales, closed = seed.department(acme, "Sales"), seed.department(acme, "Closed", active=False)
    emp = seed.employee(acme, sales, "Sam")
    response = client.post(f"{BASE}/employees/{emp}/edit", data={"full_name": "Sam", "department_id": str(closed)})
    assert response.status_code == 422 and "Choose an active department" in page(response)
    assert get(seed, Employee, emp).department_id == sales


def test_inactive_employee_in_an_inactive_department_stays_visible_and_editable(client, acme, seed):
    dept = seed.department(acme, "Sales")
    emp = seed.employee(acme, dept, "Old Hand", active=False, job_title="Clerk")
    seed.set_active(Department, dept, False)  # the department closes later
    detail = client.get(f"{BASE}/employees/{emp}")
    assert detail.status_code == 200 and "Old Hand" in page(detail) and "department is inactive" in page(detail)
    edit = client.get(f"{BASE}/employees/{emp}/edit")
    assert edit.status_code == 200 and "Sales (inactive)" in page(edit)
    assert "(inactive)" in page(client.get(f"{BASE}/employees"))
    response = client.post(f"{BASE}/employees/{emp}/edit",
                           data={"full_name": "Old Hand", "job_title": "Senior Clerk", "department_id": str(dept)})
    assert response.status_code == 302  # other details can be edited
    saved = get(seed, Employee, emp)
    assert (saved.job_title, saved.department_id, saved.is_active) == ("Senior Clerk", dept, False)
    other_closed = seed.department(acme, "Also closed", active=False)
    response = client.post(f"{BASE}/employees/{emp}/edit", data={"full_name": "Old Hand", "department_id": str(other_closed)})
    assert response.status_code == 422  # but moving needs an active department


def test_employee_status_changes_follow_the_department_rule(client, acme, seed):
    dept = seed.department(acme, "Sales")
    emp = seed.employee(acme, dept, "Sam")
    assert client.post(f"{BASE}/employees/{emp}/deactivate").status_code == 302
    assert get(seed, Employee, emp).is_active is False
    seed.set_active(Department, dept, False)
    blocked = client.post(f"{BASE}/employees/{emp}/activate", follow_redirects=True)
    assert "is inactive" in page(blocked) and get(seed, Employee, emp).is_active is False
    seed.set_active(Department, dept, True)
    assert client.post(f"{BASE}/employees/{emp}/activate").status_code == 302
    assert get(seed, Employee, emp).is_active is True
    assert len(audit_rows(seed, "employee.deactivated")) == 1 and len(audit_rows(seed, "employee.activated")) == 1


def test_status_buttons_return_to_the_page_they_came_from(client, acme, seed):
    emp = seed.employee(acme, seed.department(acme, "Sales"), "Sam")
    from_list = client.post(f"{BASE}/employees/{emp}/deactivate", data={"return_to": "list"})
    assert from_list.headers["Location"].endswith("/employees")
    from_detail = client.post(f"{BASE}/employees/{emp}/activate")
    assert from_detail.headers["Location"].endswith(f"/employees/{emp}")


def test_detail_page_shows_the_whole_record_and_is_not_the_edit_form(client, acme, seed):
    dept = seed.department(acme, "Sales")
    emp = seed.employee(acme, dept, "Sam Sales", employee_code="S-1", job_title="Lead",
                        work_email="sam@acme.test", work_phone="+91 99999 11111")
    html = page(client.get(f"{BASE}/employees/{emp}"))
    for text in ("Sam Sales", "S-1", "Lead", "Sales", "sam@acme.test", "+91 99999 11111", "Active", "Added"):
        assert text in html
    assert f"/employees/{emp}/edit" in html and f"/employees/{emp}/deactivate" in html
    assert 'name="full_name"' not in html  # the detail page is not the form
    seed.set_active(Employee, emp, False)
    assert f"/employees/{emp}/activate" in page(client.get(f"{BASE}/employees/{emp}"))


def test_employee_list_search_filters_and_combinations(client, acme, seed):
    sales, finance = seed.department(acme, "Sales"), seed.department(acme, "Finance")
    seed.employee(acme, sales, "Alice Anders", employee_code="A-1", job_title="Engineer", work_email="alice@acme.test")
    seed.employee(acme, sales, "Bob Brown", employee_code="B-2", job_title="Designer", active=False)
    seed.employee(acme, finance, "Carol Chen", employee_code="C-3", job_title="Accountant")

    def names(query):
        html = page(client.get(f"{BASE}/employees?{query}"))
        return {n for n in ("Alice Anders", "Bob Brown", "Carol Chen") if n in html}

    assert names("") == {"Alice Anders", "Bob Brown", "Carol Chen"}
    assert names("q=alice") == {"Alice Anders"}
    assert names("q=b-2") == {"Bob Brown"}  # Employee ID, any case
    assert names("q=account") == {"Carol Chen"}  # job title
    assert names("q=alice@acme") == {"Alice Anders"}  # work email
    assert names(f"department={sales}") == {"Alice Anders", "Bob Brown"}
    assert names("status=inactive") == {"Bob Brown"}
    assert names("status=active") == {"Alice Anders", "Carol Chen"}
    assert names(f"department={sales}&status=active") == {"Alice Anders"}
    assert names("department=not-a-uuid") == {"Alice Anders", "Bob Brown", "Carol Chen"}
    assert names("q=%25") == set() and "No employees match" in page(client.get(f"{BASE}/employees?q=%25"))
    assert names("q=_") == set()  # underscore is not a wildcard either


def test_employee_list_pages_and_escapes_html(client, acme, seed):
    dept = seed.department(acme, "Sales")
    for number in range(1, 31):
        seed.employee(acme, dept, f"Person {number:02d}")
    first = page(client.get(f"{BASE}/employees"))
    assert "Person 25" in first and "Person 26" not in first and "page 1 of 2" in first
    second = page(client.get(f"{BASE}/employees?page=2"))
    assert "Person 26" in second and "Person 30" in second and "Person 25" not in second
    assert "page 2 of 2" in page(client.get(f"{BASE}/employees?page=99"))  # out of range is clamped
    seed.employee(acme, dept, "<script>alert(1)</script>")
    html = page(client.get(f"{BASE}/employees?q=script"))
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html


def test_employees_and_departments_cannot_be_deleted_through_the_website(client, acme, seed):
    dept = seed.department(acme, "Sales")
    emp = seed.employee(acme, dept, "Sam")
    for path in (f"{BASE}/employees/{emp}", f"{BASE}/departments/{dept}"):
        assert client.delete(path).status_code == 405
    for path in (f"{BASE}/employees/{emp}/delete", f"{BASE}/departments/{dept}/delete"):
        assert client.post(path).status_code == 404
    assert get(seed, Employee, emp) is not None and get(seed, Department, dept) is not None


def test_company_admin_menu_lists_the_directory_pages(client, acme):
    html = page(client.get(f"{BASE}/overview"))
    assert f'href="{BASE}/departments"' in html and f'href="{BASE}/employees"' in html


# ---------------------------------------------------------------- who may use the pages

def all_routes(dept, emp):
    return [
        ("get", f"{BASE}/departments"), ("post", f"{BASE}/departments"),
        ("get", f"{BASE}/departments?edit={dept}"), ("post", f"{BASE}/departments/{dept}"),
        ("post", f"{BASE}/departments/{dept}/activate"), ("post", f"{BASE}/departments/{dept}/deactivate"),
        ("get", f"{BASE}/employees"), ("post", f"{BASE}/employees/headcounts"), ("post", f"{BASE}/employees/staffing"),
        ("get", f"{BASE}/employees/new"), ("post", f"{BASE}/employees/new"),
        ("get", f"{BASE}/employees/{emp}"), ("get", f"{BASE}/employees/{emp}/edit"),
        ("post", f"{BASE}/employees/{emp}/edit"),
        ("post", f"{BASE}/employees/{emp}/activate"), ("post", f"{BASE}/employees/{emp}/deactivate"),
    ]


@pytest.fixture()
def records(seed):
    company = seed.company("acme", name="Acme Ltd")
    seed.staff(company, "admin@acme.test", "company_admin")
    seed.staff(company, "desk@acme.test", "receptionist")
    dept = seed.department(company, "Sales")
    return company, dept, seed.employee(company, dept, "Sam")


def test_receptionist_gets_403_everywhere_and_changes_nothing(client, records, seed):
    _, dept, emp = records
    assert login_staff(client, "acme", "desk@acme.test").status_code == 302
    for method, path in all_routes(dept, emp):
        data = {"name": "Hacked", "full_name": "Hacked", "department_id": str(dept)} if method == "post" else None
        assert getattr(client, method)(path, data=data).status_code == 403, (method, path)
    assert [d.name for d in rows(seed, Department)] == ["Sales"]
    assert [e.full_name for e in rows(seed, Employee)] == ["Sam"]
    assert get(seed, Department, dept).is_active and get(seed, Employee, emp).is_active
    assert len(audit_rows(seed, "auth.forbidden")) == len(all_routes(dept, emp))


def test_signed_out_people_go_to_the_company_sign_in(client, records):
    _, dept, emp = records
    for method, path in all_routes(dept, emp):
        response = getattr(client, method)(path)
        assert response.status_code == 302 and response.headers["Location"].endswith("/c/acme/login"), (method, path)


def test_platform_manager_session_cannot_use_company_directory_pages(client, records, seed, app):
    _, dept, emp = records
    manager = seed.manager()
    assert login_platform(client).status_code == 302
    with app.app_context(), platform_context():
        token = start_session("platform", manager)
        db.session.commit()
    client.set_cookie("hostly_staff", token, path="/c")  # even a platform token in the staff cookie
    for method, path in all_routes(dept, emp):
        response = getattr(client, method)(path)
        assert response.status_code == 302 and response.headers["Location"].endswith("/c/acme/login"), (method, path)


def test_visitor_session_is_treated_as_signed_out(client, records, app):
    company, dept, emp = records
    with app.app_context(), platform_context():
        token = start_session("visitor", uuid.uuid4(), company)
        db.session.commit()
    client.set_cookie("hostly_visitor", token, path="/c")
    client.set_cookie("hostly_staff", token, path="/c")
    for method, path in all_routes(dept, emp):
        response = getattr(client, method)(path)
        assert response.status_code == 302 and response.headers["Location"].endswith("/c/acme/login"), (method, path)


# ---------------------------------------------------------------- tenant isolation (website)

def test_admin_of_one_company_is_refused_another_companys_directory(client, two, seed):
    _, beta, _, beta_emp = two
    for method, path in (("get", "/c/beta/app/departments"), ("get", "/c/beta/app/employees"),
                         ("get", f"/c/beta/app/employees/{beta_emp}"), ("post", "/c/beta/app/departments")):
        assert getattr(client, method)(path, data={"name": "X"}).status_code == 403
    assert len(audit_rows(seed, "auth.cross_tenant_denied")) == 4
    assert [d.name for d in rows(seed, Department) if d.company_id == beta] == ["Beta Dept"]


def test_another_companys_ids_are_not_found_through_your_own_company(client, two, seed):
    _, _, beta_dept, beta_emp = two
    for method, path in (
        ("get", f"{BASE}/employees/{beta_emp}"), ("get", f"{BASE}/employees/{beta_emp}/edit"),
        ("post", f"{BASE}/employees/{beta_emp}/edit"), ("post", f"{BASE}/employees/{beta_emp}/deactivate"),
        ("post", f"{BASE}/employees/{beta_emp}/activate"), ("get", f"{BASE}/departments?edit={beta_dept}"),
        ("post", f"{BASE}/departments/{beta_dept}"), ("post", f"{BASE}/departments/{beta_dept}/deactivate"),
        ("post", f"{BASE}/departments/{beta_dept}/activate"),
    ):
        response = getattr(client, method)(path, data={"name": "Hijack", "full_name": "Hijack", "department_id": str(beta_dept)})
        assert response.status_code == 404, (method, path)
    assert get(seed, Department, beta_dept).name == "Beta Dept" and get(seed, Department, beta_dept).is_active
    assert get(seed, Employee, beta_emp).full_name == "Bea Beta" and get(seed, Employee, beta_emp).is_active


def test_lists_and_counts_never_include_another_company(client, two, seed):
    _, _, beta_dept, _ = two
    assert "Beta Dept" not in page(client.get(f"{BASE}/departments"))
    assert "Bea Beta" not in page(client.get(f"{BASE}/employees"))
    assert "Bea Beta" not in page(client.get(f"{BASE}/employees?department={beta_dept}"))


def test_company_id_in_a_form_is_ignored(client, two, seed):
    acme_id, beta, _, _ = two
    client.post(f"{BASE}/departments", data={"name": "Sneaky", "company_id": str(beta)})
    (sneaky,) = [d for d in rows(seed, Department) if d.name == "Sneaky"]
    assert sneaky.company_id == acme_id
    new_employee(client, full_name="Sneaky Sam", department_id=str(sneaky.id), company_id=str(beta))
    (employee,) = [e for e in rows(seed, Employee) if e.full_name == "Sneaky Sam"]
    assert employee.company_id == acme_id


def test_posting_without_a_csrf_token_is_refused(monkeypatch, seed, _schema):
    monkeypatch.setattr(TestingConfig, "WTF_CSRF_ENABLED", True)
    company = seed.company("acme")
    seed.staff(company, "admin@acme.test", "company_admin")
    dept = seed.department(company, "Sales")
    emp = seed.employee(company, dept, "Sam")
    client = create_app("testing").test_client()
    token = lambda html: re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    login = client.get("/c/acme/login")
    signed_in = client.post("/c/acme/login", data={"email": "admin@acme.test", "password": PASSWORD,
                                                    "csrf_token": token(page(login))})
    assert signed_in.status_code == 302
    for path, data in (
        (f"{BASE}/departments", {"name": "Evil"}), (f"{BASE}/departments/{dept}", {"name": "Evil"}),
        (f"{BASE}/departments/{dept}/deactivate", {}), (f"{BASE}/employees/new", {"full_name": "Evil", "department_id": str(dept)}),
        (f"{BASE}/employees/{emp}/edit", {"full_name": "Evil", "department_id": str(dept)}),
        (f"{BASE}/employees/{emp}/deactivate", {}),
    ):
        assert client.post(path, data=data).status_code == 400, path
    assert [d.name for d in rows(seed, Department)] == ["Sales"] and rows(seed, Employee)[0].is_active
    ok = client.post(f"{BASE}/departments", data={"name": "Fine", "csrf_token": token(page(client.get(f"{BASE}/departments")))})
    assert ok.status_code == 302 and len(rows(seed, Department)) == 2


# ---------------------------------------------------------------- inside the database

def test_both_tables_have_row_level_security_enabled_and_forced(app, _schema):
    with app.app_context():
        flags = db.session.execute(db.text(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE relname IN ('departments', 'employees') ORDER BY relname")).all()
    assert [tuple(f) for f in flags] == [("departments", True, True), ("employees", True, True)]


def test_each_company_only_sees_its_own_directory_rows(app, seed):
    a, b = seed.company("acme-a"), seed.company("acme-b")
    seed.employee(a, seed.department(a, "A Dept"), "A Person")
    seed.employee(b, seed.department(b, "B Dept"), "B Person")
    with app.app_context():
        with tenant_context(a):
            assert [d.name for d in db.session.scalars(select(Department))] == ["A Dept"]
            assert [e.full_name for e in db.session.scalars(select(Employee))] == ["A Person"]  # no WHERE needed
        with tenant_context(b):
            assert [e.full_name for e in db.session.scalars(select(Employee))] == ["B Person"]
        assert db.session.scalars(select(Department)).all() == []  # no context, no rows
        assert db.session.scalars(select(Employee)).all() == []
    with app.app_context(), platform_context():
        assert db.session.scalars(select(Department)).all() == []
        assert db.session.scalars(select(Employee)).all() == []


def test_cannot_write_or_move_directory_rows_for_another_company(app, seed):
    a, b = seed.company("acme-a"), seed.company("acme-b")
    seed.department(a, "A Dept")
    with app.app_context(), tenant_context(a):
        db.session.add(Department(company_id=b, name="Spy"))
        with pytest.raises(exc.DBAPIError, match="row-level security"):
            db.session.flush()
        db.session.rollback()
        with pytest.raises(exc.DBAPIError, match="row-level security"):
            db.session.execute(db.text("UPDATE departments SET company_id = :b"), {"b": b})
        db.session.rollback()


def test_an_employee_cannot_point_at_another_companys_department(seed):
    a, b = seed.company("acme-a"), seed.company("acme-b")
    seed.department(a, "A Dept")
    b_dept = seed.department(b, "B Dept")
    with pytest.raises(exc.IntegrityError, match="fk_employees_department"):
        seed.employee(a, b_dept, "Cross", active=False)  # the composite foreign key
    with pytest.raises(exc.DBAPIError, match="active department"):
        seed.employee(a, b_dept, "Cross")  # an active one is stopped even earlier, by the rule trigger


def test_database_enforces_unique_names_and_ids_and_non_blank_values(seed):
    a, b = seed.company("acme-a"), seed.company("acme-b")
    dept = seed.department(a, "Sales")
    with pytest.raises(exc.IntegrityError, match="uq_departments_company_name"):
        seed.department(a, "SALES")
    seed.department(b, "Sales")
    with pytest.raises(exc.IntegrityError, match="ck_departments_name_not_blank"):
        seed.department(a, "   ")
    seed.employee(a, dept, "One", employee_code="E-1")
    seed.employee(a, dept, "No id 1")
    seed.employee(a, dept, "No id 2")  # missing IDs never collide
    with pytest.raises(exc.IntegrityError, match="uq_employees_company_employee_code"):
        seed.employee(a, dept, "Two", employee_code="e-1")
    with pytest.raises(exc.IntegrityError, match="ck_employees_employee_code_not_blank"):
        seed.employee(a, dept, "Three", employee_code=" ")
    with pytest.raises(exc.IntegrityError, match="ck_employees_full_name_not_blank"):
        seed.employee(a, dept, "  ")


def test_database_enforces_the_active_department_rules_too(app, seed):
    a = seed.company("acme-a")
    dept = seed.department(a, "Sales")
    closed = seed.department(a, "Closed", active=False)
    emp = seed.employee(a, dept, "Sam")
    with pytest.raises(exc.DBAPIError, match="active department"):
        seed.employee(a, closed, "Late joiner")
    seed.employee(a, closed, "Kept record", active=False)  # inactive history is allowed
    with pytest.raises(exc.DBAPIError, match="cannot be made inactive"):
        seed.set_active(Department, dept, False)
    seed.set_active(Employee, emp, False)
    seed.set_active(Department, dept, False)
    with pytest.raises(exc.DBAPIError, match="active department"):
        seed.set_active(Employee, emp, True)


def test_directory_records_cannot_be_deleted(app, seed):
    a = seed.company("acme-a")
    dept = seed.department(a, "Sales")
    seed.employee(a, dept, "Sam")
    for table in ("employees", "departments"):
        with app.app_context(), tenant_context(a):
            with pytest.raises(exc.DBAPIError, match="cannot be deleted"):
                db.session.execute(db.text(f"DELETE FROM {table}"))
            db.session.rollback()
        with app.app_context(), platform_context():
            # D2: directory rows are invisible to platform context, so DELETE touches zero rows.
            assert db.session.execute(db.text(f"DELETE FROM {table}")).rowcount == 0
            db.session.rollback()
    with app.app_context():
        assert db.session.execute(db.text("DELETE FROM employees")).rowcount == 0  # no context: rows are invisible
        db.session.rollback()
    assert len(rows(seed, Employee)) == 1 and len(rows(seed, Department)) == 1


def test_employees_page_staffing_and_active_employee_stats(client, two, seed):
    acme_id, _beta_id, beta_dept, _ = two
    sales = seed.department(acme_id, "Sales")
    support = seed.department(acme_id, "Support")
    seed.employee(acme_id, sales, "Alice Active", active=True)
    seed.employee(acme_id, sales, "Bob Inactive", active=False)
    seed.employee(acme_id, support, "Cara Active", active=True)

    # Summary shows real active employee directory records (2) grouped cleanly by real counts (no manual counter clutter)
    html = page(client.get(f"{BASE}/employees"))
    assert 'Active employee records: <strong class="num">2</strong>' in html
    assert "Department staffing requirements" not in html
    assert "Total reported department headcount" not in html
    assert "Department employee counts" not in html
    assert "Employees needed" not in html
    assert "Save staffing" not in html
    assert 'role="search"' not in html
    assert 'id="employee-search-hint"' not in html
    assert "Employees by department" in html
    assert "Sales" in html and "Support" in html

    # Add employee CTA is upgraded and still points directly to /employees/new
    assert 'class="btn btn-primary btn-add-employee"' in html
    assert f'href="{BASE}/employees/new"' in html
    assert "Add employee" in html

    # Reject invalid headcount values (including Unicode digits / negatives / >10,000 / empty) without DB change
    for bad_val in ("-1", "10001", "abc", "1.5", "+2", "²", ""):
        bad = client.post(
            f"{BASE}/employees/headcounts",
            data={f"headcount_{sales}": bad_val, f"headcount_{support}": "3"},
        )
        assert bad.status_code == 422
    assert get(seed, Department, sales).manual_employee_count == 0

    # Save boundary values (0 and 10000), update later, ignore cross-tenant fields, and leave employees/needed untouched
    saved = client.post(
        f"{BASE}/employees/headcounts",
        data={f"headcount_{sales}": "10000", f"headcount_{support}": "0", f"headcount_{beta_dept}": "99"},
    )
    assert saved.status_code == 302
    assert get(seed, Department, sales).manual_employee_count == 10000
    assert get(seed, Department, support).manual_employee_count == 0
    assert get(seed, Department, sales).employees_needed is None
    assert get(seed, Department, beta_dept).manual_employee_count == 0
    assert client.post("/c/beta/app/employees/headcounts", data={f"headcount_{beta_dept}": "4"}).status_code == 403

    # Per-row Save updates one department cleanly without creating/deleting Employee records
    row_saved = client.post(
        f"{BASE}/employees/headcounts",
        data={f"headcount_{sales}": "5", f"headcount_{support}": "bad", "save_department": str(sales)},
    )
    assert row_saved.status_code == 302
    assert get(seed, Department, sales).manual_employee_count == 5
    assert len(rows(seed, Employee)) == 4  # 3 in acme + 1 in beta; no fake Employee rows created

    # Refresh preserves real active employee record count (2) without mixing in manual_employee_count (5)
    reloaded = page(client.get(f"{BASE}/employees"))
    assert 'Active employee records: <strong class="num">2</strong>' in reloaded
    assert "Total reported department headcount" not in reloaded
    assert len(audit_rows(seed, "company.department_headcount_updated")) == 2

    # Company Admin overview displays real Employee record counts without mixing in manual_employee_count
    overview_html = page(client.get(f"{BASE}/overview"))
    assert "3 employee directory records" in overview_html
    assert "2 active" in overview_html
    assert "reported headcount" not in overview_html
    assert f'href="{BASE}/employees"' in overview_html

    # Company Knowledge explanatory text includes guidance categories while preserving admin-only protections
    know_html = page(client.get(f"{BASE}/knowledge"))
    for phrase in (
        "office location",
        "office working hours",
        "department information",
        "visitor check-in instructions",
        "required documents",
        "interview preparation",
    ):
        assert phrase in know_html.lower()

    # Employee table records and View/Edit/Activate/Deactivate actions remain intact
    for text in ("Alice Active", "Bob Inactive", "Cara Active", "View", "Edit", "Deactivate", "Activate"):
        assert text in reloaded


def test_employee_number_is_editable_and_validated_without_duplication(client, app, acme, seed):
    sales = seed.department(acme, "Sales")
    emp1 = seed.employee(acme, sales, "Hired Employee", employee_code="EMP-9001")
    seed.employee(acme, sales, "Other Employee", employee_code="EMP-9002")

    # Valid edit updates existing row without creating duplicates and records audit entry
    res = client.post(
        f"{BASE}/employees/{emp1}/edit",
        data={
            "full_name": "Hired Employee",
            "employee_code": "EMP-CUSTOM-01",
            "job_title": "",
            "department_id": str(sales),
            "work_email": "",
            "work_phone": "",
        },
    )
    assert res.status_code == 302
    assert len(rows(seed, Employee)) == 2
    saved = get(seed, Employee, emp1)
    assert saved.employee_code == "EMP-CUSTOM-01" and saved.department_id == sales and saved.is_active is True
    assert "EMP-CUSTOM-01" in page(client.get(f"{BASE}/employees/{emp1}"))
    assert any("employee_code" in (e.detail.get("changed") or []) for e in audit_rows(seed, "employee.updated"))

    # Duplicate (case-insensitive) and invalid lengths are rejected with 422
    dup = client.post(
        f"{BASE}/employees/{emp1}/edit",
        data={"full_name": "Hired Employee", "employee_code": "emp-9002", "department_id": str(sales)},
    )
    assert dup.status_code == 422 and "already has this Employee ID" in page(dup)
    assert get(seed, Employee, emp1).employee_code == "EMP-CUSTOM-01"

    too_long = client.post(
        f"{BASE}/employees/{emp1}/edit",
        data={"full_name": "Hired Employee", "employee_code": "X" * 51, "department_id": str(sales)},
    )
    assert too_long.status_code == 422
    assert get(seed, Employee, emp1).employee_code == "EMP-CUSTOM-01"

    # Receptionist (403) and cross-company admin (404) cannot edit employee numbers
    seed.staff(acme, None, "receptionist", name="Rec Only", login_id="recdesk")
    rec_c = app.test_client()
    login_staff(rec_c, "acme", login_id="recdesk", login_role="receptionist")
    assert rec_c.post(
        f"{BASE}/employees/{emp1}/edit",
        data={"full_name": "Hired Employee", "employee_code": "EMP-HACK", "department_id": str(sales)},
    ).status_code == 403

    other_co = seed.company("beta-ed")
    seed.staff(other_co, "admin@betaed.test", "company_admin", name="Beta Admin")
    beta_c = app.test_client()
    login_staff(beta_c, "beta-ed", "admin@betaed.test")
    assert beta_c.post(
        f"/c/beta-ed/app/employees/{emp1}/edit",
        data={"full_name": "Hired Employee", "employee_code": "EMP-HACK", "department_id": str(sales)},
    ).status_code == 404


def test_truncate_still_works_for_test_cleanup_and_controlled_maintenance(app, seed):
    a = seed.company("acme-a")
    seed.employee(a, seed.department(a, "Sales"), "Sam")
    with app.app_context(), platform_context():
        db.session.execute(
            db.text(
                "TRUNCATE assistant_action_confirmations, job_application_updates, "
                "job_application_files, job_applications, job_vacancies, visits, "
                "appointment_history, appointments, employees, departments"
            )
        )
        db.session.commit()
    assert rows(seed, Employee) == [] and rows(seed, Department) == []