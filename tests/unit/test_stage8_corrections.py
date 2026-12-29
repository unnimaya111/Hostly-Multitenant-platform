"""Stage 8 comprehensive regression & correction tests covering Sections 2–13."""
import io
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import exc, select

from app.extensions import db
from app.models import (
    Appointment,
    CommunicationChannel,
    CommunicationMessage,
    CommunicationThread,
    Company,
    CompanyApplication,
    CompanyHour,
    CompanyKnowledgeItem,
    JobApplication,
    JobVacancy,
    KnowledgeVisibility,
    RecruitmentApplicationStatus,
    VacancyStatus,
    VisitorNotification,
)
from app.models.accounts import StaffUser
from app.security.tenancy import platform_context, staff_context, tenant_context, visitor_context
from app.services.communication import get_staff_thread, list_staff_threads
from tests.conftest import PASSWORD, login_platform, login_staff, login_visitor

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _setup_company_with_details(seed, slug, name, *, city="Kochi", state="Kerala", country="India", address="MG Road 12", status="active", app_status="approved"):
    cid = seed.company(slug, status=status, name=name)
    app_id = seed.application(cid, status=app_status)
    with seed.app.app_context(), tenant_context(cid):
        co = db.session.get(Company, cid)
        co.timezone = "Asia/Kolkata"
        app_row = db.session.get(CompanyApplication, app_id)
        app_row.city = city
        app_row.state_region = state
        app_row.country = country
        app_row.address = address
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


def test_homepage_ai_registration_approved_companies_and_partial_location(client, seed):
    _setup_company_with_details(
        seed,
        "victoria-labs",
        "Victoria Logistics Pvt Ltd",
        city="Kochi",
        state="Kerala",
        country="India",
        address="Harbour Tech Park, Willingdon Island",
    )
    _setup_company_with_details(
        seed,
        "aurora-tech",
        "Aurora Solutions",
        city="Bengaluru",
        state="Karnataka",
        country="India",
        address="MG Road 88",
    )
    _setup_company_with_details(
        seed,
        "pending-victoria",
        "Victoria Draft Co",
        city="Mumbai",
        status="inactive",
        app_status="pending",
    )

    # 1. Homepage AI company registration returns clickable actions
    reg_res = client.post("/assistant/message", json={"message": "How do I register my company?"})
    assert reg_res.status_code == 200
    reg_data = reg_res.get_json()
    assert reg_data["nav_links"]
    labels = {item["label"]: item["url"] for item in reg_data["nav_links"]}
    assert labels.get("Register your company") == "/register"

    # 2. Approved companies query returns real active approved companies only
    list_res = client.post("/assistant/message", json={"message": "Which companies are approved on Hostly?"})
    assert list_res.status_code == 200
    list_data = list_res.get_json()
    assert "Victoria Logistics Pvt Ltd" in list_data["reply"]
    assert "Aurora Solutions" in list_data["reply"]
    assert "Victoria Draft Co" not in list_data["reply"]
    assert any(l["url"] == "/companies" for l in list_data.get("nav_links", []))

    # 3. Partial company name match ("Victoria" / "Where is Victoria?")
    for query in ("Where is Victoria?", "Victoria"):
        loc_res = client.post("/assistant/message", json={"message": query})
        assert loc_res.status_code == 200
        loc_data = loc_res.get_json()
        assert "Victoria Logistics Pvt Ltd" in loc_data["reply"]
        assert "Harbour Tech Park, Willingdon Island" in loc_data["reply"]
        assert "Kochi" in loc_data["reply"]
        assert any(l["url"] == "/c/victoria-labs" for l in loc_data.get("nav_links", []))

    # Multiple matches ask the user to choose cleanly with choices
    _setup_company_with_details(
        seed,
        "victoria-health",
        "Victoria Health Care",
        city="Chennai",
        state="Tamil Nadu",
        country="India",
        address="Mount Road 5",
    )
    amb_res = client.post("/assistant/message", json={"message": "Where is Victoria?"})
    assert amb_res.status_code == 200
    amb_data = amb_res.get_json()
    assert "Victoria Logistics Pvt Ltd" in amb_data["reply"]
    assert "Victoria Health Care" in amb_data["reply"]
    assert len(amb_data.get("company_choices", [])) == 2


def test_company_knowledge_visibility_and_receptionist_ai_accuracy(app, seed):
    co = _setup_company_with_details(
        seed,
        "acme",
        "Acme Systems",
        city="Kochi",
        address="Infopark Phase 2, Kochi",
    )
    admin_id = seed.staff(co, "admin@acme.test", "company_admin", name="Ada Admin")
    seed.staff(co, None, "receptionist", name="Rita Desk", login_id="desk_rita")
    seed.department(co, "Operations")
    seed.visitor("vera@visitor.test", full_name="Vera Visitor")

    with app.app_context(), tenant_context(co):
        db.session.add_all(
            [
                CompanyKnowledgeItem(
                    company_id=co,
                    title="Visitor arrival & head office",
                    content="Report to Infopark Phase 2, Kochi main tower lobby for directions.",
                    visibility=KnowledgeVisibility.VISITOR.value,
                    is_active=True,
                    created_by_staff_id=admin_id,
                ),
                CompanyKnowledgeItem(
                    company_id=co,
                    title="Confidential staff gate policy",
                    content="Staff-only escalation code: ESC-404.",
                    visibility=KnowledgeVisibility.STAFF_ONLY.value,
                    is_active=True,
                    created_by_staff_id=admin_id,
                ),
                CompanyKnowledgeItem(
                    company_id=co,
                    title="Public visitor parking",
                    content="Visitor parking is available in Bay B for two hours.",
                    visibility=KnowledgeVisibility.PUBLIC.value,
                    is_active=True,
                    created_by_staff_id=admin_id,
                ),
            ]
        )
        db.session.commit()

    # Public & Visitor see allowed knowledge, never staff-only
    pub = app.test_client()
    pub_park = pub.post("/c/acme/public/assistant/message", json={"message": "Where do visitors park?"}).get_json()
    assert "Bay B" in pub_park["reply"]
    pub_sec = pub.post("/c/acme/public/assistant/message", json={"message": "What is the staff gate escalation code?"}).get_json()
    assert "ESC-404" not in pub_sec["reply"]

    vis = app.test_client()
    assert login_visitor(vis, "vera@visitor.test", PASSWORD).status_code == 302
    v_esc_r = vis.post("/visitor/companies/acme/assistant/message", json={"message": "What is the staff escalation policy?"})
    assert v_esc_r.status_code == 200
    assert "ESC-404" not in v_esc_r.get_json()["reply"]

    # Receptionist asking "How do I check in a visitor?" gets real reception instructions + location distinctly, NOT head-office arrival directions
    rec = app.test_client()
    assert login_staff(rec, "acme", login_id="desk_rita", login_role="receptionist").status_code == 302
    rec_res = rec.post("/c/acme/app/assistant/message", json={"message": "How do I check in a visitor?"})
    assert rec_res.status_code == 200, rec_res.get_data(as_text=True)
    rec_reply = rec_res.get_json()
    assert "Acme Systems" in rec_reply["reply"]
    assert "APT-" in rec_reply["reply"]
    assert "1. Open Reception desk or Today." in rec_reply["reply"]
    assert "Infopark Phase 2" not in rec_reply["reply"]
    assert "Report to Infopark" not in rec_reply["reply"]
    assert any(l["url"] == "/c/acme/app/desk" for l in rec_reply.get("nav_links", []))
    # Only includes location/timezone/slot duration when explicitly asked
    rec_loc = rec.post("/c/acme/app/assistant/message", json={"message": "How do I check in a visitor and what is our location?"}).get_json()
    assert "Infopark Phase 2" in rec_loc["reply"]

    # Receptionist CAN access staff-only knowledge in own company
    rec_sec = rec.post("/c/acme/app/assistant/message", json={"message": "What is the confidential gate policy?"}).get_json()
    assert "ESC-404" in rec_sec["reply"]


def test_visitor_ai_application_offer_hiring_accuracy_and_nav_links(app, seed):
    co = _setup_company_with_details(seed, "acme", "Acme Systems")
    admin_id = seed.staff(co, "admin@acme.test", "company_admin", name="Ada Admin")
    dept_id = seed.department(co, "Operations")
    vis_id = seed.visitor("candidate@visitor.test", full_name="Carl Candidate")

    with app.app_context(), tenant_context(co):
        v1 = JobVacancy(
            company_id=co,
            department_id=dept_id,
            title="Desk Coordinator",
            location="Kochi",
            employment_type="Full-time",
            positions_needed=2,
            description="Coordinate front desk visits.",
            status=VacancyStatus.PUBLISHED.value,
            published_at=datetime.now(UTC),
            created_by_staff_id=admin_id,
        )
        v2 = JobVacancy(
            company_id=co,
            department_id=dept_id,
            title="Shift Supervisor",
            location="Kochi",
            employment_type="Full-time",
            positions_needed=2,
            description="Lead shift reception.",
            status=VacancyStatus.PUBLISHED.value,
            published_at=datetime.now(UTC),
            created_by_staff_id=admin_id,
        )
        db.session.add_all([v1, v2])
        db.session.flush()
        a1 = JobApplication(
            company_id=co,
            vacancy_id=v1.id,
            visitor_id=vis_id,
            reference="APP-VST801",
            is_general_interest=False,
            applicant_name="Carl Candidate",
            applicant_email="candidate@visitor.test",
            consent_acknowledged=True,
            status=RecruitmentApplicationStatus.OFFER_SENT.value,
            offer_message="Please review your offer.",
        )
        a2 = JobApplication(
            company_id=co,
            vacancy_id=v2.id,
            visitor_id=vis_id,
            reference="APP-VST802",
            is_general_interest=False,
            applicant_name="Carl Candidate",
            applicant_email="candidate@visitor.test",
            consent_acknowledged=True,
            status=RecruitmentApplicationStatus.SHORTLISTED.value,
        )
        db.session.add_all([a1, a2])
        db.session.commit()
        a1_id = a1.id

    vc = app.test_client()
    assert login_visitor(vc, "candidate@visitor.test", PASSWORD).status_code == 302

    # When Offer sent / Shortlisted -> must explicitly say NOT confirmed hired yet
    status_q = vc.post("/visitor/assistant/message", json={"message": "Have I already applied and is my job confirmed?"}).get_json()
    assert "APP-VST801" in status_q["reply"] and "APP-VST802" in status_q["reply"]
    assert "not confirmed yet" in status_q["reply"].lower()
    assert "Shortlisted" in status_q["reply"]
    assert any(l["url"] == f"/visitor/applications/{a1_id}" for l in status_q.get("nav_links", []))

    # Accept offer -> status=Hired with Employee record -> AI reports Hired and confirmed
    assert vc.post(f"/visitor/applications/{a1_id}/offer-response", data={"decision": "accept"}).status_code == 302
    hired_q = vc.post("/visitor/assistant/message", json={"message": "Did my accepted offer confirm my hiring?"}).get_json()
    assert "Hired and confirmed" in hired_q["reply"]

    # Asking how to apply provides clickable Jobs and Apply links
    how_r = vc.post("/visitor/companies/acme/assistant/message", json={"message": "How do I apply for a job?"})
    assert how_r.status_code == 200
    how_apply = how_r.get_json()
    links = {l["label"]: l["url"] for l in how_apply.get("nav_links", [])}
    assert links.get("Browse Jobs") == "/jobs"
    assert any("Apply" in lbl for lbl in links)


def test_human_handover_not_appointment_and_cross_role_communication_isolation(app, seed):
    co_a = _setup_company_with_details(seed, "alpha", "Alpha Co")
    co_b = _setup_company_with_details(seed, "beta", "Beta Co")
    adm_a_id = seed.staff(co_a, "admin@alpha.test", "company_admin", name="Admin Alpha")
    seed.staff(co_a, None, "receptionist", name="Rec Alpha", login_id="rec_alpha")
    seed.staff(co_b, "admin@beta.test", "company_admin", name="Admin Beta")
    seed.staff(co_b, None, "receptionist", name="Rec Beta", login_id="rec_beta")
    vis_a_id = seed.visitor("va@visitor.test", full_name="Visitor Alpha")
    seed.visitor("vb@visitor.test", full_name="Visitor Beta")
    pm_id = seed.manager("pm@hostly.test")

    va_c = app.test_client()
    assert login_visitor(va_c, "va@visitor.test", PASSWORD).status_code == 302

    # Asking "connect to receptionist" via AI returns human handover, NOT appointment prompt/slots
    ai_res = va_c.post("/visitor/assistant/message", json={"message": "Connect to receptionist"}).get_json()
    assert "without booking an appointment" in ai_res["reply"]
    assert "human_handover" in ai_res and "action_card" not in ai_res and "slot_picker" not in ai_res
    assert seed.read(lambda: db.session.scalars(select(Appointment)).all(), company_id=co_a) == []

    # Visitor sends real human-help message -> status 'waiting' ('Waiting for reception')
    start_res = va_c.post(
        "/visitor/messages/start",
        json={"company_slug": "alpha", "message": "Hello reception, can you verify entry instructions?"},
    )
    assert start_res.status_code == 201
    t_json = start_res.get_json()["thread"]
    t_id = t_json["id"]
    assert t_json["status"] == "waiting"
    assert t_json["status_label"] == "Waiting for reception"

    # Receptionist Alpha sees thread in /c/alpha/app/reception/chats (no Stage 8.4 planned placeholder) and replies -> status 'open'
    rec_a = app.test_client()
    assert login_staff(rec_a, "alpha", login_id="rec_alpha", login_role="receptionist").status_code == 302
    chats_html = rec_a.get("/c/alpha/app/reception/chats").get_data(as_text=True)
    assert "Stage 8.4 planned" not in chats_html
    assert "Hello reception, can you verify entry instructions?" in chats_html
    assert rec_a.post(
        f"/c/alpha/app/messages/{t_id}/reply",
        data={"message": "Yes, please bring photo ID at gate 1."},
    ).status_code == 302

    # Visitor sees receptionist reply and connected status
    v_thread = va_c.get(f"/visitor/messages/{t_id}").get_json()["thread"]
    assert v_thread["status"] == "open"
    assert v_thread["status_label"] == "Connected with reception"
    assert any("gate 1" in m["body"] for m in v_thread["messages"])

    # Another visitor, Beta company staff, Alpha Company Admin, and Platform Manager CANNOT access Visitor Alpha's visitor_reception thread
    vb_c = app.test_client()
    assert login_visitor(vb_c, "vb@visitor.test", PASSWORD).status_code == 302
    assert vb_c.get(f"/visitor/messages/{t_id}").status_code == 404

    rec_b = app.test_client()
    assert login_staff(rec_b, "beta", login_id="rec_beta", login_role="receptionist").status_code == 302
    assert rec_b.post(f"/c/beta/app/messages/{t_id}/reply", data={"message": "Spoof"}).status_code == 404

    adm_a = app.test_client()
    assert login_staff(adm_a, "alpha", "admin@alpha.test").status_code == 302
    assert adm_a.post(f"/c/alpha/app/messages/{t_id}/reply", data={"message": "Admin hijack"}).status_code == 404

    # Receptionist <-> Company Admin channel works & is isolated from visitors/platform
    assert rec_a.post(
        "/c/alpha/app/messages/start",
        data={"channel_type": "reception_admin", "message": "Need relief shift coverage at noon."},
    ).status_code == 302
    adm_redir = adm_a.get("/c/alpha/app/messages?channel=reception_admin")
    assert adm_redir.status_code == 302 and "open_conversations=1" in adm_redir.headers["Location"]
    adm_inbox = adm_a.get("/c/alpha/app/chats?channel=reception_admin").get_data(as_text=True)
    assert "Need relief shift coverage at noon." in adm_inbox
    with app.app_context(), staff_context(co_a, adm_a_id):
        rec_admin_thread_id = db.session.scalar(
            select(CommunicationThread.id).where(
                CommunicationThread.company_id == co_a,
                CommunicationThread.channel_type == CommunicationChannel.RECEPTION_ADMIN.value,
            )
        )
    assert adm_a.post(
        f"/c/alpha/app/messages/{rec_admin_thread_id}/reply",
        data={"message": "Approved, Backup assigned."},
    ).status_code == 302
    assert "Approved, Backup assigned." in rec_a.get("/c/alpha/app/reception/chats?channel=reception_admin").get_data(as_text=True)

    # Company Admin <-> Platform Admin channel works cleanly & Receptionist cannot send on company_platform
    assert rec_a.post(
        "/c/alpha/app/messages/start",
        data={"channel_type": "company_platform", "message": "Forbidden escalation"},
    ).status_code == 403
    assert adm_a.post(
        "/c/alpha/app/messages/start",
        data={"channel_type": "company_platform", "message": "Requesting timezone guidance."},
    ).status_code == 302
    pm_c = app.test_client()
    assert login_platform(pm_c, "pm@hostly.test", PASSWORD).status_code == 302
    pm_redir = pm_c.get("/platform/messages")
    assert pm_redir.status_code == 302 and "open_conversations=1" in pm_redir.headers["Location"]
    pm_msgs = pm_c.get("/platform/chats").get_data(as_text=True)
    assert "Requesting timezone guidance." in pm_msgs
    assert "Need relief shift coverage" not in pm_msgs
    assert "Hello reception" not in pm_msgs

    # Forced PostgreSQL RLS check: Platform context can NEVER read visitor_reception or reception_admin directly
    with app.app_context(), platform_context(pm_id):
        pm_rows = db.session.scalars(select(CommunicationThread)).all()
        assert all(row.channel_type == CommunicationChannel.COMPANY_PLATFORM.value for row in pm_rows)
        pm_msg_bodies = [m.body for m in db.session.scalars(select(CommunicationMessage)).all()]
        assert "Hello reception, can you verify entry instructions?" not in pm_msg_bodies
        assert "Need relief shift coverage at noon." not in pm_msg_bodies

    # Forced RLS: Visitor context cannot insert forged receptionist message
    with pytest.raises(exc.DBAPIError), app.app_context(), visitor_context(vis_a_id):
        db.session.add(
            CommunicationMessage(
                company_id=co_a,
                thread_id=t_id,
                sender_role="receptionist",
                sender_staff_user_id=None,
                body="Forged",
            )
        )
        db.session.commit()



def test_staff_communication_service_rejects_cross_company_and_invalid_channels(app, seed):
    co_a = _setup_company_with_details(seed, "service-alpha", "Service Alpha")
    co_b = _setup_company_with_details(seed, "service-beta", "Service Beta")

    staff_a_id = seed.staff(
        co_a, None, "receptionist", name="Reception Alpha", login_id="service_alpha"
    )
    staff_b_id = seed.staff(
        co_b, None, "receptionist", name="Reception Beta", login_id="service_beta"
    )

    company_a = seed.read(lambda: db.session.get(Company, co_a), company_id=co_a)
    staff_a = seed.read(lambda: db.session.get(StaffUser, staff_a_id), company_id=co_a)
    staff_b = seed.read(lambda: db.session.get(StaffUser, staff_b_id), company_id=co_b)

    assert company_a is not None
    assert staff_a is not None
    assert staff_b is not None

    with app.app_context():
        # A receptionist from another company cannot list or retrieve this company's threads.
        assert list_staff_threads(company_a, staff_b) == []
        assert get_staff_thread(company_a, staff_b, "not-a-valid-thread-id") is None

        # A receptionist cannot use a channel outside their permitted channels.
        assert list_staff_threads(
            company_a,
            staff_a,
            channel_type="company_platform",
        ) == []

def test_vacancy_capacity_employee_hiring_and_permanent_duplicate_rules(app, seed):
    co = _setup_company_with_details(seed, "hireco", "Hire Co")
    seed.staff(co, "admin@hire.test", "company_admin", name="Admin")
    dept_id = seed.department(co, "Engineering")
    seed.visitor("u1@test.dev", full_name="User One")
    seed.visitor("u2@test.dev", full_name="User Two")
    seed.visitor("u3@test.dev", full_name="User Three")

    adm = app.test_client()
    assert login_staff(adm, "hireco", "admin@hire.test").status_code == 302
    assert adm.post(
        "/c/hireco/app/recruitment/vacancies/new",
        data={
            "title": "Backend Engineer",
            "department_id": str(dept_id),
            "location": "Kochi",
            "employment_type": "Full-time",
            "positions_needed": "2",
            "description": "Build services.",
            "status": "published",
        },
    ).status_code == 302
    assert adm.post(
        "/c/hireco/app/recruitment/vacancies/new",
        data={
            "title": "QA Analyst",
            "department_id": str(dept_id),
            "location": "Kochi",
            "employment_type": "Full-time",
            "positions_needed": "1",
            "description": "Test services.",
            "status": "published",
        },
    ).status_code == 302
    v_eng_id = seed.read(
        lambda: db.session.scalar(select(JobVacancy.id).where(JobVacancy.title == "Backend Engineer")),
        company_id=co,
    )
    v_qa_id = seed.read(
        lambda: db.session.scalar(select(JobVacancy.id).where(JobVacancy.title == "QA Analyst")),
        company_id=co,
    )

    u1, u2, u3 = app.test_client(), app.test_client(), app.test_client()
    assert login_visitor(u1, "u1@test.dev", PASSWORD).status_code == 302
    assert login_visitor(u2, "u2@test.dev", PASSWORD).status_code == 302
    assert login_visitor(u3, "u3@test.dev", PASSWORD).status_code == 302

    # User 1 applies to Backend Engineer AND QA Analyst (multiple different vacancies in same company allowed!)
    for vid in (v_eng_id, v_qa_id):
        r = u1.post(
            f"/visitor/vacancies/{vid}/apply",
            data={"phone": "+919876543210", "consent": "on", "cv": (io.BytesIO(PDF_BYTES), "u1.pdf")},
            content_type="multipart/form-data",
        )
        assert r.status_code == 302

    # Remaining positions STILL 2 until someone is actually hired
    detail_before = u1.get(f"/jobs/{v_eng_id}").get_data(as_text=True)
    assert "You have already applied for this job at this company." in detail_before
    assert "Total positions" in detail_before and "Employees hired" in detail_before
    assert u1.post(
        f"/visitor/vacancies/{v_eng_id}/apply",
        data={"phone": "+919876543210", "consent": "on", "cv": (io.BytesIO(PDF_BYTES), "dup.pdf")},
        content_type="multipart/form-data",
    ).status_code == 422

    # Even after rejecting User 1's QA application, permanent duplicate block still applies on QA Analyst
    qa_app_id = seed.read(
        lambda: db.session.scalar(select(JobApplication.id).where(JobApplication.vacancy_id == v_qa_id)),
        company_id=co,
    )
    assert adm.post(f"/c/hireco/app/recruitment/applications/{qa_app_id}/reject", data={"message": "Closed"}).status_code == 302
    dup_after_reject = u1.post(
        f"/visitor/vacancies/{v_qa_id}/apply",
        data={"phone": "+919876543210", "consent": "on", "cv": (io.BytesIO(PDF_BYTES), "reapply.pdf")},
        content_type="multipart/form-data",
    )
    assert dup_after_reject.status_code == 422
    assert "You have already applied for this job at this company." in dup_after_reject.get_data(as_text=True)

    # User 2 & User 3 apply to Backend Engineer; shortlist / offer sent does NOT decrement remaining!
    for uc, name_tag in ((u2, "u2.pdf"), (u3, "u3.pdf")):
        assert uc.post(
            f"/visitor/vacancies/{v_eng_id}/apply",
            data={"phone": "+919876543211", "consent": "on", "cv": (io.BytesIO(PDF_BYTES), name_tag)},
            content_type="multipart/form-data",
        ).status_code == 302
    apps_eng = seed.read(
        lambda: db.session.scalars(
            select(JobApplication)
            .where(JobApplication.vacancy_id == v_eng_id)
            .order_by(JobApplication.created_at.asc())
        ).all(),
        company_id=co,
    )
    a_u1_id, a_u2_id, a_u3_id = apps_eng[0].id, apps_eng[1].id, apps_eng[2].id
    assert adm.post(
        f"/c/hireco/app/recruitment/applications/{a_u1_id}/update",
        data={"status": "Offer sent", "message": "Offer 1"},
    ).status_code == 302
    assert adm.post(
        f"/c/hireco/app/recruitment/applications/{a_u2_id}/update",
        data={"status": "Offer sent", "message": "Offer 2"},
    ).status_code == 302
    # Still 0 hired, 2 remaining before acceptance
    jobs_html = adm.get(f"/jobs/{v_eng_id}").get_data(as_text=True)
    assert "Remaining positions</dt><dd class=\"num\">2</dd>" in jobs_html

    # Both accept -> 2 hired -> 0 remaining -> Filled; 3rd offer blocked and new applicant blocked
    assert u1.post(f"/visitor/applications/{a_u1_id}/offer-response", data={"decision": "accept"}).status_code == 302
    assert u2.post(f"/visitor/applications/{a_u2_id}/offer-response", data={"decision": "accept"}).status_code == 302
    filled_html = adm.get(f"/jobs/{v_eng_id}").get_data(as_text=True)
    assert "Filled" in filled_html and "0 (Filled)" in filled_html
    assert adm.post(
        f"/c/hireco/app/recruitment/applications/{a_u3_id}/update",
        data={"status": "Offer sent", "message": "Over limit"},
    ).status_code == 422


def test_closed_day_booking_ui_notifications_admin_simplification_and_public_ui(client, app, seed):
    co = _setup_company_with_details(seed, "sunco", "Sunday Co")
    seed.staff(co, "admin@sun.test", "company_admin", name="Admin Sun")
    dept_id = seed.department(co, "Support")
    seed.employee(co, dept_id, "Sam Worker", employee_code="SW-100")
    vis_id = seed.visitor("sun@visitor.test", full_name="Sunny Visitor")

    tz = ZoneInfo("Asia/Kolkata")
    today_local = datetime.now(UTC).astimezone(tz).date()
    days_until_sun = (6 - today_local.weekday()) % 7 or 7
    next_sunday = today_local + timedelta(days=days_until_sun)

    with app.app_context(), visitor_context(vis_id):
        n = VisitorNotification(
            visitor_id=vis_id,
            company_id=co,
            category="appointment",
            title="Test notice",
            message="Single bell notice.",
        )
        n_rec = VisitorNotification(
            visitor_id=vis_id,
            company_id=co,
            appointment_id=None,
            category="recruitment",
            title="Application update",
            message="Your application moved to Shortlisted.",
        )
        db.session.add_all([n, n_rec])
        db.session.commit()
        n_id = n.id

    # Closed-day appointment booking: hides slot selector, shows 1 closed banner, NEVER red "Choose an available time slot."
    vc = app.test_client()
    assert login_visitor(vc, "sun@visitor.test", PASSWORD).status_code == 302
    entry_closed = vc.post(
        "/visitor/companies/sunco",
        data={
            "intent": "check_slots",
            "department_id": str(dept_id),
            "scheduled_date": next_sunday.isoformat(),
        },
    )
    assert entry_closed.status_code == 200
    closed_html = entry_closed.get_data(as_text=True)
    assert "closed on Sunday" in closed_html
    assert "Choose an available time slot." not in closed_html
    assert 'data-slot-field-wrap hidden' in closed_html

    submit_closed = vc.post(
        "/visitor/companies/sunco",
        data={
            "intent": "submit",
            "department_id": str(dept_id),
            "scheduled_date": next_sunday.isoformat(),
            "purpose": "Meeting",
        },
    )
    assert submit_closed.status_code == 422
    assert "Choose an available time slot." not in submit_closed.get_data(as_text=True)

    # Notification bell works as single entry point; visitor dashboard removes redundant notification tabs
    v_dash = vc.get("/visitor/").get_data(as_text=True)
    assert 'id="notif-bell-btn"' in v_dash
    assert 'id="notif-bell-panel"' in v_dash
    assert 'id="vtab-notifications"' not in v_dash
    # Recruitment notifications open visitor applications tab; non-recruitment stays on dashboard
    assert 'href="/visitor/?tab=applications"' in v_dash
    assert 'href="/visitor/"' in v_dash
    assert vc.post(f"/visitor/notifications/{n_id}/read").status_code == 302

    # JS client guards: human drawer locks/hides company select once activeThreadId exists;
    # booking wizard disables Next & Submit on closed dates while keeping closed-day banner
    assistant_js = client.get("/static/js/assistant.js").get_data(as_text=True)
    assert "humanCompanySel.disabled = true" in assistant_js
    assert "if (activeThreadId)" in assistant_js
    app_js = client.get("/static/js/app.js").get_data(as_text=True)
    assert "syncClosedControls" in app_js
    assert "if (submitBtn) submitBtn.disabled = dateClosed;" in app_js
    assert "if (dateClosed && step === 1) return;" in app_js

    # Company Admin simplification: no Daily work, Employees & Departments combined with real counts, concise schedule, unified Holidays
    adm = app.test_client()
    assert login_staff(adm, "sunco", "admin@sun.test").status_code == 302
    ov = adm.get("/c/sunco/app/overview").get_data(as_text=True)
    assert "Daily work" not in ov
    assert "Open calendar" not in ov
    assert "Mon–Sat: 9:00 AM–5:00 PM · Sun: Closed" in ov
    assert "Holidays &amp; office schedule" in ov

    depts_page = adm.get("/c/sunco/app/departments").get_data(as_text=True)
    assert "Employees grouped by department" not in depts_page
    assert "needed" in depts_page
    assert "SW-100" in adm.get("/c/sunco/app/employees").get_data(as_text=True)

    # Public footer links removed & Access portal subtitle removed & sidebar cursor CSS present
    home_html = client.get("/").get_data(as_text=True)
    footer = home_html.split('<footer class="site-footer">', 1)[1].split("</footer>", 1)[0]
    assert 'href="/access"' not in footer
    assert 'href="/features"' not in footer
    access_html = client.get("/access").get_data(as_text=True)
    assert "<h1>Platform sign in</h1>" in access_html
    assert "Welcome to Hostly" not in access_html
    assert "Choose your portal." not in access_html
    layouts_css = client.get("/static/css/layouts.css").get_data(as_text=True)
    assert "user-select: none" in layouts_css
    components_css = client.get("/static/css/components.css").get_data(as_text=True)
    assert "z-index: 75;" in components_css


def test_phase5_public_vacancies_tool_2tab_conversations_and_continue_in_assistant(client, app, seed):
    co_a = _setup_company_with_details(seed, "p5co", "Phase Five Co")
    adm_a = seed.staff(co_a, "admin@p5.test", "company_admin", name="Admin P5")
    seed.staff(co_a, None, "receptionist", name="Rec P5", login_id="rec_p5")
    dept_id = seed.department(co_a, "Operations")
    seed.visitor("p5@visitor.test", full_name="P5 Visitor")
    seed.manager("p5pm@hostly.test")

    # Seed 6 published vacancies + 1 draft + 1 inactive company vacancy to test limit 5 & isolation
    co_inactive = seed.company("p5off", status="inactive", name="Inactive Co")
    adm_off = seed.staff(co_inactive, "adm@off.test", "company_admin")
    dept_off = seed.department(co_inactive, "Ops")
    with app.app_context(), tenant_context(co_a):
        for idx in range(6):
            db.session.add(
                JobVacancy(
                    company_id=co_a,
                    department_id=dept_id,
                    title=f"Public Role {idx + 1}",
                    location="Kochi",
                    employment_type="Full-time",
                    positions_needed=2,
                    description="Role description",
                    status=VacancyStatus.PUBLISHED.value,
                    published_at=datetime.now(UTC),
                    created_by_staff_id=adm_a,
                )
            )
        db.session.add(
            JobVacancy(
                company_id=co_a,
                department_id=dept_id,
                title="Hidden Draft Role",
                location="Kochi",
                employment_type="Full-time",
                positions_needed=1,
                description="Draft only",
                status=VacancyStatus.DRAFT.value,
                created_by_staff_id=adm_a,
            )
        )
        db.session.commit()
    with app.app_context(), tenant_context(co_inactive):
        db.session.add(
            JobVacancy(
                company_id=co_inactive,
                department_id=dept_off,
                title="Inactive Company Role",
                location="Mumbai",
                employment_type="Full-time",
                positions_needed=1,
                description="Not approved",
                status=VacancyStatus.PUBLISHED.value,
                published_at=datetime.now(UTC),
                created_by_staff_id=adm_off,
            )
        )
        db.session.commit()

    # 5.2 Public homepage intents + read-only vacancy lookup (max 5, active approved only, links included)
    home_html = client.get("/").get_data(as_text=True)
    assert 'id="ha-tab-conversations"' not in home_html  # anonymous public users see Assistant only

    what_res = client.post("/assistant/message", json={"message": "What does Hostly do?"}).get_json()
    assert "Hostly helps companies" in what_res["reply"]
    assert any(l["url"] == "/features" for l in what_res["nav_links"])

    reg_res = client.post("/assistant/message", json={"message": "How do I register my company?"}).get_json()
    assert reg_res["reply"] and any(l["url"] == "/register" for l in reg_res["nav_links"])

    jobs_ai = client.post("/assistant/message", json={"message": "Are there open jobs?"}).get_json()
    assert jobs_ai["reply"].count("Public Role") == 5
    assert "Hidden Draft Role" not in jobs_ai["reply"]
    assert "Inactive Company Role" not in jobs_ai["reply"]
    assert any(l["label"] == "See all vacancies" and l["url"] == "/jobs" for l in jobs_ai["nav_links"])
    assert any(l["label"] == "Sign in to apply" and "/visitor/login" in l["url"] for l in jobs_ai["nav_links"])

    # Fallback helpful links when no match
    fb_res = client.post("/assistant/message", json={"message": "xyzzyqwerty123"}).get_json()
    assert fb_res["nav_links"]

    # 5.3 & 5.4 Two-tab panel + live unread feeds + role isolation + Continue in assistant + Handover queue
    vc = app.test_client()
    assert login_visitor(vc, "p5@visitor.test", PASSWORD).status_code == 302
    v_dash = vc.get("/visitor/").get_data(as_text=True)
    assert 'id="ha-tab-assistant"' in v_dash and 'id="ha-tab-conversations"' in v_dash

    started = vc.post(
        "/visitor/messages/start",
        json={"company_slug": "p5co", "message": "Hello desk, can you confirm gate entry?"},
    )
    assert started.status_code == 201
    t_id = started.get_json()["thread"]["id"]

    rec_c = app.test_client()
    assert login_staff(rec_c, "p5co", login_id="rec_p5", login_role="receptionist").status_code == 302
    rec_feed = rec_c.get("/c/p5co/app/messages/feed").get_json()
    assert rec_feed["unread_count"] == 1
    assert [c["key"] for c in rec_feed["channels"]] == ["visitor_reception", "reception_admin"]
    assert any(t["id"] == t_id and t["unread"] is True for t in rec_feed["threads"])

    # Opening thread marks it seen in session; replying via JSON clears waiting & sets unread for visitor
    assert rec_c.get(f"/c/p5co/app/messages/{t_id}").status_code == 200
    assert rec_c.get("/c/p5co/app/messages/feed").get_json()["unread_count"] == 0
    rec_reply_json = rec_c.post(
        f"/c/p5co/app/messages/{t_id}/reply",
        json={"message": "Yes, please bring photo ID."},
    )
    assert rec_reply_json.status_code == 200
    assert rec_reply_json.get_json()["thread"]["status"] == "open"

    vis_feed = vc.get("/visitor/messages/feed").get_json()
    assert vis_feed["unread_count"] == 1
    assert vc.get(f"/visitor/messages/{t_id}").status_code == 200
    assert vc.get("/visitor/messages/feed").get_json()["unread_count"] == 0

    # Legacy /messages redirects cleanly to Assistant -> Conversations; /chats shows read-only Chat history
    vis_redir = vc.get(f"/visitor/messages?thread={t_id}")
    assert vis_redir.status_code == 302 and "open_conversations=1" in vis_redir.headers["Location"]
    rec_hist = rec_c.get(f"/c/p5co/app/reception/chats?thread={t_id}").get_data(as_text=True)
    assert f'data-continue-thread="{t_id}"' in rec_hist

    # Company Admin sees reception_admin & company_platform ONLY (never visitor_reception)
    adm_c = app.test_client()
    assert login_staff(adm_c, "p5co", "admin@p5.test").status_code == 302
    adm_feed = adm_c.get("/c/p5co/app/messages/feed").get_json()
    assert [c["key"] for c in adm_feed["channels"]] == ["reception_admin", "company_platform"]
    assert all(t["id"] != t_id for t in adm_feed["threads"])
    assert adm_c.get(f"/c/p5co/app/messages/{t_id}").status_code == 404
    adm_hist = adm_c.get("/c/p5co/app/chats").get_data(as_text=True)
    assert "Read-only record." in adm_hist

    # Platform Manager feed sees company_platform ONLY
    pm_c = app.test_client()
    assert login_platform(pm_c, "p5pm@hostly.test", PASSWORD).status_code == 302
    pm_start = pm_c.post(
        "/platform/messages/start",
        json={"company_slug": "p5co", "message": "Platform compliance check"},
    )
    assert pm_start.status_code == 201
    pm_tid = pm_start.get_json()["thread"]["id"]
    pm_feed = pm_c.get("/platform/messages/feed").get_json()
    assert [c["key"] for c in pm_feed["channels"]] == ["company_platform"]
    assert adm_c.get("/c/p5co/app/messages/feed").get_json()["unread_count"] == 1
    pm_redir2 = pm_c.get(f"/platform/messages?thread={pm_tid}")
    assert pm_redir2.status_code == 302 and "open_conversations=1" in pm_redir2.headers["Location"]
    pm_hist = pm_c.get(f"/platform/chats?thread={pm_tid}").get_data(as_text=True)
    assert f'data-continue-thread="{pm_tid}"' in pm_hist
