from datetime import date, time, timedelta

from sqlalchemy import select

from app.extensions import db
from app.models import AuditLog, Company, CompanyHoliday, CompanyHour, Department
from tests.conftest import login_platform, login_staff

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
    assert "Manage hours &amp; holidays" in overview_html
    assert "Account &amp; workspace scope" not in overview_html

    # GET renders weekly schedule, searchable canonical tzdata options, slot duration, and expiry without capacity table
    get_res = client.get(f"{BASE}/hours")
    assert get_res.status_code == 200
    body = get_res.get_data(as_text=True)
    assert "Hours &amp; holidays" in body
    assert 'data-select-filter="timezone"' in body
    assert 'data-use-device-tz="timezone"' in body
    assert "India Standard Time (IST, UTC+05:30) — Asia/Kolkata" in body
    assert 'value="Asia/Kolkata"' in body
    assert "15 minutes" in body and "60 minutes" in body
    assert "1 to 336 hours" in body
    assert 'name="close_second_saturdays"' in body
    assert "Save hours" in body
    assert "Concurrent appointments per slot" not in body
    assert "Save hours &amp; capacity" not in body
    assert "Department slot capacity (D5)" not in body
    assert f'name="cap_{sales}"' not in body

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

    # Valid UI save without capacity fields updates hours settings while leaving existing slot_capacity untouched
    with client.application.app_context():
        from app.security.tenancy import tenant_context

        with tenant_context(acme_id):
            db.session.get(Department, sales).slot_capacity = 4
            db.session.commit()

    saved = client.post(
        f"{BASE}/hours",
        data=_hours_payload(
            timezone="Asia/Kolkata",
            slot_duration_minutes="45",
            pending_expiry_hours="72",
            close_second_saturdays="on",
        ),
    )
    assert saved.status_code == 302

    company = seed.read(lambda: db.session.get(Company, acme_id))
    assert company.timezone == "Asia/Kolkata"
    assert company.slot_duration_minutes == 45
    assert company.pending_expiry_hours == 72
    assert company.close_second_saturdays is True

    hours = seed.read(
        lambda: db.session.scalars(select(CompanyHour).order_by(CompanyHour.day_of_week)).all(),
        company_id=acme_id,
    )
    assert len(hours) == 7
    assert hours[0].is_open is True and hours[0].open_time == time(9, 0) and hours[0].close_time == time(17, 0)
    assert hours[5].is_open is False

    assert seed.read(lambda: db.session.get(Department, sales), company_id=acme_id).slot_capacity == 4
    assert seed.read(lambda: db.session.get(Department, support), company_id=acme_id).slot_capacity == 1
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

    upcoming_holiday_date = (date.today() + timedelta(days=5)).isoformat()
    beta_holiday_date = (date.today() + timedelta(days=6)).isoformat()

    # Seed an upcoming holiday in beta too to verify tenant isolation on receptionist Office Schedule
    with client.application.app_context():
        from app.security.tenancy import tenant_context

        with tenant_context(beta_id):
            db.session.add(CompanyHoliday(company_id=beta_id, holiday_date=date.fromisoformat(beta_holiday_date), name="Beta Secret Holiday"))
            db.session.commit()

    assert login_staff(client, "acme", "admin@acme.test").status_code == 302
    assert client.post(f"{BASE}/employees/staffing", data={f"needed_{sales}": "6"}).status_code == 302
    assert client.post(
        f"{BASE}/hours",
        data=_hours_payload(timezone="Asia/Kolkata", close_second_saturdays="on", **{f"cap_{sales}": "3"}),
    ).status_code == 302
    assert client.post(f"{BASE}/hours/holidays", data={"holiday_date": upcoming_holiday_date, "holiday_name": "Founder Closure"}).status_code == 302

    # 1. Company Admin overview shows shared upcoming holiday and Second Saturday closure
    admin_overview = client.get(f"{BASE}/overview").get_data(as_text=True)
    assert "Holidays &amp; office schedule" in admin_overview or "Holidays & office schedule" in admin_overview
    assert upcoming_holiday_date in admin_overview and "Founder Closure" in admin_overview
    assert "Second Saturdays closed" in admin_overview
    assert "Beta Secret Holiday" not in admin_overview
    assert client.post("/c/acme/logout").status_code == 302

    # Receptionist cannot configure hours/holidays, and admin cannot open receptionist-only paths
    assert login_staff(client, "acme", login_id="desk_maya", login_role="receptionist").status_code == 302
    assert client.get(f"{BASE}/hours").status_code == 403
    assert client.post(f"{BASE}/hours", data=_hours_payload()).status_code == 403
    assert client.post(f"{BASE}/hours/holidays", data={"holiday_date": "2026-11-02", "holiday_name": "Test"}).status_code == 403

    today_html = client.get(f"{BASE}/today").get_data(as_text=True)
    assert "Acme Corp" in today_html
    assert "Asia/Kolkata" in today_html
    assert "Office schedule" in today_html
    assert "9:00 AM – 5:00 PM" in today_html
    assert "Sundays closed" in today_html
    assert "Second Saturdays closed" in today_html
    assert upcoming_holiday_date in today_html
    assert "Founder Closure" in today_html
    assert "Beta Secret Holiday" not in today_html
    assert "Office schedule" in today_html and "Managed by Company Admin" in today_html
    assert "/c/acme/app/reception/departments" in today_html
    assert "/c/acme/app/reception/employees" not in today_html
    assert "View employees" not in today_html
    assert f"{BASE}/employees" not in today_html

    # Platform Manager inspects Acme's saved office schedule & holidays (read-only) without seeing Beta's
    seed.manager("pm_sched@hostly.test")
    pm_c = client.application.test_client()
    assert login_platform(pm_c, "pm_sched@hostly.test").status_code == 302
    pm_html = pm_c.get(f"/platform/companies/{acme_id}").get_data(as_text=True)
    assert "Office schedule &amp; holidays (read-only)" in pm_html or "Office schedule & holidays (read-only)" in pm_html
    assert "Founder Closure" in pm_html and upcoming_holiday_date in pm_html
    assert "Second Saturdays closed" in pm_html
    assert "Beta Secret Holiday" not in pm_html
    assert f"{BASE}/hours" not in pm_html

    dept_html = client.get(f"{BASE}/reception/departments").get_data(as_text=True)
    assert "Sales" in dept_html and "Frontline sales" in dept_html
    assert "Employees needed" in dept_html and ">6<" in dept_html
    assert "Slot capacity" in dept_html and ">3<" in dept_html
    assert "Beta Secret" not in dept_html
    assert "<form" not in dept_html.split("<main", 1)[1]  # strictly read-only main content

    # Receptionist portal no longer exposes an Employees directory/management page
    assert client.get(f"{BASE}/reception/employees").status_code == 404
    assert client.get(f"{BASE}/employees").status_code == 403
    assert client.get(f"{BASE}/employees/new").status_code == 403

    # Cross-tenant receptionist access blocked
    assert client.get("/c/beta/app/reception/departments").status_code == 403

    # Company Admin gets 403 on receptionist workspace routes
    assert client.post("/c/acme/logout").status_code == 302
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302
    assert client.get(f"{BASE}/reception/departments").status_code == 403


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


def test_standardized_canonical_timezones_dst_offsets_and_legacy_preservation(client, seed):
    from datetime import UTC, datetime

    from app.services import scheduling

    opts = scheduling.timezone_options()
    ids = [tz_id for tz_id, _label in opts]
    assert len(ids) == len(set(ids))
    for canonical in (
        "Asia/Kolkata",
        "Asia/Dubai",
        "Asia/Singapore",
        "Europe/London",
        "Europe/Paris",
        "America/New_York",
        "America/Los_Angeles",
        "Australia/Sydney",
        "UTC",
    ):
        assert canonical in ids
    for excluded in ("Etc/GMT+5", "Etc/GMT-5", "Asia/Calcutta", "US/Eastern", "EST5EDT", "Factory"):
        assert excluded not in ids

    # ZoneInfo dynamically computes seasonal DST offsets for the target date
    ny_winter = scheduling.format_timezone_label("America/New_York", datetime(2026, 1, 15, 12, 0, tzinfo=UTC))
    ny_summer = scheduling.format_timezone_label("America/New_York", datetime(2026, 7, 15, 12, 0, tzinfo=UTC))
    assert "UTC-05:00" in ny_winter and "EST" in ny_winter
    assert "UTC-04:00" in ny_summer and "EDT" in ny_summer

    uk_winter = scheduling.format_timezone_label("Europe/London", datetime(2026, 1, 15, 12, 0, tzinfo=UTC))
    uk_summer = scheduling.format_timezone_label("Europe/London", datetime(2026, 7, 15, 12, 0, tzinfo=UTC))
    assert "UTC+00:00" in uk_winter and "GMT" in uk_winter
    assert "UTC+01:00" in uk_summer and "BST" in uk_summer

    # Dubai numeric (+04) does not duplicate "+04" in the readable label
    dubai = scheduling.format_timezone_label("Asia/Dubai")
    assert "(+04)" not in dubai and "UTC+04:00" in dubai and "Asia/Dubai" in dubai

    # Reject Etc/GMT+5 and legacy alias for new selection, while preserving an existing stored alias
    acme_id = seed.company("acme")
    seed.staff(acme_id, "admin@acme.test", "company_admin")
    login_staff(client, "acme", "admin@acme.test")

    for bad_tz in ("Etc/GMT+5", "Asia/Calcutta", "US/Eastern"):
        res = client.post(f"{BASE}/hours", data=_hours_payload(timezone=bad_tz))
        assert res.status_code == 422
        assert "Select a valid IANA timezone." in res.get_data(as_text=True)

    # Simulate pre-existing company already storing legacy alias Asia/Calcutta
    with client.application.app_context():
        co = db.session.get(Company, acme_id)
        co.timezone = "Asia/Calcutta"
        db.session.commit()

    hours_html = client.get(f"{BASE}/hours").get_data(as_text=True)
    assert 'value="Asia/Calcutta"' in hours_html and "UTC+05:30" in hours_html
    keep_res = client.post(f"{BASE}/hours", data=_hours_payload(timezone="Asia/Calcutta"))
    assert keep_res.status_code == 302
    assert seed.read(lambda: db.session.get(Company, acme_id).timezone) == "Asia/Calcutta"
