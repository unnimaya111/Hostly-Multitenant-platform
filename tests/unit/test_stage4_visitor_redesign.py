"""Stage 4 Visitor portal redesign: dashboard KPIs, application buckets, book filter, and isolation."""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.extensions import db
from app.models import (
    Appointment,
    AppointmentStatus,
    CompanyHour,
    JobApplication,
    JobVacancy,
    RecruitmentApplicationStatus,
    VacancyStatus,
    VisitorNotification,
)
from app.security.tenancy import tenant_context, visitor_context
from tests.conftest import PASSWORD, login_visitor


def _seed_visitor_workspace(seed):
    acme = seed.company("acme", status="active", name="Acme Systems")
    seed.application(acme, "approved")
    beta = seed.company("beta", status="active", name="Beta Traders")
    seed.application(beta, "approved")
    pending_co = seed.company("gamma", status="inactive", name="Gamma Pending")
    seed.application(pending_co, "pending")

    sales = seed.department(acme, "Sales")
    hr = seed.department(acme, "HR")
    vera = seed.visitor("vera@visitor.test", full_name="Vera Visitor", phone="+91-9000000001")
    bob = seed.visitor("bob@visitor.test", full_name="Bob Private", phone="+91-9000000002")

    tz_ist = ZoneInfo("Asia/Kolkata")
    next_day = (datetime.now(UTC).astimezone(tz_ist) + timedelta(days=3)).date()

    with seed.app.app_context(), tenant_context(acme):
        for dow in range(5):
            db.session.add(
                CompanyHour(
                    company_id=acme,
                    day_of_week=dow,
                    is_open=True,
                    open_time=time(9, 0),
                    close_time=time(17, 0),
                )
            )
        appt_active = Appointment(
            company_id=acme,
            visitor_id=vera,
            department_id=sales,
            reference="APT-STG4001",
            purpose="Quarterly review",
            scheduled_date=next_day,
            start_time=time(10, 30),
            end_time=time(11, 0),
            starts_at=datetime.combine(next_day, time(5, 0), tzinfo=UTC),
            ends_at=datetime.combine(next_day, time(5, 30), tzinfo=UTC),
            status=AppointmentStatus.APPROVED.value,
        )
        appt_past = Appointment(
            company_id=acme,
            visitor_id=bob,
            department_id=sales,
            reference="APT-STG4BOB",
            purpose="Bob private meeting",
            scheduled_date=next_day,
            start_time=time(11, 0),
            end_time=time(11, 30),
            starts_at=datetime.combine(next_day, time(5, 30), tzinfo=UTC),
            ends_at=datetime.combine(next_day, time(6, 0), tzinfo=UTC),
            status=AppointmentStatus.PENDING.value,
        )
        vac1 = JobVacancy(
            company_id=acme,
            department_id=hr,
            title="Operations Lead",
            location="Kochi",
            employment_type="Full-time",
            description="Lead reception operations.",
            status=VacancyStatus.PUBLISHED.value,
            published_at=datetime.now(UTC),
        )
        vac2 = JobVacancy(
            company_id=acme,
            department_id=sales,
            title="Account Specialist",
            location="Kochi",
            employment_type="Full-time",
            description="Client accounts role.",
            status=VacancyStatus.PUBLISHED.value,
            published_at=datetime.now(UTC),
        )
        db.session.add_all([appt_active, appt_past, vac1, vac2])
        db.session.flush()

        app_pending = JobApplication(
            company_id=acme,
            vacancy_id=vac1.id,
            visitor_id=vera,
            reference="REC-STG4001",
            is_general_interest=False,
            applicant_name="Vera Visitor",
            applicant_email="vera@visitor.test",
            consent_acknowledged=True,
            status=RecruitmentApplicationStatus.IN_REVIEW.value,
        )
        app_offer = JobApplication(
            company_id=acme,
            vacancy_id=vac2.id,
            visitor_id=vera,
            reference="REC-STG4002",
            is_general_interest=False,
            applicant_name="Vera Visitor",
            applicant_email="vera@visitor.test",
            consent_acknowledged=True,
            status=RecruitmentApplicationStatus.OFFER_SENT.value,
            offer_message="We would love you to join the Sales team.",
        )
        app_bob = JobApplication(
            company_id=acme,
            vacancy_id=vac1.id,
            visitor_id=bob,
            reference="REC-STG4BOB",
            is_general_interest=False,
            applicant_name="Bob Private",
            applicant_email="bob@visitor.test",
            consent_acknowledged=True,
            status=RecruitmentApplicationStatus.RECEIVED.value,
        )
        db.session.add_all([app_pending, app_offer, app_bob])
        db.session.commit()
        appt_active_id = appt_active.id
        appt_bob_id = appt_past.id
        app_offer_id = app_offer.id
        app_bob_id = app_bob.id

    with seed.app.app_context(), visitor_context(vera):
        db.session.add(
            VisitorNotification(
                visitor_id=vera,
                company_id=acme,
                appointment_id=appt_active_id,
                category="appointment",
                title="Appointment approved",
                message="Your request APT-STG4001 was approved.",
            )
        )
        db.session.commit()

    return {
        "appt_active_id": appt_active_id,
        "appt_bob_id": appt_bob_id,
        "app_offer_id": app_offer_id,
        "app_bob_id": app_bob_id,
    }


def test_visitor_dashboard_kpis_applications_breakdown_and_isolation(client, seed):
    ids = _seed_visitor_workspace(seed)
    assert login_visitor(client, "vera@visitor.test", PASSWORD).status_code == 302

    res = client.get("/visitor/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    # Simplified KPI summary strip + Arrival Information + Applications (notifications via single bell)
    assert "Upcoming appointments" in html
    assert "Job applications" in html
    assert "Selection offers" in html
    assert "1 awaiting" in html
    assert "Notifications" in html
    assert "1 unread" in html
    assert 'id="vtab-notifications"' not in html
    assert "Operations Lead" in html
    assert "Account Specialist" in html
    assert "Arrival Information" in html
    assert "APT-STG4001" in html

    # Light-teal CSS rules present
    css = client.get("/static/css/components.css").get_data(as_text=True)
    assert ".visitor .stat-card:hover" in css
    assert ".visitor .login-tab.is-active" in css

    # Cross-visitor records never leak onto dashboard or detail endpoints
    assert "Bob Private" not in html
    assert "REC-STG4BOB" not in html
    assert client.get(f"/visitor/appointments/{ids['appt_bob_id']}").status_code == 404
    assert client.get(f"/visitor/applications/{ids['app_bob_id']}").status_code == 404


def test_visitor_book_filter_and_company_hours_12h_display(client, seed):
    _seed_visitor_workspace(seed)
    assert login_visitor(client, "vera@visitor.test", PASSWORD).status_code == 302

    # In-portal filter finds active companies matching query, excludes inactive pending co
    filtered = client.get("/visitor/book?q=Beta")
    assert filtered.status_code == 200
    filt_html = filtered.get_data(as_text=True)
    assert "Beta Traders" in filt_html
    assert "Acme Systems" not in filt_html
    assert "Gamma Pending" not in filt_html

    empty_filt = client.get("/visitor/book?q=NoSuchCompany").get_data(as_text=True)
    assert "No matching companies" in empty_filt

    # Booking entry displays readable 12h AM/PM hours and 5-step wizard without capacity leaks
    entry_html = client.get("/visitor/companies/acme").get_data(as_text=True)
    assert "9:00 AM – 5:00 PM" in entry_html
    assert "1. Company &amp; Department" in entry_html
    assert "5. Review &amp; Confirm" in entry_html
    assert "left)" not in entry_html
    assert "Sales" in entry_html


def test_visitor_account_back_link_and_offer_buttons_preserved(client, seed):
    ids = _seed_visitor_workspace(seed)
    assert login_visitor(client, "vera@visitor.test", PASSWORD).status_code == 302

    acc_html = client.get("/visitor/account").get_data(as_text=True)
    assert 'href="/visitor/"' in acc_html and "Back to dashboard" in acc_html

    apps_html = client.get("/visitor/?tab=applications").get_data(as_text=True)
    assert ">Accept offer<" in apps_html and ">Reject offer<" in apps_html

    detail_html = client.get(f"/visitor/applications/{ids['app_offer_id']}").get_data(as_text=True)
    assert ">Accept offer<" in detail_html and ">Reject offer<" in detail_html


def test_phase2_visitor_department_rls_fix_slot_chips_and_vacancy_cards(client, app, seed):
    import io

    from app.models import Company, Employee, JobVacancy

    co = seed.company("north", status="active", name="Northwind Labs")
    seed.application(co, "approved")
    adm = seed.staff(co, "admin@north.test", "company_admin", name="Admin North")
    seed.staff(co, "rec@north.test", "receptionist", name="Rec North")
    eng = seed.department(co, "Engineering")
    seed.visitor("p2@visitor.test", full_name="Phase Two")
    hired_vis = seed.visitor("hired@visitor.test", full_name="Hired Lead")

    with app.app_context(), tenant_context(co):
        db.session.get(Company, co).timezone = "Asia/Kolkata"
        for dow in range(6):
            db.session.add(
                CompanyHour(
                    company_id=co,
                    day_of_week=dow,
                    is_open=True,
                    open_time=time(9, 0),
                    close_time=time(17, 0),
                )
            )
        db.session.add(
            CompanyHour(
                company_id=co,
                day_of_week=6,
                is_open=False,
                open_time=None,
                close_time=None,
            )
        )
        v_open = JobVacancy(
            company_id=co,
            department_id=eng,
            title="Platform Engineer",
            location="Kochi",
            employment_type="Full-time",
            positions_needed=2,
            description="Build platform services.",
            status="published",
            created_by_staff_id=adm,
        )
        v_filled = JobVacancy(
            company_id=co,
            department_id=eng,
            title="Filled QA Lead",
            location="Kochi",
            employment_type="Full-time",
            positions_needed=1,
            description="Lead QA automation.",
            status="published",
            created_by_staff_id=adm,
        )
        db.session.add_all([v_open, v_filled])
        db.session.flush()
        hired_app = JobApplication(
            company_id=co,
            vacancy_id=v_filled.id,
            visitor_id=hired_vis,
            reference="APP-FILLED1",
            applicant_name="Hired Lead",
            applicant_email="hired@visitor.test",
            applicant_phone="+919000000099",
            consent_acknowledged=True,
            status=RecruitmentApplicationStatus.HIRED.value,
            closed_at=datetime.now(UTC),
            hired_at=datetime.now(UTC),
            hired_department_id=eng,
        )
        db.session.add(hired_app)
        db.session.flush()
        db.session.add(
            Employee(
                company_id=co,
                department_id=eng,
                job_application_id=hired_app.id,
                full_name="Hired Lead",
                employee_code="HL-100",
                is_active=True,
            )
        )
        db.session.commit()
        v_open_id = v_open.id
        v_filled_id = v_filled.id

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    book_day = today + timedelta(days=1)
    while book_day.weekday() >= 5:
        book_day += timedelta(days=1)

    assert login_visitor(client, "p2@visitor.test", PASSWORD).status_code == 302

    # 1. Book a visit via real route, check 5-step wizard + start-time chips + no "(N left)"
    book_form_html = client.post(
        "/visitor/companies/north",
        data={
            "intent": "check_slots",
            "department_id": str(eng),
            "scheduled_date": book_day.isoformat(),
        },
    ).get_data(as_text=True)
    assert "All times shown in <strong>IST</strong>" in book_form_html
    assert "2. Date" in book_form_html and "3. Time" in book_form_html and "4. Purpose" in book_form_html
    assert "slot-chip" in book_form_html and "9:00 AM" in book_form_html
    assert "left)" not in book_form_html

    booked = client.post(
        "/visitor/companies/north",
        data={
            "department_id": str(eng),
            "scheduled_date": book_day.isoformat(),
            "slot_time": "10:00",
            "purpose": "Technical interview",
        },
    )
    assert booked.status_code == 302
    detail_url = booked.headers["Location"]

    # 2. RLS Department fix + Pending until wording + equal buttons on dashboard & detail
    dash = client.get("/visitor/").get_data(as_text=True)
    assert "Engineering" in dash
    detail = client.get(detail_url).get_data(as_text=True)
    assert "<dt>Department</dt><dd>Engineering</dd>" in detail
    assert "Pending until" in detail
    assert 'class="row-actions"' in detail
    detail_body = detail.split('<div class="g g-2">', 1)[1]
    assert "Asia/Kolkata" not in detail_body
    assert "IST" in detail_body

    # 3. Booking slots JSON omits "(N left)" and closed Sunday returns next_open_date
    slots_res = client.get(f"/visitor/companies/north/slots?department_id={eng}&date={book_day.isoformat()}").get_json()
    assert slots_res["tz_short"] == "IST"
    assert all("left" not in s["label"].lower() for s in slots_res["slots"])
    assert any("9:00 AM" == s["label"] for s in slots_res["slots"])

    days_to_sun = (6 - book_day.weekday()) % 7 or 7
    sun = book_day + timedelta(days=days_to_sun)
    sun_res = client.get(f"/visitor/companies/north/slots?department_id={eng}&date={sun.isoformat()}").get_json()
    assert sun_res["is_closed"] is True
    assert sun_res["next_open_date"]

    # 4. Vacancies cards before & after applying
    jobs_before = client.get("/jobs").get_data(as_text=True)
    assert "2 positions open" in jobs_before
    assert "total ·" not in jobs_before and "hired ·" not in jobs_before
    assert f"/visitor/vacancies/{v_filled_id}/apply" not in jobs_before
    assert "is-filled" in jobs_before
    assert "No longer accepting" in jobs_before

    pdf_bytes = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF"
    assert client.post(
        f"/visitor/vacancies/{v_open_id}/apply",
        data={"phone": "+919876543210", "consent": "on", "cv": (io.BytesIO(pdf_bytes), "cv.pdf")},
        content_type="multipart/form-data",
    ).status_code == 302
    jobs_after = client.get("/jobs").get_data(as_text=True)
    assert ">Applied</button>" in jobs_after
