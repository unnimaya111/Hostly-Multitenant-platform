from datetime import date, time

from sqlalchemy import select

from app.extensions import db
from app.models import AuditLog, Company, CompanyHoliday, CompanyHour, Department
from tests.conftest import login_staff

BASE = "/c/acme/app"


def _hours_payload(**overrides):
    data = {
        "timezone": "Asia/Kolkata",
        "slot_duration_minutes": "30",
        "pending_expiry_hours": "48",
    }
    for day in range(5):
        data[f"day_{day}_open"] = "on"
        data[f"day_{day}_start"] = "09:00"
        data[f"day_{day}_end"] = "17:00"
    for day in (5, 6):
        data[f"day_{day}_start"] = "09:00"
        data[f"day_{day}_end"] = "17:00"
    data.update(overrides)
    return data


def test_company_admin_configures_hours_capacity_and_holidays(client, seed):
    acme_id = seed.company("acme", name="Acme Corp")
    seed.staff(acme_id, "admin@acme.test", "company_admin")
    sales = seed.department(acme_id, "Sales")
    support = seed.department(acme_id, "Support")
    beta_id = seed.company("beta", name="Beta Corp")
    beta_dept = seed.department(beta_id, "Legal")

    login_staff(client, "acme", "admin@acme.test")

    overview_html = client.get(f"{BASE}/overview").get_data(as_text=True)
    assert '<div class="scope-row"><span>Hours, availability &amp; holidays</span><span class="chip chip-approved">Available</span></div>' in overview_html or '<div class="scope-row"><span>Hours, availability & holidays</span><span class="chip chip-approved">Available</span></div>' in overview_html

    # GET renders weekly schedule, tzdata option, and D5 department capacity
    get_res = client.get(f"{BASE}/hours")
    assert get_res.status_code == 200
    body = get_res.get_data(as_text=True)
    assert "Hours, capacity &amp; holidays" in body
    assert "Asia/Kolkata" in body
    assert "Department slot capacity (D5)" in body
    assert f'name="cap_{sales}"' in body

    # Validation errors return 422 without modifying database
    bad_tz = client.post(f"{BASE}/hours", data=_hours_payload(timezone="Mars/Olympus_Mons", **{f"cap_{sales}": "2", f"cap_{support}": "1"}))
    assert bad_tz.status_code == 422
    assert "Select a valid IANA timezone." in bad_tz.get_data(as_text=True)

    bad_window = client.post(
        f"{BASE}/hours",
        data=_hours_payload(day_0_start="17:00", day_0_end="09:00", **{f"cap_{sales}": "2", f"cap_{support}": "1"}),
    )
    assert bad_window.status_code == 422
    assert "Closing time must be after opening time for Monday." in bad_window.get_data(as_text=True)

    bad_expiry = client.post(
        f"{BASE}/hours",
        data=_hours_payload(pending_expiry_hours="500", **{f"cap_{sales}": "2", f"cap_{support}": "1"}),
    )
    assert bad_expiry.status_code == 422

    bad_cap = client.post(
        f"{BASE}/hours",
        data=_hours_payload(**{f"cap_{sales}": "0", f"cap_{support}": "1"}),
    )
    assert bad_cap.status_code == 422

    # Valid save updates Company settings, 7 CompanyHour rows, and own Department.slot_capacity only
    saved = client.post(
        f"{BASE}/hours",
        data=_hours_payload(
            timezone="Asia/Kolkata",
            slot_duration_minutes="45",
            pending_expiry_hours="72",
            **{f"cap_{sales}": "4", f"cap_{support}": "2", f"cap_{beta_dept}": "50"},
        ),
    )
    assert saved.status_code == 302

    company = seed.read(lambda: db.session.get(Company, acme_id))
    assert company.timezone == "Asia/Kolkata"
    assert company.slot_duration_minutes == 45
    assert company.pending_expiry_hours == 72

    hours = seed.read(
        lambda: db.session.scalars(select(CompanyHour).order_by(CompanyHour.day_of_week)).all(),
        company_id=acme_id,
    )
    assert len(hours) == 7
    assert hours[0].is_open is True and hours[0].open_time == time(9, 0) and hours[0].close_time == time(17, 0)
    assert hours[5].is_open is False

    assert seed.read(lambda: db.session.get(Department, sales), company_id=acme_id).slot_capacity == 4
    assert seed.read(lambda: db.session.get(Department, support), company_id=acme_id).slot_capacity == 2
    assert seed.read(lambda: db.session.get(Department, beta_dept), company_id=beta_id).slot_capacity == 1

    # Add, deduplicate, and delete holidays
    add_res = client.post(f"{BASE}/hours/holidays", data={"holiday_date": "2026-08-15", "holiday_name": "Independence Day"})
    assert add_res.status_code == 302
    holidays = seed.read(lambda: db.session.scalars(select(CompanyHoliday)).all(), company_id=acme_id)
    assert len(holidays) == 1 and holidays[0].holiday_date == date(2026, 8, 15)

    dup_res = client.post(f"{BASE}/hours/holidays", data={"holiday_date": "2026-08-15", "holiday_name": "Duplicate"})
    assert dup_res.status_code == 422
    assert "A holiday already exists on that date." in dup_res.get_data(as_text=True)

    # Cross-tenant holiday delete is 404
    with client.application.app_context():
        from app.security.tenancy import tenant_context

        with tenant_context(beta_id):
            bh = CompanyHoliday(company_id=beta_id, holiday_date=date(2026, 10, 2), name="Beta Holiday")
            db.session.add(bh)
            db.session.commit()
            beta_holiday_id = bh.id

    assert client.post(f"{BASE}/hours/holidays/{beta_holiday_id}/delete").status_code == 404
    del_res = client.post(f"{BASE}/hours/holidays/{holidays[0].id}/delete")
    assert del_res.status_code == 302
    assert seed.read(lambda: db.session.scalars(select(CompanyHoliday)).all(), company_id=acme_id) == []

    actions = seed.read(
        lambda: [row.action for row in db.session.scalars(select(AuditLog).order_by(AuditLog.created_at)).all()],
        company_id=acme_id,
    )
    assert "company.hours_updated" in actions
    assert "company.holiday_added" in actions
    assert "company.holiday_removed" in actions


def test_receptionist_has_read_only_departments_employees_and_hours_summary(client, seed):
    acme_id = seed.company("acme", name="Acme Corp")
    seed.staff(acme_id, "admin@acme.test", "company_admin")
    seed.staff(acme_id, None, "receptionist", name="Maya Desk", login_id="desk_maya")
    sales = seed.department(acme_id, "Sales", description="Frontline sales")
    seed.employee(acme_id, sales, "Alice Host", job_title="Lead", work_email="alice@acme.test", work_phone="+91-900001")
    seed.employee(acme_id, sales, "Bob Inactive", active=False, work_email="bob@acme.test")

    beta_id = seed.company("beta", name="Beta Corp")
    beta_dept = seed.department(beta_id, "Beta Secret")
    seed.employee(beta_id, beta_dept, "Beta Person")

    assert login_staff(client, "acme", "admin@acme.test").status_code == 302
    assert client.post(f"{BASE}/employees/staffing", data={f"needed_{sales}": "6"}).status_code == 302
    assert client.post(f"{BASE}/hours", data=_hours_payload(timezone="Asia/Kolkata", **{f"cap_{sales}": "3"})).status_code == 302
    assert client.post(f"{BASE}/hours/holidays", data={"holiday_date": "2026-11-01", "holiday_name": "Kerala Piravi"}).status_code == 302
    assert client.post("/c/acme/logout").status_code == 302

    # Receptionist cannot configure hours/holidays, and admin cannot open receptionist-only paths
    assert login_staff(client, "acme", login_id="desk_maya", login_role="receptionist").status_code == 302
    assert client.get(f"{BASE}/hours").status_code == 403
    assert client.post(f"{BASE}/hours", data=_hours_payload()).status_code == 403
    assert client.post(f"{BASE}/hours/holidays", data={"holiday_date": "2026-11-02", "holiday_name": "Test"}).status_code == 403

    today_html = client.get(f"{BASE}/today").get_data(as_text=True)
    assert "Acme Corp" in today_html
    assert "Asia/Kolkata" in today_html
    assert "/c/acme/app/reception/departments" in today_html
    assert "/c/acme/app/reception/employees" in today_html

    dept_html = client.get(f"{BASE}/reception/departments").get_data(as_text=True)
    assert "Sales" in dept_html and "Frontline sales" in dept_html
    assert "Employees needed" in dept_html and ">6<" in dept_html
    assert "Slot capacity" in dept_html and ">3<" in dept_html
    assert "Beta Secret" not in dept_html
    assert "<form" not in dept_html.split("<main", 1)[1]  # strictly read-only main content

    emp_html = client.get(f"{BASE}/reception/employees").get_data(as_text=True)
    assert "Active employees: <strong class=\"num\">1</strong>" in emp_html
    assert "Total employees" not in emp_html
    assert "Alice Host" in emp_html and "alice@acme.test" in emp_html
    assert "Bob Inactive" not in emp_html  # default filter shows active only
    assert "Beta Person" not in emp_html
    assert "password_hash" not in emp_html and "scrypt:" not in emp_html
    assert 'id="reception-employee-search-hint"' in emp_html

    inactive_html = client.get(f"{BASE}/reception/employees?status=inactive").get_data(as_text=True)
    assert "Bob Inactive" in inactive_html and "Alice Host" not in inactive_html

    # Cross-tenant receptionist access blocked
    assert client.get("/c/beta/app/reception/departments").status_code == 403
    assert client.get("/c/beta/app/reception/employees").status_code == 403

    # Company Admin gets 403 on receptionist workspace routes
    assert client.post("/c/acme/logout").status_code == 302
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302
    assert client.get(f"{BASE}/reception/departments").status_code == 403
    assert client.get(f"{BASE}/reception/employees").status_code == 403


def test_hours_post_requires_csrf_when_enabled(app, client, seed):
    acme_id = seed.company("acme")
    seed.staff(acme_id, "admin@acme.test", "company_admin")
    login_staff(client, "acme", "admin@acme.test")

    prev = app.config["WTF_CSRF_ENABLED"]
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        assert client.post(f"{BASE}/hours", data=_hours_payload()).status_code == 400
        assert client.post(f"{BASE}/hours/holidays", data={"holiday_date": "2026-08-15", "holiday_name": "Test"}).status_code == 400
    finally:
        app.config["WTF_CSRF_ENABLED"] = prev
