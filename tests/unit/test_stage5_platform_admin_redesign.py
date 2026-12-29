"""Stage 5 Platform Admin portal redesign: dashboard KPIs, search/filters, privacy boundary, and governance."""
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import select

from app.extensions import db
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    CompanyApplication,
    CompanyKnowledgeItem,
    JobApplication,
    JobVacancy,
    KnowledgeVisibility,
    RecruitmentApplicationStatus,
    VacancyStatus,
    Visit,
    VisitStatus,
    VisitType,
)
from app.security.tenancy import tenant_context
from tests.conftest import PASSWORD, login_platform, login_staff, login_visitor


def _seed_platform_world(seed):
    seed.manager("pm@hostly.test")

    co_active = seed.company("acme", status="active", name="Acme Systems")
    app_active = seed.application(co_active, status="approved", reference="HST-ACME01")
    seed.staff(co_active, "admin@acme.test", "company_admin", name="Ada Admin")
    sales = seed.department(co_active, "Sales")
    seed.employee(co_active, sales, "Hidden Secret Employee", employee_code="EMP-PRIV1")

    co_pend = seed.company("nova", status="inactive", name="Nova Labs")
    app_pend = seed.application(co_pend, status="pending", reference="HST-NOVA02")
    seed.staff(co_pend, "lead@nova.test", "company_admin", name="Nadia Lead")

    co_susp = seed.company("oldco", status="suspended", name="OldCo Traders")
    app_susp = seed.application(co_susp, status="approved", reference="HST-OLD03")

    vis = seed.visitor("private.visitor@hostly.test", full_name="Private Visitor Name")
    now_utc = datetime.now(UTC)

    with seed.app.app_context(), tenant_context(co_active):
        ca = db.session.get(CompanyApplication, app_active)
        ca.industry = "Software"
        ca.city = "Kochi"
        ca.country = "India"

        db.session.add(
            Appointment(
                company_id=co_active,
                visitor_id=vis,
                department_id=sales,
                reference="APT-PRIV999",
                purpose="Confidential board visit",
                scheduled_date=now_utc.date() + timedelta(days=2),
                start_time=time(10, 0),
                end_time=time(10, 30),
                starts_at=now_utc + timedelta(days=2),
                ends_at=now_utc + timedelta(days=2, minutes=30),
                status=AppointmentStatus.APPROVED.value,
            )
        )
        db.session.add(
            Visit(
                company_id=co_active,
                appointment_id=None,
                visitor_id=None,
                department_id=sales,
                visit_type=VisitType.WALK_IN.value,
                status=VisitStatus.CHECKED_IN.value,
                visitor_name="Walkin Secret Guest",
                visitor_phone="+91-9111111111",
                purpose="Private walk-in purpose",
                checked_in_at=now_utc,
            )
        )
        vac = JobVacancy(
            company_id=co_active,
            department_id=sales,
            title="Private Role Title",
            location="Kochi",
            employment_type="Full-time",
            description="Role desc",
            status=VacancyStatus.PUBLISHED.value,
            published_at=now_utc,
        )
        db.session.add(vac)
        db.session.flush()
        db.session.add(
            JobApplication(
                company_id=co_active,
                vacancy_id=vac.id,
                visitor_id=vis,
                reference="REC-PRIV888",
                is_general_interest=False,
                applicant_name="Applicant Secret CV",
                applicant_email="private.visitor@hostly.test",
                consent_acknowledged=True,
                status=RecruitmentApplicationStatus.RECEIVED.value,
            )
        )
        db.session.add(
            CompanyKnowledgeItem(
                company_id=co_active,
                title="Private Staff Knowledge Title",
                visibility=KnowledgeVisibility.STAFF_ONLY.value,
                content="Internal SOP secret text",
                is_active=True,
            )
        )
        db.session.commit()

    return {
        "co_active": co_active,
        "app_active": app_active,
        "co_pend": co_pend,
        "app_pend": app_pend,
        "co_susp": co_susp,
        "app_susp": app_susp,
    }


def test_platform_overview_sidebar_and_privacy_boundary(client, seed):
    ids = _seed_platform_world(seed)
    assert login_platform(client, "pm@hostly.test", PASSWORD).status_code == 302

    res = client.get("/platform/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    # Sidebar group structure & existing routes preserved
    sidebar = html.split("<aside", 1)[1].split("</aside>", 1)[0]
    for href in (
        'href="/platform/"',
        'href="/platform/applications"',
        'href="/platform/companies"',
        'href="/platform/models"',
        'href="/platform/audit"',
        'href="/platform/account/password"',
    ):
        assert href in sidebar

    # Clickable KPI cards & preserved existing overview markers
    assert "Registered companies" in html
    assert "Waiting for review" in html
    assert "Active companies" in html
    assert "Inactive or suspended" in html
    assert "1 inactive · 1 suspended" in html
    assert "Recent applications" in html
    assert "Recent companies" in html
    assert "Tenant data privacy boundary" in html
    assert 'href="/platform/companies?status=active"' in html
    assert 'href="/platform/applications?status=pending"' in html

    # Operational privacy: private operational data never appears on any platform page
    for path in (
        "/platform/",
        "/platform/companies",
        f"/platform/companies/{ids['co_active']}",
        f"/platform/applications/{ids['app_active']}",
        "/platform/audit",
    ):
        page_html = client.get(path).get_data(as_text=True)
        for secret in (
            "APT-PRIV999",
            "Confidential board visit",
            "Hidden Secret Employee",
            "EMP-PRIV1",
            "Walkin Secret Guest",
            "REC-PRIV888",
            "Applicant Secret CV",
            "Private Staff Knowledge Title",
            "Internal SOP secret text",
        ):
            assert secret not in page_html

    # CSS includes platform hover accent
    assert ".platform .stat-card:hover" in client.get("/static/css/components.css").get_data(as_text=True)


def test_platform_companies_search_filters_detail_and_status_transitions(client, app, seed):
    ids = _seed_platform_world(seed)
    assert login_platform(client, "pm@hostly.test", PASSWORD).status_code == 302

    # Search by company name & slug
    by_name = client.get("/platform/companies?q=Nova").get_data(as_text=True)
    assert "Nova Labs" in by_name
    assert "Acme Systems" not in by_name

    by_slug = client.get("/platform/companies?q=oldco").get_data(as_text=True)
    assert "OldCo Traders" in by_slug and "Acme Systems" not in by_slug

    # Filter by status & approval state
    pend_apps = client.get("/platform/companies?approval=pending").get_data(as_text=True)
    assert "Nova Labs" in pend_apps and "Acme Systems" not in pend_apps

    susp_cos = client.get("/platform/companies?status=suspended").get_data(as_text=True)
    assert "OldCo Traders" in susp_cos and "Nova Labs" not in susp_cos

    # Company detail renders authorized onboarding info + Restricted notice without private data
    det_html = client.get(f"/platform/companies/{ids['co_active']}").get_data(as_text=True)
    assert "Registration &amp; profile" in det_html
    assert "HST-ACME01" in det_html
    assert "Kochi" in det_html and "India" in det_html and "Software" in det_html
    assert "Ada Admin" in det_html
    assert "Operational statistics" in det_html and "Restricted" in det_html
    assert "data-confirm=" in det_html

    # Governance actions require platform auth & emit audit logs
    staff_c = app.test_client()
    assert login_staff(staff_c, "acme", "admin@acme.test").status_code == 302
    assert staff_c.get(f"/platform/companies/{ids['co_active']}").status_code == 302
    assert staff_c.post(f"/platform/companies/{ids['co_active']}/suspend").status_code == 302

    vis_c = app.test_client()
    assert login_visitor(vis_c, "private.visitor@hostly.test", PASSWORD).status_code == 302
    assert vis_c.get("/platform/companies").status_code == 302

    # Platform Manager cannot impersonate or enter company staff operational workspaces
    assert client.get("/c/acme/app/overview").status_code == 302
    assert client.get("/c/acme/app/desk").status_code == 302

    # Suspend & reactivate transitions create audit log rows
    assert client.post(
        f"/platform/companies/{ids['co_active']}/suspend",
        data={"reason": "Compliance check"},
    ).status_code == 302
    assert client.post(f"/platform/companies/{ids['co_active']}/reactivate").status_code == 302
    actions = seed.read(lambda: [r.action for r in db.session.scalars(select(AuditLog)).all()])
    assert "company.suspended" in actions
    assert "company.reactivated" in actions


def test_phase6_platform_kpi_counts_reconcile_simplified_models_and_audit(client, seed):
    _seed_platform_world(seed)
    assert login_platform(client, "pm@hostly.test").status_code == 302

    # 6.1 Overview & Companies reconcile exact status counts from shared helper
    ov_html = client.get("/platform/").get_data(as_text=True)
    co_html = client.get("/platform/companies").get_data(as_text=True)
    assert ov_html.count("platform-stat-card") == 4
    assert "Total: 3" in co_html
    assert "Active: 1" in co_html
    assert "Inactive: 1" in co_html
    assert "Suspended: 1" in co_html
    assert '<p class="stat-value num">3</p>' in ov_html
    assert '<p class="stat-value num">1</p>' in ov_html

    # 6.2 Assistant Models primary view omits CLI command & hashes outside collapsed <details>
    models_html = client.get("/platform/models").get_data(as_text=True)
    primary_surface = models_html.split("<details", 1)[0]
    assert "Assistant Models" in primary_surface
    assert "What this model helps with:" in primary_surface
    assert "flask train-models" not in primary_surface
    assert "SHA-256" not in primary_surface
    assert "Technical details" in models_html

    # 6.3 Audit view uses humanized action & target labels cleanly without raw "(UTC)"
    audit_html = client.get("/platform/audit").get_data(as_text=True)
    assert "Platform audit log" in audit_html
    assert "Details" in audit_html
    assert "Metadata" not in audit_html
    assert "(UTC)" not in audit_html
