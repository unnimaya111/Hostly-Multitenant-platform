"""Stage 10 final presentation-critical integration and workflow verification tests."""
import io
import re
from datetime import UTC, date, datetime, time

from sqlalchemy import select

from app import create_app
from app.extensions import db
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Company,
    CompanyApplication,
    CompanyHour,
    Employee,
    JobApplication,
    JobVacancy,
    VacancyStatus,
)
from app.security.tenancy import platform_context, tenant_context
from tests.conftest import PASSWORD, login_platform, login_staff, login_visitor

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _seed_ist_company(seed, slug="lagoon-test", name="Lagoon Test Co"):
    cid = seed.company(slug, status="active", name=name)
    app_id = seed.application(cid, status="approved")
    with seed.app.app_context(), tenant_context(cid):
        co = db.session.get(Company, cid)
        co.timezone = "Asia/Kolkata"
        co.close_second_saturdays = True
        co_app = db.session.get(CompanyApplication, app_id)
        co_app.city = "Bengaluru"
        co_app.state_region = "Karnataka"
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


def test_stage10_homepage_7_prompts_and_concise_vacancy_answers(client, seed):
    co = _seed_ist_company(seed, "fin-co", "Finance Co")
    fin_dept = seed.department(co, "Finance")
    eng_dept = seed.department(co, "Engineering")
    with seed.app.app_context(), tenant_context(co):
        db.session.add_all(
            [
                JobVacancy(
                    company_id=co,
                    department_id=fin_dept,
                    title="Junior Accountant",
                    location="Bengaluru",
                    employment_type="Full-time",
                    description="Accounts and tax compliance.",
                    status=VacancyStatus.PUBLISHED.value,
                    positions_needed=2,
                    published_at=datetime.now(UTC),
                ),
                JobVacancy(
                    company_id=co,
                    department_id=eng_dept,
                    title="Platform Engineer",
                    location="Bengaluru",
                    employment_type="Full-time",
                    description="Backend engineering role.",
                    status=VacancyStatus.PUBLISHED.value,
                    positions_needed=1,
                    published_at=datetime.now(UTC),
                ),
            ]
        )
        db.session.commit()

    r1 = client.post("/assistant/message", json={"message": "What vacancies are available?"}).get_json()
    assert "Junior Accountant" in r1["reply"] and "Platform Engineer" in r1["reply"]
    assert any(l["label"] == "See all vacancies" for l in r1.get("nav_links", []))

    r2 = client.post("/assistant/message", json={"message": "Are there any jobs in Finance?"}).get_json()
    assert "Junior Accountant" in r2["reply"]
    assert "Platform Engineer" not in r2["reply"]

    r3 = client.post("/assistant/message", json={"message": "How do I apply for a vacancy?"}).get_json()
    assert "To apply for a vacancy:" in r3["reply"]
    assert any("Jobs" in l["label"] for l in r3.get("nav_links", []))

    r4 = client.post("/assistant/message", json={"message": "How do I book an appointment?"}).get_json()
    assert "To book a visit:" in r4["reply"]
    assert any(l["label"] == "Visitor sign in" for l in r4.get("nav_links", []))

    r5 = client.post("/assistant/message", json={"message": "What are the available appointment times?"}).get_json()
    assert "Finance Co" in r5["reply"] and "IST" in r5["reply"]
    assert "left)" not in r5["reply"]

    r6 = client.post("/assistant/message", json={"message": "How do I register my company?"}).get_json()
    assert "To register a company:" in r6["reply"]
    assert any(l["url"] == "/register" for l in r6.get("nav_links", []))

    r7 = client.post("/assistant/message", json={"message": "How do I contact the receptionist?"}).get_json()
    assert "Visitor" in r7["reply"]
    assert any("Sign In" in l["label"] for l in r7.get("nav_links", []))


def test_stage10_visitor_reception_live_messaging_unread_and_role_scopes(app, client, seed):
    co = _seed_ist_company(seed, "comm-co", "Comm Co")
    seed.staff(co, "admin@comm.test", "company_admin", name="Admin Comm")
    seed.staff(co, None, "receptionist", name="Rec Comm", login_id="rec_comm")
    seed.visitor("vis@comm.test", full_name="Visitor One")
    seed.manager("pm@comm.test")

    vc = app.test_client()
    assert login_visitor(vc, "vis@comm.test", PASSWORD).status_code == 302
    rc = app.test_client()
    assert login_staff(rc, "comm-co", login_id="rec_comm", password=PASSWORD, login_role="receptionist").status_code == 302
    ac = app.test_client()
    assert login_staff(ac, "comm-co", "admin@comm.test").status_code == 302
    pc = app.test_client()
    assert login_platform(pc, "pm@comm.test").status_code == 302

    # Visitor starts message -> receives complete feed thread payload
    start = vc.post(
        "/visitor/messages/start",
        json={"company_slug": "comm-co", "message": "Is reception open now?"},
    )
    assert start.status_code == 201
    t = start.get_json()["thread"]
    tid = t["id"]
    assert t["reply_url"] == f"/visitor/messages/{tid}/reply"
    assert t["detail_url"] == f"/visitor/messages/{tid}"
    assert t["messages"][-1]["is_me"] is True

    # Receptionist sees unread indicator, bell notice, and NO company selector in assistant HTML
    rec_today = rc.get("/c/comm-co/app/today").get_data(as_text=True)
    assert "has-unread" in rec_today
    assert 'id="ha-human-company-wrap"' not in rec_today
    assert 'id="ha-human-refresh"' not in rec_today
    assert "Open full chat history" not in rec_today

    rec_feed = rc.get("/c/comm-co/app/messages/feed").get_json()
    assert rec_feed["unread_count"] >= 1

    # Receptionist opens & replies -> clears receptionist unread & marks visitor unread
    assert rc.get(f"/c/comm-co/app/messages/{tid}").status_code == 200
    rep = rc.post(
        f"/c/comm-co/app/messages/{tid}/reply",
        json={"message": "Yes, please arrive anytime before 5 PM."},
    )
    assert rep.status_code == 200
    assert rc.get("/c/comm-co/app/messages/feed").get_json()["unread_count"] == 0

    vis_feed = vc.get("/visitor/messages/feed").get_json()
    assert vis_feed["unread_count"] >= 1
    assert vc.get(f"/visitor/messages/{tid}").status_code == 200
    assert vc.get("/visitor/messages/feed").get_json()["unread_count"] == 0

    # Admin <-> Platform messaging works; Admin assistant HTML omits company selector too
    admin_html = ac.get("/c/comm-co/app/overview").get_data(as_text=True)
    assert 'id="ha-human-company-wrap"' not in admin_html
    p_start = ac.post(
        "/c/comm-co/app/messages/start",
        json={"channel_type": "company_platform", "message": "Need account check."},
    )
    assert p_start.status_code == 201
    p_tid = p_start.get_json()["thread"]["id"]
    assert pc.get("/platform/messages/feed").get_json()["unread_count"] >= 1
    assert pc.post(f"/platform/messages/{p_tid}/reply", json={"message": "Reviewed cleanly."}).status_code == 200


def test_stage10_departments_recruitment_hours_appointments_and_platform_ui(app, client, seed):
    co = _seed_ist_company(seed, "ops-co", "Ops Co")
    dept_id = seed.department(co, "Operations")
    seed.staff(co, "admin@ops.test", "company_admin", name="Admin Ops")
    rec_id = seed.staff(co, None, "receptionist", name="Rec Ops", login_id="rec_ops")
    vis_id = seed.visitor("vops@ops.test", full_name="Anita Visitor")
    seed.manager("pm@ops.test")

    ac = app.test_client()
    assert login_staff(ac, "ops-co", "admin@ops.test").status_code == 302
    assert ac.post(f"/c/ops-co/app/receptionists/{rec_id}/recruitment-permission", data={"enabled": "true"}).status_code == 302
    rc = app.test_client()
    assert login_staff(rc, "ops-co", login_id="rec_ops", password=PASSWORD, login_role="receptionist").status_code == 302
    vc = app.test_client()
    assert login_visitor(vc, "vops@ops.test", PASSWORD).status_code == 302
    pc = app.test_client()
    assert login_platform(pc, "pm@ops.test").status_code == 302

    # 1. Department inline Edit updates name, description, and employees_needed and persists on reload
    upd = ac.post(
        f"/c/ops-co/app/departments/{dept_id}",
        data={"name": "Operations Core", "description": "Front desk & ops", "employees_needed": "4"},
        follow_redirects=True,
    )
    assert upd.status_code == 200
    depts_html = ac.get("/c/ops-co/app/departments").get_data(as_text=True)
    assert "Operations Core" in depts_html
    assert "Front desk &amp; ops" in depts_html
    assert "<strong>0</strong> active" in depts_html
    assert "<strong>4</strong> needed" in depts_html
    assert "0 of 0 needed" not in depts_html

    # Employees page removes redundant "Employees by department" block
    emps_html = ac.get("/c/ops-co/app/employees").get_data(as_text=True)
    assert "Employees by department" not in emps_html

    # 2. Hours UI is simplified (Mon-Sat + Sunday Closed + IST) while preserving second-Saturday enforcement
    hours_html = ac.get("/c/ops-co/app/hours").get_data(as_text=True)
    assert "Monday – Saturday" in hours_html
    assert "Sunday" in hours_html and "Closed" in hours_html
    assert "Asia/Kolkata" in hours_html
    assert "Customise individual days" not in hours_html
    assert 'name="close_second_saturdays"' not in hours_html
    assert 'data-select-filter="timezone"' not in hours_html

    save_h = ac.post(
        "/c/ops-co/app/hours",
        data={
            "hours_simple_mode": "1",
            "timezone": "Asia/Kolkata",
            "mon_sat_start": "09:30",
            "mon_sat_end": "17:30",
            "slot_duration_minutes": "30",
        },
        follow_redirects=True,
    )
    assert save_h.status_code == 200
    with app.app_context(), tenant_context(co):
        assert db.session.get(Company, co).close_second_saturdays is True

    # 3. Appointment on Jan 1 appears cleanly on Receptionist Appointments date filter and uses uniform buttons
    with app.app_context(), tenant_context(co):
        jan1 = date(2027, 1, 1)
        appt = Appointment(
            company_id=co,
            visitor_id=vis_id,
            department_id=dept_id,
            reference="APT-JAN0101",
            purpose="New year kickoff",
            scheduled_date=jan1,
            start_time=time(10, 0),
            end_time=time(10, 30),
            starts_at=datetime(2027, 1, 1, 4, 30, tzinfo=UTC),
            ends_at=datetime(2027, 1, 1, 5, 0, tzinfo=UTC),
            status=AppointmentStatus.APPROVED.value,
        )
        db.session.add(appt)
        db.session.commit()
        appt_id = appt.id

    rec_jan1 = rc.get("/c/ops-co/app/appointments?appt_date=2027-01-01").get_data(as_text=True)
    assert "APT-JAN0101" in rec_jan1
    rec_detail = rc.get(f"/c/ops-co/app/appointments/{appt_id}").get_data(as_text=True)
    assert "Send reschedule request" in rec_detail and "action-btn" in rec_detail

    # 4. Recruitment offer decision -> clickable notification on Admin & Receptionist dashboards
    with app.app_context(), tenant_context(co):
        vac = JobVacancy(
            company_id=co,
            department_id=dept_id,
            title="Desk Coordinator",
            employment_type="Full-time",
            description="Coordinate reception desk.",
            status=VacancyStatus.PUBLISHED.value,
            positions_needed=1,
            published_at=datetime.now(UTC),
        )
        db.session.add(vac)
        db.session.flush()
        vac_id = vac.id
        db.session.commit()

    assert vc.post(
        f"/visitor/vacancies/{vac_id}/apply",
        data={"phone": "+919876500001", "consent": "on", "cv": (io.BytesIO(PDF_BYTES), "cv.pdf")},
        content_type="multipart/form-data",
    ).status_code == 302
    with app.app_context(), tenant_context(co):
        job_app = db.session.scalar(select(JobApplication).where(JobApplication.company_id == co))
        app_id = job_app.id
    assert rc.post(
        f"/c/ops-co/app/recruitment/applications/{app_id}/update",
        data={"status": "Offer sent", "message": "Welcome aboard."},
    ).status_code == 302
    assert vc.post(f"/visitor/applications/{app_id}/offer-response", data={"decision": "accept"}).status_code == 302

    admin_ov = ac.get("/c/ops-co/app/overview").get_data(as_text=True)
    rec_ov = rc.get("/c/ops-co/app/today").get_data(as_text=True)
    detail_href = f"/c/ops-co/app/recruitment/applications/{app_id}"
    assert "Recruitment notifications" in admin_ov and detail_href in admin_ov
    assert "Recruitment notifications" in rec_ov and detail_href in rec_ov
    assert rc.get(detail_href).status_code == 200

    # Hired candidate created Employee record in Operations Core
    with app.app_context(), tenant_context(co):
        emps = db.session.scalars(select(Employee).where(Employee.company_id == co)).all()
        assert len(emps) == 1

    # 5. Platform Models & Audit simplify top-level presentation while keeping technical details inside <details>
    models_html = pc.get("/platform/assistant/models").get_data(as_text=True)
    primary_models = models_html.split('<details class="hours-custom-details"', 1)[0]
    assert "accuracy · advisory only" not in primary_models
    assert "English-only classifiers" not in primary_models

    with app.app_context(), platform_context():
        db.session.add(AuditLog(actor_audience="platform", company_id=co, action="company.approved"))
        db.session.commit()
    audit_html = pc.get("/platform/audit").get_data(as_text=True)
    tbody = audit_html.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert "<strong>Ops Co</strong>" in tbody
    assert "<br><span class=\"hint\"><code>ops-co</code></span>" not in tbody
    assert re.search(r"css/components\.css\?v=\d+", client.get("/access").get_data(as_text=True))


def test_priority1_visitor_target_companies_and_json_errors(app, seed):
    co_a = _seed_ist_company(seed, "comm-alpha", "Comm Alpha")
    co_b = _seed_ist_company(seed, "comm-beta", "Comm Beta")
    dept_a = seed.department(co_a, "Desk")
    seed.department(co_b, "Desk")
    seed.staff(co_a, None, "receptionist", name="Rec Alpha", login_id="rec_alpha")
    seed.staff(co_b, None, "receptionist", name="Rec Beta", login_id="rec_beta")
    vis_id = seed.visitor("p1vis@example.test", full_name="Priya Visitor")

    # Seed an appointment ONLY at Comm Alpha so visitor's feed companies exclude Comm Beta
    with app.app_context(), tenant_context(co_a):
        db.session.add(
            Appointment(
                company_id=co_a,
                visitor_id=vis_id,
                department_id=dept_a,
                reference="APT-P1TEST1",
                purpose="Reception check",
                scheduled_date=date(2027, 2, 1),
                start_time=time(10, 0),
                end_time=time(10, 30),
                starts_at=datetime(2027, 2, 1, 4, 30, tzinfo=UTC),
                ends_at=datetime(2027, 2, 1, 5, 0, tzinfo=UTC),
                status=AppointmentStatus.PENDING.value,
            )
        )
        db.session.commit()

    vc = app.test_client()
    assert login_visitor(vc, "p1vis@example.test", PASSWORD).status_code == 302
    rc_a = app.test_client()
    assert login_staff(rc_a, "comm-alpha", login_id="rec_alpha", password=PASSWORD, login_role="receptionist").status_code == 302
    rc_b = app.test_client()
    assert login_staff(rc_b, "comm-beta", login_id="rec_beta", password=PASSWORD, login_role="receptionist").status_code == 302

    feed = vc.get("/visitor/messages/feed").get_json()
    slugs_in_feed = [c["slug"] for c in feed["companies"]]
    assert slugs_in_feed == ["comm-alpha"]

    # Visitor sends real message to Comm Alpha Receptionist -> persisted & delivered only to Comm Alpha
    start_res = vc.post(
        "/visitor/messages/start",
        json={"company_id": str(co_a), "message": "Hello Comm Alpha desk"},
    )
    assert start_res.status_code == 201
    tid = start_res.get_json()["thread"]["id"]

    rec_a_feed = rc_a.get("/c/comm-alpha/app/messages/feed").get_json()
    rec_b_feed = rc_b.get("/c/comm-beta/app/messages/feed").get_json()
    assert rec_a_feed["unread_count"] == 1
    assert rec_a_feed["threads"][0]["id"] == tid
    assert rec_a_feed["threads"][0]["messages"][-1]["body"] == "Hello Comm Alpha desk"
    assert rec_b_feed["unread_count"] == 0
    assert rec_b_feed["threads"] == []

    # Cross-company send returns JSON error (403), and CSRF error on JSON returns JSON 400 (never HTML)
    forbidden_res = vc.post(
        "/visitor/messages/start",
        json={"company_id": str(co_b), "message": "Wrong company"},
    )
    assert forbidden_res.status_code == 403
    assert "error" in forbidden_res.get_json()

    csrf_app = create_app("testing")
    csrf_app.config["WTF_CSRF_ENABLED"] = True
    csrf_app.config["RATELIMIT_ENABLED"] = False
    with csrf_app.app_context():
        csrf_client = csrf_app.test_client()
        bad_json = csrf_client.post(
            "/visitor/messages/start",
            json={"company_id": str(co_a), "message": "No CSRF"},
            headers={"Accept": "application/json"},
        )
        assert bad_json.status_code == 400
        assert bad_json.is_json
        assert "security session expired" in bad_json.get_json()["error"].lower()
