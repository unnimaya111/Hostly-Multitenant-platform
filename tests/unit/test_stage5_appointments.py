from datetime import date, time, timedelta

from sqlalchemy import select

from app.extensions import db
from app.models import (
    Appointment,
    AppointmentHistory,
    AppointmentStatus,
    CompanyHoliday,
    CompanyHour,
    Department,
    VisitorNotification,
)
from app.models.base import utcnow
from app.security.tenancy import tenant_context
from app.services.appointments import expire_pending_appointments
from tests.conftest import PASSWORD, login_staff, login_visitor


def _next_weekday(min_days_ahead: int = 2) -> date:
    d = date.today() + timedelta(days=min_days_ahead)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _setup_company_schedule(app, company_id, *, slot_capacity=1, expiry_hours=48, holidays=()):
    with app.app_context(), tenant_context(company_id):
        from app.models import Company

        company = db.session.get(Company, company_id)
        company.timezone = "Asia/Kolkata"
        company.slot_duration_minutes = 60
        company.pending_expiry_hours = expiry_hours
        for day in range(7):
            is_open = day < 5
            db.session.add(
                CompanyHour(
                    company_id=company_id,
                    day_of_week=day,
                    is_open=is_open,
                    open_time=time(9, 0) if is_open else None,
                    close_time=time(12, 0) if is_open else None,
                )
            )
        for dept in db.session.scalars(select(Department).where(Department.company_id == company_id)).all():
            dept.slot_capacity = slot_capacity
        for h_date, h_name in holidays:
            db.session.add(CompanyHoliday(company_id=company_id, holiday_date=h_date, name=h_name))
        db.session.commit()


def test_visitor_books_appointment_enforcing_hours_holidays_and_d5_capacity(client, app, seed):
    acme = seed.company("acme", status="active", name="Acme Corp")
    seed.application(acme, "approved")
    sales = seed.department(acme, "Sales")
    holiday_day = _next_weekday(3)
    book_day = _next_weekday(10)
    _setup_company_schedule(app, acme, slot_capacity=1, expiry_hours=48, holidays=[(holiday_day, "Company Day")])

    seed.visitor("v1@hostly.test", full_name="Visitor One")
    seed.visitor("v2@hostly.test", full_name="Visitor Two")

    assert login_visitor(client, "v1@hostly.test", PASSWORD).status_code == 302

    # Public company page offers live booking link; booking form uses 3-step progressive wizard
    pub_html = client.get("/c/acme").get_data(as_text=True)
    assert "Book a visit" in pub_html and 'href="/visitor/companies/acme"' in pub_html
    book_page = client.get("/visitor/companies/acme").get_data(as_text=True)
    assert "data-booking-wizard" in book_page and "data-step-next" in book_page and "Check and send" in book_page

    # JSON slot endpoint checks closed days and holidays honestly
    weekend = book_day + timedelta(days=(5 - book_day.weekday()))
    closed_res = client.get(f"/visitor/companies/acme/slots?department_id={sales}&date={weekend.isoformat()}")
    assert closed_res.status_code == 200
    assert closed_res.get_json()["slots"] == []
    assert "closed" in closed_res.get_json()["message"].lower()

    holiday_res = client.get(f"/visitor/companies/acme/slots?department_id={sales}&date={holiday_day.isoformat()}")
    assert holiday_res.status_code == 200 and holiday_res.get_json()["slots"] == []
    assert "Company Day" in holiday_res.get_json()["message"]

    open_res = client.get(f"/visitor/companies/acme/slots?department_id={sales}&date={book_day.isoformat()}")
    open_slots = open_res.get_json()["slots"]
    assert [s["value"] for s in open_slots] == ["09:00", "10:00", "11:00"]

    # Validation rejects missing/short purpose or holiday
    bad = client.post(
        "/visitor/companies/acme",
        data={
            "department_id": str(sales),
            "scheduled_date": holiday_day.isoformat(),
            "slot_time": "09:00",
            "purpose": "Hi",
        },
    )
    assert bad.status_code == 422

    # Submit valid appointment
    ok = client.post(
        "/visitor/companies/acme",
        data={
            "department_id": str(sales),
            "scheduled_date": book_day.isoformat(),
            "slot_time": "10:00",
            "purpose": "Quarterly partnership review",
        },
    )
    assert ok.status_code == 302 and "/visitor/appointments/" in ok.headers["Location"]
    detail_html = client.get(ok.headers["Location"]).get_data(as_text=True)
    assert "Pending" in detail_html and "Quarterly partnership review" in detail_html

    # Visitor dashboard shows featured card + unread notification + active appointment
    dash_html = client.get("/visitor/").get_data(as_text=True)
    assert "1 unread" in dash_html and "Acme Corp" in dash_html and "Pending" in dash_html

    # Second visitor sees 10:00 removed due to slot_capacity=1 (D5) and cannot force-book it
    c2 = app.test_client()
    assert login_visitor(c2, "v2@hostly.test", PASSWORD).status_code == 302
    slots_v2 = c2.get(f"/visitor/companies/acme/slots?department_id={sales}&date={book_day.isoformat()}").get_json()["slots"]
    assert [s["value"] for s in slots_v2] == ["09:00", "11:00"]
    collide = c2.post(
        "/visitor/companies/acme",
        data={
            "department_id": str(sales),
            "scheduled_date": book_day.isoformat(),
            "slot_time": "10:00",
            "purpose": "Also trying 10:00",
        },
    )
    assert collide.status_code == 422
    assert "That time slot is full" in collide.get_data(as_text=True)


def test_receptionist_decisions_week_schedule_and_admin_read_only_oversight(client, app, seed):
    acme = seed.company("acme", status="active", name="Acme Corp")
    seed.application(acme, "approved")
    beta = seed.company("beta", status="active", name="Beta Corp")
    seed.application(beta, "approved")
    sales = seed.department(acme, "Sales")
    beta_dept = seed.department(beta, "Legal")
    seed.staff(acme, "admin@acme.test", "company_admin")
    seed.staff(acme, None, "receptionist", name="Maya Desk", login_id="desk_maya")
    seed.staff(beta, None, "receptionist", name="Bob Desk", login_id="desk_bob")
    _setup_company_schedule(app, acme, slot_capacity=2)
    _setup_company_schedule(app, beta, slot_capacity=2)

    va = seed.visitor("alice@hostly.test", full_name="Alice Visitor")
    vb = seed.visitor("bob@hostly.test", full_name="Bob Visitor")
    book_day = _next_weekday(7)

    # Visitor creates two appointments
    v_client = app.test_client()
    assert login_visitor(v_client, "alice@hostly.test", PASSWORD).status_code == 302
    r1 = v_client.post(
        "/visitor/companies/acme",
        data={"department_id": str(sales), "scheduled_date": book_day.isoformat(), "slot_time": "09:00", "purpose": "Contract briefing"},
    )
    appt1_id = r1.headers["Location"].rsplit("/", 1)[-1]
    r2 = v_client.post(
        "/visitor/companies/acme",
        data={"department_id": str(sales), "scheduled_date": book_day.isoformat(), "slot_time": "10:00", "purpose": "Vendor onboarding"},
    )
    appt2_id = r2.headers["Location"].rsplit("/", 1)[-1]

    # Cross-visitor cannot view, reschedule, or cancel Alice's appointment
    v2_client = app.test_client()
    assert login_visitor(v2_client, "bob@hostly.test", PASSWORD).status_code == 302
    assert v2_client.get(f"/visitor/appointments/{appt1_id}").status_code == 404
    assert v2_client.post(f"/visitor/appointments/{appt1_id}/cancel").status_code == 404

    # Company Admin sees read-only oversight (Overview card + List & Week) without approve/reject controls, and gets 403 on decision POSTs
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302
    admin_overview = client.get("/c/acme/app/overview").get_data(as_text=True)
    assert "Appointments" in admin_overview and "2 pending" in admin_overview and "2 recorded" in admin_overview
    admin_list = client.get("/c/acme/app/appointments").get_data(as_text=True)
    assert "Vendor onboarding" in admin_list and "Read-only oversight view." in admin_list
    assert 'class="tr-selected"' in admin_list and "Selected appointment" in admin_list
    assert 'View details' in admin_list and 'action-pair' in admin_list
    assert "/approve" not in admin_list and "/reject" not in admin_list

    # Selecting another appointment highlights that row and updates the details panel
    admin_sel1 = client.get(f"/c/acme/app/appointments?selected={appt1_id}").get_data(as_text=True)
    assert "Contract briefing" in admin_sel1
    assert f"selected={appt1_id}" in admin_sel1 and 'aria-pressed="true"' in admin_sel1

    admin_week = client.get(f"/c/acme/app/appointments?view=week&week={book_day.isoformat()}").get_data(as_text=True)
    assert "Alice Visitor" in admin_week and "Sales" in admin_week

    admin_det = client.get(f"/c/acme/app/appointments/{appt1_id}").get_data(as_text=True)
    assert "Company Admin oversight is read-only" in admin_det
    assert f"/c/acme/app/appointments/{appt1_id}/approve" not in admin_det

    assert client.post(f"/c/acme/app/appointments/{appt1_id}/approve").status_code == 403
    assert client.get(f"/c/acme/app/appointments/{appt1_id}/reject").status_code == 403
    assert client.post(f"/c/acme/app/appointments/{appt1_id}/reject", data={"reason": "No"}).status_code == 403
    assert client.post(f"/c/acme/app/appointments/{appt1_id}/reschedule", data={"reason": "Move"}).status_code == 403
    assert client.post(f"/c/acme/app/appointments/{appt1_id}/not-attended").status_code == 403
    assert client.post("/c/acme/logout").status_code == 302

    # Receptionist sees Needs your attention on /app/today and decides appointments
    rec_client = app.test_client()
    assert login_staff(rec_client, "acme", login_id="desk_maya", login_role="receptionist").status_code == 302
    today_html = rec_client.get("/c/acme/app/today").get_data(as_text=True)
    assert "Needs your attention" in today_html and "Pending requests (2)" in today_html

    # Approve appt1 and verify selected panel exposes Approve/Reject/Reschedule/Not Attended controls for receptionists
    rec_list = rec_client.get(f"/c/acme/app/appointments?selected={appt1_id}").get_data(as_text=True)
    assert f"/c/acme/app/appointments/{appt1_id}/approve" in rec_list
    assert f"/c/acme/app/appointments/{appt1_id}/reject" in rec_list
    assert f"/c/acme/app/appointments/{appt1_id}/reschedule" in rec_list

    assert rec_client.post(f"/c/acme/app/appointments/{appt1_id}/approve").status_code == 302
    rec_approved_list = rec_client.get(f"/c/acme/app/appointments?selected={appt1_id}").get_data(as_text=True)
    assert f"/c/acme/app/appointments/{appt1_id}/not-attended" in rec_approved_list
    det1 = rec_client.get(f"/c/acme/app/appointments/{appt1_id}").get_data(as_text=True)
    assert "Approved" in det1

    # Blank rejection reason refused (422); non-empty rejection succeeds
    assert rec_client.post(f"/c/acme/app/appointments/{appt2_id}/reject", data={"reason": "   "}).status_code == 422
    assert rec_client.post(f"/c/acme/app/appointments/{appt2_id}/reject", data={"reason": "Office maintenance on Tuesday"}).status_code == 302
    det2 = rec_client.get(f"/c/acme/app/appointments/{appt2_id}").get_data(as_text=True)
    assert "Rejected" in det2 and "Office maintenance on Tuesday" in det2

    # Request reschedule on approved appt1 (blank refused 422, valid sends Reschedule Requested)
    assert rec_client.post(f"/c/acme/app/appointments/{appt1_id}/reschedule", data={"reason": ""}).status_code == 422
    assert rec_client.post(f"/c/acme/app/appointments/{appt1_id}/reschedule", data={"reason": "Please choose afternoon slot"}).status_code == 302

    # Visitor sees notifications, marks read, reschedules to 11:00, and receptionist approves + marks Not Attended
    v_dash = v_client.get("/visitor/?tab=notifications").get_data(as_text=True)
    assert "Reschedule requested" in v_dash and "Office maintenance on Tuesday" in v_dash
    assert v_client.post("/visitor/notifications/read-all").status_code == 302

    resched = v_client.post(
        f"/visitor/appointments/{appt1_id}/reschedule",
        data={"department_id": str(sales), "scheduled_date": book_day.isoformat(), "slot_time": "11:00"},
    )
    assert resched.status_code == 302
    assert rec_client.post(f"/c/acme/app/appointments/{appt1_id}/approve").status_code == 302
    assert rec_client.post(f"/c/acme/app/appointments/{appt1_id}/not-attended").status_code == 302

    final_det = v_client.get(f"/visitor/appointments/{appt1_id}").get_data(as_text=True)
    assert "Not Attended" in final_det
    history_rows = seed.read(
        lambda: db.session.scalars(
            select(AppointmentHistory).where(AppointmentHistory.appointment_id == appt1_id)
        ).all(),
        company_id=acme,
    )
    assert [h.to_status for h in history_rows] == [
        "Pending",
        "Approved",
        "Reschedule Requested",
        "Pending",
        "Approved",
        "Not Attended",
    ]

    # Beta receptionist cannot touch Acme appointments (403/404)
    beta_rec = app.test_client()
    assert login_staff(beta_rec, "beta", login_id="desk_bob", login_role="receptionist").status_code == 302
    assert beta_rec.get("/c/acme/app/appointments").status_code == 403
    assert beta_rec.get(f"/c/beta/app/appointments/{appt1_id}").status_code == 404
    assert va != vb and beta_dept is not None


def test_visitor_cancel_and_pending_appointment_expiry_cli(client, app, seed):
    acme = seed.company("acme", status="active", name="Acme Corp")
    seed.application(acme, "approved")
    sales = seed.department(acme, "Sales")
    seed.staff(acme, None, "receptionist", login_id="desk_acme")
    _setup_company_schedule(app, acme, slot_capacity=2, expiry_hours=24)
    va = seed.visitor("v@hostly.test", full_name="Vera Visitor")

    book_day = _next_weekday(5)
    assert login_visitor(client, "v@hostly.test", PASSWORD).status_code == 302
    r1 = client.post(
        "/visitor/companies/acme",
        data={"department_id": str(sales), "scheduled_date": book_day.isoformat(), "slot_time": "09:00", "purpose": "To cancel"},
    )
    appt1_id = r1.headers["Location"].rsplit("/", 1)[-1]
    assert client.post(f"/visitor/appointments/{appt1_id}/cancel").status_code == 302
    assert AppointmentStatus.CANCELLED.value in client.get(f"/visitor/appointments/{appt1_id}").get_data(as_text=True)

    # Create second pending appointment and age its expires_at in DB, then run expiry job
    r2 = client.post(
        "/visitor/companies/acme",
        data={"department_id": str(sales), "scheduled_date": book_day.isoformat(), "slot_time": "10:00", "purpose": "Will expire"},
    )
    appt2_id = r2.headers["Location"].rsplit("/", 1)[-1]
    with app.app_context(), tenant_context(acme):
        row = db.session.get(Appointment, appt2_id)
        row.expires_at = utcnow() - timedelta(minutes=5)
        db.session.commit()

    with app.app_context():
        assert expire_pending_appointments() == 1
        assert expire_pending_appointments() == 0  # idempotent

    hist_html = client.get("/visitor/?tab=history").get_data(as_text=True)
    assert "Cancelled (expired)" in hist_html

    notifs = seed.read(
        lambda: db.session.scalars(select(VisitorNotification)).all(),
        visitor_id=va,
    )
    assert any("expired" in n.title.lower() for n in notifs)


def test_stage5_csrf_enforced(app, seed):
    acme = seed.company("acme", status="active")
    seed.application(acme, "approved")
    sales = seed.department(acme, "Sales")
    seed.staff(acme, None, "receptionist", login_id="desk_acme")
    seed.visitor("v@hostly.test")

    vc = app.test_client()
    assert login_visitor(vc, "v@hostly.test", PASSWORD).status_code == 302

    prev = app.config["WTF_CSRF_ENABLED"]
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        assert vc.post(
            "/visitor/companies/acme",
            data={"department_id": str(sales), "scheduled_date": _next_weekday(2).isoformat(), "slot_time": "09:00", "purpose": "Test"},
        ).status_code == 400
        assert vc.post("/visitor/notifications/read-all").status_code == 400
    finally:
        app.config["WTF_CSRF_ENABLED"] = prev


def test_slot_capacity_sunday_closure_and_holiday_approval_guard(app, seed):
    acme = seed.company("acme", status="active", name="Acme Corp")
    seed.application(acme, "approved")
    sales = seed.department(acme, "Sales")
    seed.staff(acme, None, "receptionist", login_id="desk_acme")
    _setup_company_schedule(app, acme, slot_capacity=2, expiry_hours=48)

    # Set manual_employee_count to 10; verify slot_capacity (2) controls slots independently of headcount
    with app.app_context(), tenant_context(acme):
        dept = db.session.get(Department, sales)
        dept.manual_employee_count = 10
        db.session.commit()

    seed.visitor("u1@hostly.test", full_name="User One")
    seed.visitor("u2@hostly.test", full_name="User Two")
    seed.visitor("u3@hostly.test", full_name="User Three")

    book_day = _next_weekday(7)
    sunday = book_day + timedelta(days=(6 - book_day.weekday()))

    c1, c2, c3 = app.test_client(), app.test_client(), app.test_client()
    assert login_visitor(c1, "u1@hostly.test", PASSWORD).status_code == 302
    assert login_visitor(c2, "u2@hostly.test", PASSWORD).status_code == 302
    assert login_visitor(c3, "u3@hostly.test", PASSWORD).status_code == 302

    # Closed Sunday returns empty slots and rejects direct booking POST
    sun_slots = c1.get(f"/visitor/companies/acme/slots?department_id={sales}&date={sunday.isoformat()}").get_json()
    assert sun_slots["slots"] == [] and "closed" in sun_slots["message"].lower()
    assert c1.post(
        "/visitor/companies/acme",
        data={"department_id": str(sales), "scheduled_date": sunday.isoformat(), "slot_time": "09:00", "purpose": "Sunday test"},
    ).status_code == 422

    # Capacity=2 allows two bookings in 09:00 and blocks the third even though manual_employee_count is 10
    r1 = c1.post(
        "/visitor/companies/acme",
        data={"department_id": str(sales), "scheduled_date": book_day.isoformat(), "slot_time": "09:00", "purpose": "Slot check 1"},
    )
    assert r1.status_code == 302
    appt1_id = r1.headers["Location"].rsplit("/", 1)[-1]
    assert c2.post(
        "/visitor/companies/acme",
        data={"department_id": str(sales), "scheduled_date": book_day.isoformat(), "slot_time": "09:00", "purpose": "Slot check 2"},
    ).status_code == 302
    r3 = c3.post(
        "/visitor/companies/acme",
        data={"department_id": str(sales), "scheduled_date": book_day.isoformat(), "slot_time": "09:00", "purpose": "Slot check 3"},
    )
    assert r3.status_code == 422 and "That time slot is full" in r3.get_data(as_text=True)

    # If book_day is subsequently declared a CompanyHoliday, receptionist cannot approve pending appt1
    with app.app_context(), tenant_context(acme):
        db.session.add(CompanyHoliday(company_id=acme, holiday_date=book_day, name="Special Closure"))
        db.session.commit()

    rec = app.test_client()
    assert login_staff(rec, "acme", login_id="desk_acme", login_role="receptionist").status_code == 302
    blocked = rec.post(f"/c/acme/app/appointments/{appt1_id}/approve", follow_redirects=True)
    assert "Special Closure" in blocked.get_data(as_text=True)
    with app.app_context(), tenant_context(acme):
        assert db.session.get(Appointment, appt1_id).status == AppointmentStatus.PENDING.value


def _future_saturdays() -> tuple[date, date]:
    """Return a future 1st Saturday and 2nd Saturday pair (at least 2 days from today)."""
    start = date.today() + timedelta(days=2)
    year, month = start.year, start.month
    while True:
        saturdays = []
        d = date(year, month, 1)
        while d.month == month:
            if d.weekday() == 5:
                saturdays.append(d)
            d += timedelta(days=1)
        if len(saturdays) >= 2 and saturdays[0] >= start and saturdays[1] >= start:
            return saturdays[0], saturdays[1]
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1


def test_second_saturday_closure_enforced_when_saturday_is_open(app, seed):
    acme = seed.company("sat-co", status="active", name="Sat Co")
    seed.application(acme, "approved")
    sales = seed.department(acme, "Sales")
    _setup_company_schedule(app, acme, slot_capacity=2)
    first_sat, second_sat = _future_saturdays()

    with app.app_context(), tenant_context(acme):
        from app.models import Company

        comp = db.session.get(Company, acme)
        comp.close_second_saturdays = True
        sat_hour = db.session.scalar(
            select(CompanyHour).where(
                CompanyHour.company_id == acme,
                CompanyHour.day_of_week == 5,
            )
        )
        sat_hour.is_open = True
        sat_hour.open_time = time(9, 0)
        sat_hour.close_time = time(12, 0)
        db.session.commit()

    seed.visitor("satv@hostly.test", full_name="Sat Visitor")
    vc = app.test_client()
    assert login_visitor(vc, "satv@hostly.test", PASSWORD).status_code == 302

    # 1st Saturday stays open; 2nd Saturday is closed in slot lookup and booking POST
    open_sat = vc.get(f"/visitor/companies/sat-co/slots?department_id={sales}&date={first_sat.isoformat()}").get_json()
    assert len(open_sat["slots"]) == 3

    closed_sat = vc.get(f"/visitor/companies/sat-co/slots?department_id={sales}&date={second_sat.isoformat()}").get_json()
    assert closed_sat["slots"] == []
    assert "Second Saturday" in closed_sat["message"]

    bad_book = vc.post(
        "/visitor/companies/sat-co",
        data={
            "department_id": str(sales),
            "scheduled_date": second_sat.isoformat(),
            "slot_time": "09:00",
            "purpose": "Weekend review",
        },
    )
    assert bad_book.status_code == 422
    assert "Second Saturday" in bad_book.get_data(as_text=True)
