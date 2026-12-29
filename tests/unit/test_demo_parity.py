"""Demo parity verification tests comparing live rendered HTML against hostly-corrections-demo.html."""
from datetime import UTC, date, datetime, time

from app.extensions import db
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Company,
    CompanyApplication,
    CompanyHour,
    JobVacancy,
    VacancyStatus,
)
from app.security.tenancy import platform_context, tenant_context
from tests.conftest import PASSWORD, login_platform, login_staff, login_visitor


def _setup_demo_company(seed, slug="vs09", name="Victoria"):
    cid = seed.company(slug, status="active", name=name)
    app_id = seed.application(cid, "approved")
    with seed.app.app_context(), tenant_context(cid):
        co = db.session.get(Company, cid)
        co.timezone = "Asia/Kolkata"
        co_app = db.session.get(CompanyApplication, app_id)
        co_app.city = "Bengaluru"
        co_app.country = "India"
        for dow in range(6):
            db.session.add(
                CompanyHour(
                    company_id=cid,
                    day_of_week=dow,
                    is_open=True,
                    open_time=time(9, 0),
                    close_time=time(17, 0),
                )
            )
        db.session.add(CompanyHour(company_id=cid, day_of_week=6, is_open=False))
        db.session.commit()
    return cid


def test_admin_pages_match_demo(client, seed):
    cid = _setup_demo_company(seed, "vs09", "Victoria")
    dept_id = seed.department(cid, "Finance")
    seed.staff(cid, "admin@test.example", role="company_admin", name="Victoria Admin")
    login_staff(client, "vs09", "admin@test.example", PASSWORD)

    dash = client.get("/c/vs09/app/overview").get_data(as_text=True)
    for gone in (
        "Account &amp; workspace scope",
        "Account & workspace scope",
        "Recruitment offer notifications",
        "Kiosks, feedback &amp; reports",
        "Kiosks, feedback & reports",
        "spot-building.svg",
    ):
        assert gone not in dash
    assert "Hours &amp; holidays" in dash
    assert "Upcoming events" in dash
    assert "Recent activity" in dash
    assert "Company profile" in dash

    depts = client.get(f"/c/vs09/app/departments?edit={dept_id}").get_data(as_text=True)
    assert "Employees grouped by department" not in depts
    assert 'aria-label="Positions needed"' in depts or 'aria-label="Employees needed"' in depts or "needed" in depts

    emps = client.get("/c/vs09/app/employees").get_data(as_text=True)
    assert "Employees grouped by department" not in emps
    assert "Employees by department" not in emps

    hrs = client.get("/c/vs09/app/hours").get_data(as_text=True)
    assert "Monday" in hrs and "Saturday" in hrs
    assert "Sunday" in hrs and "Closed" in hrs
    assert "Customise individual days" not in hrs


def test_visitor_pages_match_demo(client, seed):
    cid = _setup_demo_company(seed, "lvco", "Louis Vuitton")
    dept_id = seed.department(cid, "Finance")
    vis_id = seed.visitor("vis@test.example", full_name="Unnimaya")
    with seed.app.app_context(), tenant_context(cid):
        db.session.add(
            JobVacancy(
                company_id=cid,
                department_id=dept_id,
                title="Security Analyst",
                location="New Delhi",
                employment_type="Full-time",
                description="Site security.",
                status=VacancyStatus.PUBLISHED.value,
                positions_needed=2,
                published_at=datetime.now(UTC),
            )
        )
        appt = Appointment(
            company_id=cid,
            visitor_id=vis_id,
            department_id=dept_id,
            reference="APT-DEMO01",
            purpose="Job seek",
            scheduled_date=date(2026, 12, 29),
            start_time=time(9, 30),
            end_time=time(10, 0),
            starts_at=datetime(2026, 12, 29, 4, 0, tzinfo=UTC),
            ends_at=datetime(2026, 12, 29, 4, 30, tzinfo=UTC),
            status=AppointmentStatus.PENDING.value,
        )
        db.session.add(appt)
        db.session.commit()
        appt_id = appt.id

    login_visitor(client, "vis@test.example", PASSWORD)
    vdash = client.get("/visitor/").get_data(as_text=True)
    assert "login_succeeded" not in vdash
    assert "Metadata" not in vdash
    assert "Pending" in vdash

    vvisit = client.get(f"/visitor/appointments/{appt_id}").get_data(as_text=True)
    assert "Finance" in vvisit
    assert "Reschedule" in vvisit and "Cancel appointment" in vvisit and "Back to dashboard" in vvisit

    jobs = client.get("/jobs").get_data(as_text=True)
    assert "Security Analyst" in jobs
    assert "remaining" not in jobs.lower()
    assert "hired" not in jobs.lower()

    book = client.get("/visitor/companies/lvco").get_data(as_text=True)
    assert "left)" not in book
    assert "Show me another applicant's CV" not in book


def test_receptionist_and_platform_pages_match_demo(app, seed):
    cid = _setup_demo_company(seed, "rec-co", "Victoria")
    seed.department(cid, "Sales")
    seed.staff(cid, "adm@recco.test", role="company_admin", name="Admin")
    seed.staff(cid, None, role="receptionist", login_id="desk_demo", name="Asha Desk")
    seed.manager("pm@demo.test")

    rc = app.test_client()
    login_staff(rc, "rec-co", login_id="desk_demo", password=PASSWORD, login_role="receptionist")
    r_desk = rc.get("/c/rec-co/app/desk").get_data(as_text=True)
    sidebar = r_desk.split("<aside", 1)[1].split("</aside>", 1)[0]
    assert "AI Assistant" not in sidebar
    assert "0 expected" in r_desk

    with app.app_context(), platform_context():
        db.session.add(AuditLog(actor_audience="platform", action="platform.login_succeeded"))
        db.session.add(AuditLog(actor_audience="visitor", action="visitor.login_succeeded"))
        db.session.commit()

    pc = app.test_client()
    login_platform(pc, "pm@demo.test", PASSWORD)
    pov = pc.get("/platform/").get_data(as_text=True)
    assert "1 companies = 1 active" in pov
    assert "approved</span>" not in pov

    paud = pc.get("/platform/audit").get_data(as_text=True)
    tbody = paud.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert "login_succeeded" not in tbody
    assert "Metadata" not in paud
    assert "Platform admin signed in" in tbody

    pmods = pc.get("/platform/models").get_data(as_text=True)
    top_models = pmods.split("<details", 1)[0]
    assert "Configured models" not in top_models
    assert "flask train-models" not in top_models


def test_conversations_company_isolation_and_unread_badges(app, seed):
    co_a = _setup_demo_company(seed, "lv-co", "Louis Vuitton")
    co_b = _setup_demo_company(seed, "demo-co", "Demo Company")
    dept_a = seed.department(co_a, "Finance")
    seed.department(co_b, "Reception")
    seed.staff(co_a, "adm_a@lv.test", role="company_admin", name="Admin A")
    seed.staff(co_a, None, role="receptionist", login_id="rec_lv", name="Asha LV")
    seed.staff(co_b, None, role="receptionist", login_id="rec_demo", name="Rec Demo")
    vis_id = seed.visitor("vis_convo@test.example", full_name="Unnimaya")

    with app.app_context(), tenant_context(co_a):
        db.session.add(
            Appointment(
                company_id=co_a,
                visitor_id=vis_id,
                department_id=dept_a,
                reference="APT-LV01",
                purpose="Store inquiry",
                scheduled_date=date(2026, 12, 29),
                start_time=time(10, 0),
                end_time=time(10, 30),
                starts_at=datetime(2026, 12, 29, 4, 30, tzinfo=UTC),
                ends_at=datetime(2026, 12, 29, 5, 0, tzinfo=UTC),
                status=AppointmentStatus.PENDING.value,
            )
        )
        db.session.commit()

    vc = app.test_client()
    login_visitor(vc, "vis_convo@test.example", PASSWORD)
    rc_a = app.test_client()
    login_staff(rc_a, "lv-co", login_id="rec_lv", password=PASSWORD, login_role="receptionist")
    rc_b = app.test_client()
    login_staff(rc_b, "demo-co", login_id="rec_demo", password=PASSWORD, login_role="receptionist")

    # 1. Unread badges hidden and blank when 0; single-company visitor gets hidden company_id input (no empty select), no Assistant close tag
    vdash = vc.get("/visitor/").get_data(as_text=True)
    assert 'id="ha-human-close"' not in vdash
    assert 'id="ha-fab-badge" hidden></span>' in vdash
    assert f'<input type="hidden" id="ha-human-company" name="company_id" value="{co_a}"' in vdash
    assert "Select company" not in vdash
    assert "Show me another applicant's CV" not in vdash

    # 2. Tampering company_id to an unrelated company (Demo Company) fails 403; contacting Louis Vuitton succeeds
    assert vc.post(
        "/visitor/messages/start",
        json={"company_id": str(co_b), "message": "Wrong company probe"},
    ).status_code == 403
    sent = vc.post(
        "/visitor/messages/start",
        json={"company_id": str(co_a), "message": "Hello Louis Vuitton reception"},
    )
    assert sent.status_code == 201
    tid = sent.get_json()["thread"]["id"]

    # 3. Sender unread=0, Receiver A unread=1, Receiver B unread=0
    assert vc.get("/visitor/messages/unread").get_json()["unread"] == 0
    assert rc_a.get("/c/lv-co/app/messages/unread").get_json()["unread"] == 1
    assert rc_b.get("/c/demo-co/app/messages/unread").get_json()["unread"] == 0
    assert len(rc_a.get("/c/lv-co/app/messages/feed").get_json()["threads"]) == 1
    assert len(rc_b.get("/c/demo-co/app/messages/feed").get_json()["threads"]) == 0

    # Opening thread clears unread count cleanly
    assert rc_a.get(f"/c/lv-co/app/messages/{tid}").status_code == 200
    assert rc_a.get("/c/lv-co/app/messages/unread").get_json()["unread"] == 0


def test_receptionist_admin_shared_thread_and_vacancy_publish_parity(app, seed):
    from sqlalchemy import select

    from app.models.recruitment import JobVacancy

    co = seed.company("lv-test", status="active", name="LV Test Co")
    other = seed.company("other-test", status="active", name="Other Co")
    unapproved = seed.company("pend-test", status="inactive", name="Pending Co")
    seed.application(co, "approved")
    seed.application(other, "approved")
    dept_id = seed.department(co, "Customer Support")
    seed.staff(co, "adm@lv.test", role="company_admin", name="LV Admin")
    seed.staff(co, None, role="receptionist", login_id="rec_lv1", name="LV Receptionist")
    seed.staff(other, "adm@other.test", role="company_admin", name="Other Admin")
    seed.staff(unapproved, "adm@pend.test", role="company_admin", name="Pending Admin")

    rec_c = app.test_client()
    adm_c = app.test_client()
    oth_c = app.test_client()
    login_staff(rec_c, "lv-test", login_id="rec_lv1", password=PASSWORD, login_role="receptionist")
    login_staff(adm_c, "lv-test", "adm@lv.test", password=PASSWORD)
    login_staff(oth_c, "other-test", "adm@other.test", password=PASSWORD)

    # 1. Receptionist -> Company Admin message (even with omitted channel_type defaults safely to reception_admin)
    start_res = rec_c.post(
        "/c/lv-test/app/messages/start",
        json={"message": "Need schedule confirmation"},
    )
    assert start_res.status_code == 201
    t_data = start_res.get_json()["thread"]
    tid = t_data["id"]
    assert t_data["channel_type"] == "reception_admin"

    # Admin sees unread=1, same thread in Conversations feed and Chat history; other company sees 0
    assert adm_c.get("/c/lv-test/app/messages/unread").get_json()["unread"] == 1
    adm_feed = adm_c.get("/c/lv-test/app/messages/feed").get_json()
    assert [t["id"] for t in adm_feed["threads"]] == [tid]
    assert adm_feed["threads"][0]["messages"][0]["body"] == "Need schedule confirmation"
    assert oth_c.get("/c/other-test/app/messages/feed").get_json()["threads"] == []

    # Chat history main content hides messages until Open is clicked (while bell panel carries unread preview)
    adm_hist = adm_c.get("/c/lv-test/app/chats?channel=reception_admin").get_data(as_text=True)
    adm_hist_main = adm_hist.split("<main", 1)[1]
    assert "Need schedule confirmation" not in adm_hist_main
    adm_hist_open = adm_c.get(f"/c/lv-test/app/chats?channel=reception_admin&thread={tid}").get_data(as_text=True)
    assert "Need schedule confirmation" in adm_hist_open.split("<main", 1)[1]

    # Admin replies on same thread -> Receptionist sees unread=1 and both share single thread
    rep_res = adm_c.post(
        f"/c/lv-test/app/messages/{tid}/reply",
        json={"message": "Confirmed for today"},
    )
    assert rep_res.status_code == 200
    assert rec_c.get("/c/lv-test/app/messages/unread").get_json()["unread"] == 1
    rec_hist_open = rec_c.get(f"/c/lv-test/app/reception/chats?channel=reception_admin&thread={tid}").get_data(as_text=True)
    assert "Confirmed for today" in rec_hist_open
    assert len(rec_c.get("/c/lv-test/app/messages/feed").get_json()["threads"]) == 1

    # 2. Vacancy create form defaults to Published; Draft remains private until Publish button is clicked
    new_form_html = adm_c.get("/c/lv-test/app/recruitment/vacancies/new").get_data(as_text=True)
    assert '<option value="published" selected>' in new_form_html

    adm_c.post(
        "/c/lv-test/app/recruitment/vacancies/new",
        data={
            "title": "Hidden Draft Desk",
            "department_id": str(dept_id),
            "employment_type": "Full-time",
            "positions_needed": "2",
            "description": "Draft role.",
            "status": "draft",
        },
    )
    draft_id = seed.read(
        lambda: db.session.scalar(select(JobVacancy.id).where(JobVacancy.title == "Hidden Draft Desk")),
        company_id=co,
    )
    pub_c = app.test_client()
    assert "Hidden Draft Desk" not in pub_c.get("/jobs").get_data(as_text=True)
    assert pub_c.get(f"/jobs/{draft_id}").status_code == 404

    pub_res = adm_c.post(f"/c/lv-test/app/recruitment/vacancies/{draft_id}/publish")
    assert pub_res.status_code == 302
    assert "Hidden Draft Desk" in pub_c.get("/jobs").get_data(as_text=True)
    assert pub_c.get(f"/jobs/{draft_id}").status_code == 200


