"""Stage 3 Receptionist portal redesign: dashboard, sidebar, desk, filters, schedule, chat shell, and permissions."""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.extensions import db
from app.models import (
    Appointment,
    AppointmentStatus,
    Company,
    CompanyApplication,
    CompanyHoliday,
    CompanyHour,
    Employee,
    JobApplication,
    JobVacancy,
    RecruitmentApplicationStatus,
    VacancyStatus,
    Visit,
    VisitStatus,
    VisitType,
)
from app.security.tenancy import tenant_context
from tests.conftest import login_staff

BASE = "/c/acme/app"


def _seed_reception_workspace(seed, *, can_manage_recruitment=False):
    acme = seed.company("acme", status="active", name="Acme Systems")
    co_app_id = seed.application(acme, "approved")
    seed.staff(acme, "admin@acme.test", "company_admin", name="Ada Admin")
    rec_id = seed.staff(
        acme, None, "receptionist", name="Rita Desk", login_id="desk_rita"
    )
    sales = seed.department(acme, "Sales")
    hr = seed.department(acme, "HR")
    visitor = seed.visitor("vera@visitor.test", full_name="Vera Visitor", phone="+91-9000000001")

    tz_ist = ZoneInfo("Asia/Kolkata")
    today_local = datetime.now(UTC).astimezone(tz_ist).date()
    tomorrow_local = today_local + timedelta(days=1)
    holiday_day = today_local + timedelta(days=4)

    with seed.app.app_context(), tenant_context(acme):
        company = db.session.get(Company, acme)
        company.timezone = "Asia/Kolkata"
        company.close_second_saturdays = True
        co_app = db.session.get(CompanyApplication, co_app_id)
        co_app.country = "India"
        co_app.state_region = "Kerala"
        for dow in range(6):
            db.session.add(
                CompanyHour(
                    company_id=acme,
                    day_of_week=dow,
                    is_open=True,
                    open_time=time(9, 0),
                    close_time=time(17, 0),
                )
            )
        db.session.add(
            CompanyHour(
                company_id=acme,
                day_of_week=6,
                is_open=False,
                open_time=None,
                close_time=None,
            )
        )
        db.session.add(
            CompanyHoliday(company_id=acme, holiday_date=holiday_day, name="Annual Founder Day")
        )

        # Appointments: 1 approved today (expected), 1 pending tomorrow
        appt_today = Appointment(
            company_id=acme,
            visitor_id=visitor,
            department_id=sales,
            reference="APT-STG3001",
            purpose="Quarterly supplier sync",
            scheduled_date=today_local,
            start_time=time(11, 0),
            end_time=time(11, 30),
            starts_at=datetime.combine(today_local, time(5, 30), tzinfo=UTC),
            ends_at=datetime.combine(today_local, time(6, 0), tzinfo=UTC),
            status=AppointmentStatus.APPROVED.value,
        )
        appt_pending = Appointment(
            company_id=acme,
            visitor_id=seed.visitor("paul@visitor.test", full_name="Paul Pending"),
            department_id=hr,
            reference="APT-STG3002",
            purpose="Interview coordination",
            scheduled_date=tomorrow_local,
            start_time=time(14, 0),
            end_time=time(14, 30),
            starts_at=datetime.combine(tomorrow_local, time(8, 30), tzinfo=UTC),
            ends_at=datetime.combine(tomorrow_local, time(9, 0), tzinfo=UTC),
            status=AppointmentStatus.PENDING.value,
        )
        db.session.add_all([appt_today, appt_pending])

        now_utc = datetime.combine(today_local, time(12, 0), tzinfo=tz_ist).astimezone(UTC)
        visit_ongoing = Visit(
            company_id=acme,
            appointment_id=None,
            visitor_id=None,
            department_id=sales,
            visit_type=VisitType.WALK_IN.value,
            status=VisitStatus.CHECKED_IN.value,
            visitor_name="Wally Ongoing",
            visitor_phone="+91-9888888888",
            purpose="Courier delivery",
            checked_in_at=now_utc - timedelta(minutes=15),
        )
        visit_done = Visit(
            company_id=acme,
            appointment_id=None,
            visitor_id=None,
            department_id=hr,
            visit_type=VisitType.WALK_IN.value,
            status=VisitStatus.CHECKED_OUT.value,
            visitor_name="Wendy Done",
            visitor_email="wendy@example.test",
            purpose="Vendor sample drop",
            checked_in_at=now_utc - timedelta(hours=2),
            checked_out_at=now_utc - timedelta(hours=1, minutes=30),
        )
        db.session.add_all([visit_ongoing, visit_done])

        vac = JobVacancy(
            company_id=acme,
            department_id=hr,
            title="Desk Coordinator",
            location="Kochi",
            employment_type="Full-time",
            description="Front desk role.",
            status=VacancyStatus.PUBLISHED.value,
            published_at=now_utc,
        )
        db.session.add(vac)
        db.session.flush()
        rec_app = JobApplication(
            company_id=acme,
            vacancy_id=vac.id,
            visitor_id=visitor,
            reference="REC-STG3001",
            is_general_interest=False,
            applicant_name="Vera Visitor",
            applicant_email="vera@visitor.test",
            consent_acknowledged=True,
            status=RecruitmentApplicationStatus.RECEIVED.value,
        )
        db.session.add(rec_app)
        db.session.commit()
        appt_today_id = appt_today.id
        appt_pending_id = appt_pending.id
        rec_app_id = rec_app.id

    if can_manage_recruitment:
        adm_c = seed.app.test_client()
        assert login_staff(adm_c, "acme", "admin@acme.test").status_code == 302
        assert (
            adm_c.post(
                f"{BASE}/receptionists/{rec_id}/recruitment-permission",
                data={"enabled": "true"},
            ).status_code
            == 302
        )

    return {
        "company_id": acme,
        "rec_id": rec_id,
        "sales_id": sales,
        "hr_id": hr,
        "today_local": today_local,
        "holiday_day": holiday_day,
        "appt_today_id": appt_today_id,
        "appt_pending_id": appt_pending_id,
        "rec_app_id": rec_app_id,
    }


def test_receptionist_dashboard_kpis_sidebar_and_recruitment_gating(client, seed):
    data = _seed_reception_workspace(seed, can_manage_recruitment=False)
    assert login_staff(client, "acme", login_id="desk_rita", login_role="receptionist").status_code == 302

    # 1. Without recruitment permission: Recruitment hidden in sidebar & dashboard
    html = client.get(f"{BASE}/today").get_data(as_text=True)
    sidebar = html.split("<aside", 1)[1].split("</aside>", 1)[0]
    for label, path in (
        ("Today", f"{BASE}/today"),
        ("Reception desk", f"{BASE}/desk"),
        ("Appointments", f"{BASE}/appointments"),
        ("Visit history", f"{BASE}/visits"),
        ("Departments", f"{BASE}/reception/departments"),
        ("Office schedule", f"{BASE}/reception/schedule"),
        ("Chat history", f"{BASE}/reception/chats"),
    ):
        assert label in sidebar
        assert f'href="{path}"' in sidebar
    assert 'data-open-assistant>AI Assistant</a>' not in sidebar
    assert "AI Assistant" not in sidebar
    assert "Contact Company Admin" not in sidebar
    assert "Recruitment" not in sidebar
    assert "Recruitment" not in html
    assert "Applications needing attention" not in html

    # Real operational KPI tiles & sections
    assert "Today&#39;s appointments" in html or "Today's appointments" in html
    assert "Pending approvals" in html
    assert "Ongoing visits" in html
    assert "Completed visits" in html
    assert "Walk-ins today" in html
    assert "Wally Ongoing" in html
    assert "Wendy Done" in html
    assert "APT-STG3001" in html
    assert "APT-STG3002" in html
    assert "Annual Founder Day" in html
    assert "9:00 AM – 5:00 PM" in html

    # 2. Grant recruitment permission -> Recruitment appears in sidebar + dashboard card + quick action
    adm_c = client.application.test_client()
    assert login_staff(adm_c, "acme", "admin@acme.test").status_code == 302
    assert (
        adm_c.post(
            f"{BASE}/receptionists/{data['rec_id']}/recruitment-permission",
            data={"enabled": "true"},
        ).status_code
        == 302
    )

    rec_html = client.get(f"{BASE}/today").get_data(as_text=True)
    rec_sidebar = rec_html.split("<aside", 1)[1].split("</aside>", 1)[0]
    assert f'href="{BASE}/recruitment"' in rec_sidebar
    assert "Applications needing attention" in rec_html
    assert "Open recruitment" in rec_html

    # Selecting an applicant in recruitment only views details and never creates an Employee record
    select_res = client.get(f"{BASE}/recruitment?tab=applications&selected={data['rec_app_id']}")
    assert select_res.status_code == 200
    assert "REC-STG3001" in select_res.get_data(as_text=True)
    assert seed.read(lambda: db.session.scalar(select(Employee.id)), data["company_id"]) is None


def test_reception_desk_kpis_date_filters_and_visit_duration(client, seed):
    data = _seed_reception_workspace(seed, can_manage_recruitment=False)
    assert login_staff(client, "acme", login_id="desk_rita", login_role="receptionist").status_code == 302

    # Desk renders live KPI strip + Expected chip + separated lookup/walk-in forms
    desk_html = client.get(f"{BASE}/desk").get_data(as_text=True)
    assert "Scheduled today" in desk_html
    assert "Currently inside" in desk_html
    assert "Walk-ins today" in desk_html
    assert "Completed today" in desk_html
    assert "Expected" in desk_html
    assert "Wally Ongoing" in desk_html
    assert "APT-STG3001" in desk_html
    assert "data-qr-scanner" not in desk_html and "QR pass" not in desk_html

    # Appointments date filter works for today vs tomorrow
    today_str = data["today_local"].isoformat()
    tomorrow_str = (data["today_local"] + timedelta(days=1)).isoformat()
    today_appts = client.get(f"{BASE}/appointments?appt_date={today_str}").get_data(as_text=True)
    assert "APT-STG3001" in today_appts
    assert "APT-STG3002" not in today_appts
    tomorrow_appts = client.get(f"{BASE}/appointments?appt_date={tomorrow_str}").get_data(as_text=True)
    assert "APT-STG3002" in tomorrow_appts
    assert "APT-STG3001" not in tomorrow_appts

    # Visit history date filter & duration display
    visits_html = client.get(f"{BASE}/visits?visit_date={today_str}").get_data(as_text=True)
    assert "30 min" in visits_html
    assert "Ongoing" in visits_html
    empty_day = (data["today_local"] - timedelta(days=7)).isoformat()
    empty_visits = client.get(f"{BASE}/visits?visit_date={empty_day}").get_data(as_text=True)
    assert "No visits match" in empty_visits


def test_reception_office_schedule_and_chat_history_shell_and_isolation(client, seed):
    _seed_reception_workspace(seed)
    beta = seed.company("beta", status="active", name="Beta Corp")
    seed.staff(beta, None, "receptionist", name="Bob Desk", login_id="desk_bob")
    assert login_staff(client, "acme", login_id="desk_rita", login_role="receptionist").status_code == 302

    # Read-only Office Schedule shows 12h AM/PM hours, weekly closures, public holidays, and company holidays
    sched_res = client.get(f"{BASE}/reception/schedule")
    assert sched_res.status_code == 200
    sched_html = sched_res.get_data(as_text=True)
    assert "Office schedule" in sched_html
    assert "9:00 AM – 5:00 PM" in sched_html
    assert "Sundays closed" in sched_html
    assert "Second Saturdays closed" in sched_html
    assert "Annual Founder Day" in sched_html
    assert "Kerala, India" in sched_html
    assert "Open unless marked" in sched_html
    assert "<form" not in sched_html.split("<main", 1)[1]

    # Chat history renders real Receptionist Handover & Company Admin inbox
    chat_res = client.get(f"{BASE}/reception/chats")
    assert chat_res.status_code == 200
    chat_html = chat_res.get_data(as_text=True)
    assert "Chat history" in chat_html
    assert "Visitor handover" in chat_html
    assert "Read-only record" in chat_html
    assert "Stage 8.4 planned" not in chat_html

    # Cross-tenant receptionist & Company Admin blocked (403)
    assert client.post("/c/acme/logout").status_code == 302
    assert login_staff(client, "acme", "admin@acme.test").status_code == 302
    assert client.get(f"{BASE}/reception/schedule").status_code == 403
    assert client.get(f"{BASE}/reception/chats").status_code == 403
    assert client.get(f"{BASE}/visits").status_code == 403

    assert client.post("/c/acme/logout").status_code == 302
    assert login_staff(client, "beta", login_id="desk_bob", login_role="receptionist").status_code == 302
    assert client.get(f"{BASE}/reception/schedule").status_code == 403
    assert client.get(f"{BASE}/reception/chats").status_code == 403


def test_phase4_desk_kpis_short_tz_no_offer_table_and_midnight_date_filters(client, app, seed):
    from datetime import date

    from app.models.company import Company
    from app.models.visits import Visit, VisitStatus, VisitType
    from app.services import appointments, visits

    data = _seed_reception_workspace(seed, can_manage_recruitment=True)
    co = data["company_id"]
    sales = data["sales_id"]
    assert login_staff(client, "acme", login_id="desk_rita", login_role="receptionist").status_code == 302

    # 4.1 Reception desk equal cards & short TZ label (no raw Asia/Kolkata or UTC)
    desk_html = client.get(f"{BASE}/desk").get_data(as_text=True)
    assert desk_html.count("desk-stat-card") == 4
    assert "(IST)" in desk_html
    assert "Asia/Kolkata" not in desk_html

    # 4.3 & 4.4 No recruitment offer notification table on receptionist overview; no AI/Contact sidebar links
    today_html = client.get(f"{BASE}/today").get_data(as_text=True)
    sidebar = today_html.split("<aside", 1)[1].split("</aside>", 1)[0]
    assert "AI Assistant" not in sidebar
    assert "Contact Company Admin" not in sidebar
    assert "Recruitment offer notifications" not in today_html

    # 4.2 Midnight boundary across 31 Dec -> 1 Jan in Asia/Kolkata:
    # 2026-12-31 18:45 UTC == 2027-01-01 00:15 AM IST (already Jan 1 in India, still Dec 31 in UTC!)
    jan1_ist_in_utc = datetime(2026, 12, 31, 18, 45, tzinfo=UTC)
    dec31_ist_in_utc = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)  # 2026-12-31 5:30 PM IST
    vis_id = seed.visitor("midnight@visitor.test", full_name="Midnight Guest")

    with app.app_context(), tenant_context(co):
        db.session.add_all(
            [
                Visit(
                    company_id=co,
                    department_id=sales,
                    visit_type=VisitType.WALK_IN.value,
                    status=VisitStatus.CHECKED_OUT.value,
                    visitor_name="Dec 31 Walkin",
                    purpose="Year end delivery",
                    checked_in_at=dec31_ist_in_utc,
                    checked_out_at=dec31_ist_in_utc + timedelta(minutes=20),
                ),
                Visit(
                    company_id=co,
                    department_id=sales,
                    visit_type=VisitType.WALK_IN.value,
                    status=VisitStatus.CHECKED_OUT.value,
                    visitor_name="Jan 1 Midnight Walkin",
                    purpose="New Year greeting",
                    checked_in_at=jan1_ist_in_utc,
                    checked_out_at=jan1_ist_in_utc + timedelta(minutes=15),
                ),
                Appointment(
                    company_id=co,
                    visitor_id=vis_id,
                    department_id=sales,
                    reference="APT-NYE31",
                    purpose="Dec 31 review",
                    scheduled_date=date(2026, 12, 31),
                    start_time=time(17, 0),
                    end_time=time(17, 30),
                    starts_at=dec31_ist_in_utc,
                    ends_at=dec31_ist_in_utc + timedelta(minutes=30),
                    status=AppointmentStatus.APPROVED.value,
                ),
                Appointment(
                    company_id=co,
                    visitor_id=vis_id,
                    department_id=sales,
                    reference="APT-NYD01",
                    purpose="Jan 1 kickoff",
                    scheduled_date=date(2027, 1, 1),
                    start_time=time(9, 0),
                    end_time=time(9, 30),
                    starts_at=datetime(2027, 1, 1, 3, 30, tzinfo=UTC),
                    ends_at=datetime(2027, 1, 1, 4, 0, tzinfo=UTC),
                    status=AppointmentStatus.APPROVED.value,
                ),
            ]
        )
        db.session.commit()

        dec31_visits, _, _, _ = visits.list_visit_history(
            co, visit_date=date(2026, 12, 31), timezone_name="Asia/Kolkata"
        )
        assert [v.visitor_name for v in dec31_visits] == ["Dec 31 Walkin"]
        jan1_visits, _, _, _ = visits.list_visit_history(
            co, visit_date=date(2027, 1, 1), timezone_name="Asia/Kolkata"
        )
        assert [v.visitor_name for v in jan1_visits] == ["Jan 1 Midnight Walkin"]

        comp = db.session.get(Company, co)
        wk = appointments.week_schedule(comp, "2026-12-31")
        by_iso = {d["date"].isoformat(): [a.reference for a in d["appointments"]] for d in wk["days"]}
        assert "APT-NYE31" in by_iso.get("2026-12-31", [])
        assert "APT-NYD01" in by_iso.get("2027-01-01", [])

        today_rows, _, _, _ = appointments.list_company_appointments(
            co, scope="today", today_local=date(2027, 1, 1)
        )
        assert [a.reference for a in today_rows] == ["APT-NYD01"]
        up_rows, _, _, _ = appointments.list_company_appointments(
            co, scope="upcoming", today_local=date(2026, 12, 31)
        )
        refs = {a.reference for a in up_rows}
        assert "APT-NYE31" in refs and "APT-NYD01" in refs

    # HTTP filters also honour scope=today and scope=upcoming cleanly
    assert client.get(f"{BASE}/appointments?scope=today").status_code == 200
    assert client.get(f"{BASE}/appointments?scope=upcoming").status_code == 200
    visits_jan1 = client.get(f"{BASE}/visits?visit_date=2027-01-01").get_data(as_text=True)
    assert "Jan 1 Midnight Walkin" in visits_jan1 and "Dec 31 Walkin" not in visits_jan1
