"""Stage 2 Company Admin portal redesign: overview, calendar, public holidays, and recruitment history."""
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select

from app.extensions import db
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Company,
    CompanyApplication,
    CompanyHoliday,
    Department,
    Employee,
    JobApplication,
    JobVacancy,
    RecruitmentApplicationStatus,
    VacancyStatus,
)
from app.security.tenancy import tenant_context
from tests.conftest import login_staff

BASE = "/c/acme/app"


def _seed_admin_workspace(seed, *, country="India", state_region="Kerala"):
    acme = seed.company("acme", name="Acme Systems")
    seed.staff(acme, "admin@acme.test", "company_admin", name="Ada Admin")
    seed.staff(acme, "desk@acme.test", "receptionist", name="Rita Desk")
    sales = seed.department(acme, "Sales")
    hr = seed.department(acme, "HR")
    seed.employee(acme, sales, "Older Employee", employee_code="EMP-001")
    emp2 = seed.employee(acme, hr, "Newer Employee", employee_code="EMP-002")
    visitor = seed.visitor("vera@visitor.test", full_name="Vera Visitor")
    app_id = seed.application(acme, status="approved")

    with seed.app.app_context(), tenant_context(acme):
        company = db.session.get(Company, acme)
        company.timezone = "Asia/Kolkata"
        company.close_second_saturdays = True
        co_app = db.session.get(CompanyApplication, app_id)
        co_app.country = country
        co_app.state_region = state_region
        db.session.get(Department, sales).manual_employee_count = 4

        emp2_row = db.session.get(Employee, emp2)
        emp2_row.created_at = emp2_row.created_at + timedelta(hours=2)

        vac = JobVacancy(
            company_id=acme,
            department_id=hr,
            title="Reception Coordinator",
            location="Kochi",
            employment_type="Full-time",
            description="Front-desk coordination role.",
            status=VacancyStatus.PUBLISHED.value,
            published_at=datetime.now(UTC),
        )
        db.session.add(vac)
        db.session.flush()

        app_pending = JobApplication(
            company_id=acme,
            vacancy_id=vac.id,
            visitor_id=visitor,
            reference="REC-STG2001",
            is_general_interest=False,
            applicant_name="Vera Visitor",
            applicant_email="vera@visitor.test",
            consent_acknowledged=True,
            status=RecruitmentApplicationStatus.IN_REVIEW.value,
        )
        app_closed = JobApplication(
            company_id=acme,
            vacancy_id=vac.id,
            visitor_id=seed.visitor("hana@visitor.test", full_name="Hana Hired"),
            reference="REC-STG2002",
            is_general_interest=False,
            applicant_name="Hana Hired",
            applicant_email="hana@visitor.test",
            consent_acknowledged=True,
            status=RecruitmentApplicationStatus.NOT_SELECTED.value,
            closed_at=datetime.now(UTC),
        )
        db.session.add_all([app_pending, app_closed])

        future_day = date.today() + timedelta(days=5)
        appt = Appointment(
            company_id=acme,
            visitor_id=visitor,
            department_id=sales,
            reference="APT-STG2001",
            purpose="Quarterly partner review",
            scheduled_date=future_day,
            start_time=time(10, 0),
            end_time=time(10, 30),
            starts_at=datetime.combine(future_day, time(10, 0), tzinfo=UTC),
            ends_at=datetime.combine(future_day, time(10, 30), tzinfo=UTC),
            status=AppointmentStatus.PENDING.value,
        )
        db.session.add(appt)
        db.session.add(
            AuditLog(
                company_id=acme,
                actor_audience="staff",
                action="department.created",
                target_type="department",
                target_id=str(sales),
            )
        )
        db.session.commit()
    return acme, sales, hr, vac, appt


def test_company_admin_overview_cards_pipeline_and_sidebar_contract(client, seed):
    _seed_admin_workspace(seed)
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302

    res = client.get(f"{BASE}/overview")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    # Sidebar uses Hours & holidays (no calendar) and Employees & Departments; excludes Visit History & Daily work
    sidebar = html.split("<aside", 1)[1].split("</aside>", 1)[0]
    assert f'href="{BASE}/hours"' in sidebar
    assert "Hours &amp; holidays" in sidebar
    assert "Calendar" not in sidebar
    assert "Daily work" not in sidebar
    assert f'href="{BASE}/employees"' not in sidebar
    assert f'href="{BASE}/visits"' not in sidebar

    # Clickable KPI cards & real Employee record counts
    for href in (
        f"{BASE}/departments",
        f"{BASE}/employees",
        f"{BASE}/receptionists",
        f"{BASE}/appointments",
        f"{BASE}/appointments?status=Pending",
        f"{BASE}/recruitment?tab=vacancies",
    ):
        assert f'href="{href}"' in html

    assert "2 employee directory records" in html
    assert "2 active" in html

    # Recruitment pipeline, unified Holidays & Office schedule, upcoming events, recent activity
    assert f'href="{BASE}/recruitment?tab=applications&amp;status=In+review"' in html
    assert f'href="{BASE}/recruitment?tab=applications&amp;status=Not+selected"' in html
    assert "Holidays &amp; office schedule" in html
    assert "Manage hours &amp; holidays" in html
    assert "Open calendar" not in html
    assert "Upcoming events" in html
    assert "Vera Visitor" in html
    assert "Recent activity" in html
    assert "Department added" in html

    # Strict Admin boundaries: no Visit History access, read-only appointments
    assert client.get(f"{BASE}/visits").status_code == 403
    appt_page = client.get(f"{BASE}/appointments")
    assert appt_page.status_code == 200
    appt_html = appt_page.get_data(as_text=True)
    assert "APT-STG2001" in appt_html
    assert "/approve" not in appt_html and "/reject" not in appt_html


def test_company_calendar_monthly_grid_holidays_and_company_closures(client, seed):
    acme, _, _, _, _ = _seed_admin_workspace(seed, country="India", state_region="Kerala")
    beta = seed.company("beta", name="Beta Corp")
    seed.staff(beta, "admin@beta.test", "company_admin")
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302

    # Full Mon-Sun monthly grid for April 2026 shows Vishu (Kerala) and Second Saturday (Apr 11)
    cal_res = client.get(f"{BASE}/calendar?month=2026-04")
    assert cal_res.status_code == 200
    cal_html = cal_res.get_data(as_text=True)
    for weekday in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"):
        assert f'<div class="calhead" role="columnheader">{weekday}</div>' in cal_html
    assert f'href="{BASE}/calendar?month=2026-03"' in cal_html
    assert f'href="{BASE}/calendar?month=2026-05"' in cal_html
    assert f'href="{BASE}/hours"' in cal_html
    assert "Second Saturday · Closed" in cal_html
    assert "Sunday · Closed" in cal_html
    assert "Vishu" in cal_html
    assert "Kerala, India" in cal_html
    assert "Public holidays are informational only" in cal_html

    # Company Admin adds and deletes a company closure returning directly to calendar
    add_res = client.post(
        f"{BASE}/hours/holidays",
        data={"holiday_date": "2026-04-20", "holiday_name": "Annual townhall", "return_to": "calendar"},
        follow_redirects=True,
    )
    assert add_res.status_code == 200
    assert "Annual townhall" in add_res.get_data(as_text=True)
    apr_html = client.get(f"{BASE}/calendar?month=2026-04").get_data(as_text=True)
    assert "Annual townhall · Company closed" in apr_html

    # Cross-company holiday delete cannot touch Acme closure
    with seed.app.app_context(), tenant_context(acme):
        holiday_id = db.session.scalar(
            select(CompanyHoliday.id).where(CompanyHoliday.name == "Annual townhall")
        )
    assert holiday_id is not None

    assert client.post("/c/acme/logout").status_code == 302
    assert login_staff(client, "acme", login_id="desk", login_role="receptionist").status_code == 302
    assert client.get(f"{BASE}/calendar").status_code == 403

    assert client.post("/c/acme/logout").status_code == 302
    assert login_staff(client, "beta", "admin@beta.test").status_code == 302
    assert (
        client.post(f"/c/beta/app/hours/holidays/{holiday_id}/delete", data={"return_to": "calendar"}).status_code
        == 404
    )

    assert client.post("/c/beta/logout").status_code == 302
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302
    del_res = client.post(
        f"{BASE}/hours/holidays/{holiday_id}/delete",
        data={"return_to": "calendar"},
        follow_redirects=True,
    )
    assert del_res.status_code == 200
    assert "Annual townhall" not in client.get(f"{BASE}/calendar?month=2026-04").get_data(as_text=True)


def test_recruitment_history_tab_and_employee_directory_joined_column(client, seed):
    _seed_admin_workspace(seed)
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302

    rec_hist = client.get(f"{BASE}/recruitment?tab=history")
    assert rec_hist.status_code == 200
    hist_html = rec_hist.get_data(as_text=True)
    assert "REC-STG2002" in hist_html
    assert "Hana Hired" in hist_html
    assert "REC-STG2001" not in hist_html

    rec_filtered = client.get(f"{BASE}/recruitment?tab=applications&status=In+review")
    assert rec_filtered.status_code == 200
    filt_html = rec_filtered.get_data(as_text=True)
    assert "REC-STG2001" in filt_html
    assert "REC-STG2002" not in filt_html

    emp_res = client.get(f"{BASE}/employees")
    assert emp_res.status_code == 200
    emp_html = emp_res.get_data(as_text=True)
    assert "<th>Joined</th>" in emp_html
    assert "Newer Employee" in emp_html and "Older Employee" in emp_html


def test_phase3_admin_white_cards_receptionist_employee_sync_and_holiday_presets(client, app, seed):
    from app.models.accounts import StaffUser
    from app.models.directory import Employee

    acme, _, _, _, _ = _seed_admin_workspace(seed, country="India", state_region="Kerala")
    sales_id = seed.read(
        lambda: db.session.scalar(select(Department.id).where(Department.name == "Sales")),
        company_id=acme,
    )
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302

    # 3.1 Crisp white metric cards on Admin overview
    ov_html = client.get(f"{BASE}/overview").get_data(as_text=True)
    assert 'class="panel stat-card"' in ov_html
    assert 'class="panel panel-sage stat-card"' not in ov_html
    assert 'class="panel panel-blue stat-card"' not in ov_html

    # 3.2 Creating receptionist creates linked active Employee; disable/enable syncs Employee.is_active
    created_res = client.post(
        f"{BASE}/receptionists/create",
        data={
            "full_name": "Nina Frontdesk",
            "login_id": "nina_desk",
            "department_id": str(sales_id),
            "password": "ReceptionistPass!99",
            "confirm_password": "ReceptionistPass!99",
        },
    )
    assert created_res.status_code == 200
    assert "Nina Frontdesk" in created_res.get_data(as_text=True)

    with app.app_context(), tenant_context(acme):
        nina_user = db.session.scalar(
            select(StaffUser).where(StaffUser.company_id == acme, StaffUser.login_id == "nina_desk")
        )
        assert nina_user is not None
        nina_emp = db.session.scalar(
            select(Employee).where(Employee.company_id == acme, Employee.staff_user_id == nina_user.id)
        )
        assert nina_emp is not None
        assert nina_emp.is_active is True
        assert nina_emp.department_id == sales_id
        nina_id = nina_user.id

    emp_list_html = client.get(f"{BASE}/employees").get_data(as_text=True)
    assert "Nina Frontdesk" in emp_list_html and "Linked account" in emp_list_html

    assert client.post(f"{BASE}/receptionists/{nina_id}/disable").status_code == 302
    assert seed.read(lambda: db.session.scalar(select(Employee.is_active).where(Employee.staff_user_id == nina_id)), company_id=acme) is False

    assert client.post(f"{BASE}/receptionists/{nina_id}/enable").status_code == 302
    assert seed.read(lambda: db.session.scalar(select(Employee.is_active).where(Employee.staff_user_id == nina_id)), company_id=acme) is True

    # Backfill CLI idempotently links legacy receptionists without linked Employee rows
    runner = app.test_cli_runner()
    res1 = runner.invoke(args=["backfill-receptionist-employees"])
    assert res1.exit_code == 0 and "1 created" in res1.output
    res2 = runner.invoke(args=["backfill-receptionist-employees"])
    assert res2.exit_code == 0 and "0 created" in res2.output

    # 3.4 Hours & holidays presets + readable date flash
    hours_html = client.get(f"{BASE}/hours").get_data(as_text=True)
    assert "data-holiday-preset" in hours_html
    assert "Closed on the second Saturday" in hours_html
    assert "Customise individual days" in hours_html

    hol_res = client.post(
        f"{BASE}/hours/holidays",
        data={"holiday_date": "2027-01-26", "holiday_name": "Republic Day"},
        follow_redirects=True,
    )
    assert hol_res.status_code == 200
    assert "26 Jan 2027" in hol_res.get_data(as_text=True)
