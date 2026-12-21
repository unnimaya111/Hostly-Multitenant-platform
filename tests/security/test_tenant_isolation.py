from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import exc, select

from app.extensions import db
from app.models import (
    Appointment,
    AppointmentHistory,
    AssistantConversation,
    AssistantMessage,
    AssistantUsage,
    AuditLog,
    CompanyApplication,
    CompanyHoliday,
    CompanyHour,
    CompanyKnowledgeItem,
    Department,
    Employee,
    JobApplication,
    JobApplicationFile,
    JobApplicationUpdate,
    JobVacancy,
    StaffUser,
    VisitorNotification,
)
from app.models.base import utcnow
from app.security.tenancy import (
    assistant_usage_context,
    platform_context,
    staff_context,
    tenant_context,
    visitor_context,
)
from tests.conftest import login_platform, login_staff


@pytest.fixture()
def two_companies(seed):
    a, b = seed.company("acme-a", name="Acme A"), seed.company("beta-b", name="Beta B")
    seed.staff(a, "admin@a.test", "company_admin")
    seed.staff(a, "desk@a.test", "receptionist")
    seed.staff(b, "admin@b.test", "company_admin")
    seed.application(a)
    seed.application(b)
    return a, b


# ---- Through the website ----

def test_signed_in_staff_of_one_company_cannot_open_another_companys_pages(client, two_companies, seed):
    a, _ = two_companies
    login_staff(client, "acme-a", "admin@a.test")
    assert client.get("/c/acme-a/app/overview").status_code == 200
    assert client.get("/c/beta-b/app/overview").status_code == 403
    assert client.get("/c/beta-b/app/today").status_code == 403
    audit = seed.read(
        lambda: db.session.scalars(select(AuditLog).where(AuditLog.action == "auth.cross_tenant_denied")).all(),
        company_id=a,
    )
    assert len(audit) == 2 and all(row.company_id == a for row in audit)


def test_credentials_only_work_at_their_own_companys_login(client, two_companies):
    assert login_staff(client, "beta-b", "admin@a.test").status_code == 401
    assert login_staff(client, "acme-a", "admin@b.test").status_code == 401


def test_changing_the_company_in_the_url_does_not_move_the_session(client, two_companies):
    login_staff(client, "acme-a", "admin@a.test")
    token = client.get_cookie("hostly_staff", path="/c").value
    other = client.application.test_client()
    other.set_cookie("hostly_staff", token, path="/c")
    assert other.get("/c/beta-b/app/overview").status_code == 403


def test_company_users_cannot_reach_the_platform_workspace(client, two_companies):
    login_staff(client, "acme-a", "admin@a.test")
    assert client.get("/platform/").status_code == 302
    assert client.post("/platform/logout").status_code == 302


def test_platform_overview_counts_real_records_only(client, seed):
    seed.manager()
    login_platform(client)
    assert b"No companies yet" in client.get("/platform/").data
    company = seed.company("acme")
    seed.application(company, "pending")
    html = client.get("/platform/").get_data(as_text=True)
    assert "No companies yet" not in html and "Applications waiting for review" in html


# ---- Inside the database (row level security) ----

def test_each_company_only_sees_its_own_rows(app, two_companies):
    a, b = two_companies
    with app.app_context():
        with tenant_context(a):
            assert {u.email for u in db.session.scalars(select(StaffUser))} == {"admin@a.test", "desk@a.test"}
            assert len(db.session.scalars(select(CompanyApplication)).all()) == 1
        with tenant_context(b):
            assert {u.email for u in db.session.scalars(select(StaffUser))} == {"admin@b.test"}


def test_no_tenant_context_means_no_rows(app, two_companies):
    with app.app_context():
        assert db.session.scalars(select(StaffUser)).all() == []
        assert db.session.scalars(select(CompanyApplication)).all() == []


def test_platform_context_is_restricted_by_d2(app, two_companies, seed):
    a, _ = two_companies
    dept_a = seed.department(a, "HR")
    seed.employee(a, dept_a, "Eva")
    with app.app_context(), platform_context():
        # Platform sees applications and company_admin staff rows only, never receptionists or directory data.
        assert len(db.session.scalars(select(CompanyApplication)).all()) == 2
        staff_rows = db.session.scalars(select(StaffUser)).all()
        assert {u.email for u in staff_rows} == {"admin@a.test", "admin@b.test"}
        assert all(u.role == "company_admin" for u in staff_rows)
        assert db.session.scalars(select(Department)).all() == []
        assert db.session.scalars(select(Employee)).all() == []
        # Platform cannot write a department or a receptionist row either.
        db.session.add(Department(company_id=a, name="Illegal"))
        with pytest.raises(exc.DBAPIError, match="row-level security"):
            db.session.flush()
        db.session.rollback()
        db.session.add(
            StaffUser(
                company_id=a,
                email="desk2@a.test",
                login_id="desk2",
                full_name="Desk Two",
                password_hash="!",
                role="receptionist",
            )
        )
        with pytest.raises(exc.DBAPIError, match="row-level security"):
            db.session.flush()
        db.session.rollback()


def test_a_query_that_forgets_its_tenant_filter_still_cannot_leak(app, two_companies):
    """The unfiltered select is exactly the bug RLS exists to contain."""
    a, _ = two_companies
    with app.app_context(), tenant_context(a):
        emails = {u.email for u in db.session.scalars(select(StaffUser))}  # no WHERE company_id
        assert "admin@b.test" not in emails


def test_cannot_write_a_row_for_another_company(app, two_companies):
    a, b = two_companies
    with app.app_context(), tenant_context(a):
        db.session.add(StaffUser(company_id=b, email="spy@b.test", full_name="Spy", password_hash="h", role="receptionist"))
        with pytest.raises(exc.DBAPIError, match="row-level security"):
            db.session.flush()
        db.session.rollback()


def test_cannot_move_a_row_to_another_company(app, two_companies):
    a, b = two_companies
    with app.app_context(), tenant_context(a):
        with pytest.raises(exc.DBAPIError, match="row-level security"):
            db.session.execute(db.text("UPDATE staff_users SET company_id = :b"), {"b": b})
        db.session.rollback()


def test_audit_entries_are_readable_only_within_their_company(app, two_companies):
    a, b = two_companies
    with app.app_context(), platform_context():
        db.session.add_all([
            AuditLog(action="x.a", actor_audience="staff", company_id=a),
            AuditLog(action="x.b", actor_audience="staff", company_id=b),
            AuditLog(action="x.invite_a", actor_audience="platform", company_id=a),
            AuditLog(action="x.platform", actor_audience="platform"),
        ])
        db.session.commit()
    with app.app_context():
        with tenant_context(a):
            assert [r.action for r in db.session.scalars(select(AuditLog))] == ["x.a", "x.invite_a"]
        with tenant_context(b):
            assert [r.action for r in db.session.scalars(select(AuditLog))] == ["x.b"]
        with platform_context():
            assert [r.action for r in db.session.scalars(select(AuditLog))] == ["x.invite_a", "x.platform"]
        assert db.session.scalars(select(AuditLog)).all() == []  # nothing without a context


def test_company_hours_and_holidays_enforce_tenant_and_d2_rls(app, two_companies):
    a, b = two_companies
    with app.app_context():
        with tenant_context(a):
            db.session.add(CompanyHour(company_id=a, day_of_week=0, is_open=True, open_time=time(9, 0), close_time=time(17, 0)))
            db.session.add(CompanyHoliday(company_id=a, holiday_date=date(2026, 8, 15), name="Independence Day"))
            db.session.commit()
        with tenant_context(b):
            db.session.add(CompanyHour(company_id=b, day_of_week=0, is_open=True, open_time=time(10, 0), close_time=time(18, 0)))
            db.session.add(CompanyHoliday(company_id=b, holiday_date=date(2026, 12, 25), name="Company Break"))
            db.session.commit()

        with tenant_context(a):
            assert len(db.session.scalars(select(CompanyHour)).all()) == 1
            assert [h.name for h in db.session.scalars(select(CompanyHoliday))] == ["Independence Day"]
            db.session.add(CompanyHoliday(company_id=b, holiday_date=date(2026, 1, 1), name="Intrusion"))
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        with platform_context():
            # D2: Platform Manager never reads or writes company scheduling rows.
            assert db.session.scalars(select(CompanyHour)).all() == []
            assert db.session.scalars(select(CompanyHoliday)).all() == []
            db.session.add(CompanyHour(company_id=a, day_of_week=1, is_open=True, open_time=time(9, 0), close_time=time(17, 0)))
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        assert db.session.scalars(select(CompanyHour)).all() == []
        assert db.session.scalars(select(CompanyHoliday)).all() == []


def test_appointments_history_and_notifications_enforce_rls_d2_and_append_only(app, two_companies, seed):
    a, b = two_companies
    dept_a = seed.department(a, "Sales")
    dept_b = seed.department(b, "Support")
    va = seed.visitor("va@hostly.test", full_name="Visitor A")
    vb = seed.visitor("vb@hostly.test", full_name="Visitor B")

    day = date.today() + timedelta(days=2)
    starts = datetime.combine(day, time(10, 0), tzinfo=UTC)
    ends = datetime.combine(day, time(10, 30), tzinfo=UTC)

    with app.app_context():
        with tenant_context(a), visitor_context(va):
            appt_a = Appointment(
                company_id=a,
                visitor_id=va,
                department_id=dept_a,
                reference="APT-AAAA1111",
                purpose="Visit A",
                scheduled_date=day,
                start_time=time(10, 0),
                end_time=time(10, 30),
                starts_at=starts,
                ends_at=ends,
            )
            db.session.add(appt_a)
            db.session.flush()
            db.session.add(
                AppointmentHistory(
                    company_id=a,
                    appointment_id=appt_a.id,
                    visitor_id=va,
                    to_status="Pending",
                    actor_audience="visitor",
                    actor_id=va,
                    scheduled_date=day,
                    start_time=time(10, 0),
                )
            )
            db.session.add(
                VisitorNotification(
                    visitor_id=va,
                    company_id=a,
                    appointment_id=appt_a.id,
                    title="Notif A",
                    message="Hello A",
                )
            )
            db.session.commit()

        with tenant_context(b), visitor_context(vb):
            appt_b = Appointment(
                company_id=b,
                visitor_id=vb,
                department_id=dept_b,
                reference="APT-BBBB2222",
                purpose="Visit B",
                scheduled_date=day,
                start_time=time(11, 0),
                end_time=time(11, 30),
                starts_at=starts + timedelta(hours=1),
                ends_at=ends + timedelta(hours=1),
            )
            db.session.add(appt_b)
            db.session.flush()
            db.session.add(
                VisitorNotification(
                    visitor_id=vb,
                    company_id=b,
                    appointment_id=appt_b.id,
                    title="Notif B",
                    message="Hello B",
                )
            )
            db.session.commit()

        # Tenant isolation + append-only trigger
        with tenant_context(a):
            assert [x.reference for x in db.session.scalars(select(Appointment))] == ["APT-AAAA1111"]
            assert db.session.scalars(select(VisitorNotification)).all() == []
            hist = db.session.scalar(select(AppointmentHistory))
            hist.note = "tampered"
            with pytest.raises(exc.DBAPIError, match="append-only"):
                db.session.flush()
            db.session.rollback()

        # Visitor isolation
        with visitor_context(va):
            assert [x.reference for x in db.session.scalars(select(Appointment))] == ["APT-AAAA1111"]
            assert [n.title for n in db.session.scalars(select(VisitorNotification))] == ["Notif A"]

        # D2 platform context sees zero rows and cannot write appointments/notifications
        with platform_context():
            assert db.session.scalars(select(Appointment)).all() == []
            assert db.session.scalars(select(AppointmentHistory)).all() == []
            assert db.session.scalars(select(VisitorNotification)).all() == []
            db.session.add(
                VisitorNotification(visitor_id=va, company_id=a, title="Leak", message="Platform write")
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        assert db.session.scalars(select(Appointment)).all() == []
        assert db.session.scalars(select(VisitorNotification)).all() == []


def test_recruitment_rls_composite_fks_and_d2_isolation(app, two_companies, seed):
    a, b = two_companies
    va = seed.visitor("rec_va@example.test", "Rec Visitor A")
    vb = seed.visitor("rec_vb@example.test", "Rec Visitor B")
    dept_a = seed.department(a, "Engineering")
    dept_b = seed.department(b, "Finance")

    with app.app_context():
        with tenant_context(a):
            vac_a = JobVacancy(
                company_id=a,
                department_id=dept_a,
                title="Engineer A",
                employment_type="Full-time",
                description="Role A",
                status="published",
            )
            db.session.add(vac_a)
            db.session.flush()
            app_a = JobApplication(
                company_id=a,
                vacancy_id=vac_a.id,
                visitor_id=va,
                reference="APP-AAAA1111",
                is_general_interest=False,
                applicant_name="Rec Visitor A",
                applicant_email="rec_va@example.test",
                consent_acknowledged=True,
                status="Received",
            )
            db.session.add(app_a)
            db.session.flush()
            db.session.add(
                JobApplicationFile(
                    company_id=a,
                    application_id=app_a.id,
                    visitor_id=va,
                    original_filename="a.pdf",
                    stored_name="a" * 48 + ".pdf",
                    content_type="application/pdf",
                    size_bytes=128,
                    sha256="a" * 64,
                )
            )
            db.session.add(
                JobApplicationUpdate(
                    company_id=a,
                    application_id=app_a.id,
                    visitor_id=va,
                    kind="submitted",
                    to_status="Received",
                    actor_audience="visitor",
                    actor_id=va,
                )
            )
            db.session.commit()

        with tenant_context(b):
            vac_b = JobVacancy(
                company_id=b,
                department_id=dept_b,
                title="Finance B",
                employment_type="Full-time",
                description="Role B",
                status="published",
            )
            db.session.add(vac_b)
            db.session.flush()
            app_b = JobApplication(
                company_id=b,
                vacancy_id=vac_b.id,
                visitor_id=vb,
                reference="APP-BBBB2222",
                is_general_interest=False,
                applicant_name="Rec Visitor B",
                applicant_email="rec_vb@example.test",
                consent_acknowledged=True,
                status="Received",
            )
            db.session.add(app_b)
            db.session.commit()
            vac_b_id = vac_b.id

        # Tenant isolation across companies + append-only update history
        with tenant_context(a):
            assert [v.title for v in db.session.scalars(select(JobVacancy))] == ["Engineer A"]
            assert [x.reference for x in db.session.scalars(select(JobApplication))] == ["APP-AAAA1111"]
            assert len(db.session.scalars(select(JobApplicationFile)).all()) == 1
            upd = db.session.scalar(select(JobApplicationUpdate))
            upd.message = "tampered"
            with pytest.raises(exc.DBAPIError, match="append-only"):
                db.session.flush()
            db.session.rollback()

            # Composite FK stops cross-company vacancy reference even inside tenant context
            db.session.add(
                JobApplication(
                    company_id=a,
                    vacancy_id=vac_b_id,
                    visitor_id=va,
                    reference="APP-CROSS999",
                    is_general_interest=False,
                    applicant_name="Rec Visitor A",
                    applicant_email="rec_va@example.test",
                    consent_acknowledged=True,
                    status="Received",
                )
            )
            with pytest.raises(exc.IntegrityError):
                db.session.flush()
            db.session.rollback()

        # Visitor isolation
        with visitor_context(va):
            assert [x.reference for x in db.session.scalars(select(JobApplication))] == ["APP-AAAA1111"]
            assert len(db.session.scalars(select(JobApplicationFile)).all()) == 1
            assert len(db.session.scalars(select(JobApplicationUpdate)).all()) == 1

        # D2 platform context sees zero recruitment rows and cannot write
        with platform_context():
            assert db.session.scalars(select(JobVacancy)).all() == []
            assert db.session.scalars(select(JobApplication)).all() == []
            assert db.session.scalars(select(JobApplicationFile)).all() == []
            assert db.session.scalars(select(JobApplicationUpdate)).all() == []
            db.session.add(
                JobVacancy(
                    company_id=a,
                    title="Platform Leak",
                    employment_type="Full-time",
                    description="Should fail RLS",
                    status="draft",
                )
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        # Unscoped context sees zero rows
        assert db.session.scalars(select(JobVacancy)).all() == []
        assert db.session.scalars(select(JobApplication)).all() == []
        assert db.session.scalars(select(JobApplicationFile)).all() == []


def test_stage8_1_assistant_rls_isolation(app, two_companies, seed):
    a, b = two_companies
    va = seed.visitor("ai_va@example.test", "AI Visitor A")
    vb = seed.visitor("ai_vb@example.test", "AI Visitor B")
    pm = seed.manager("ai_pm@hostly.test")
    pm2 = seed.manager("ai_pm2@hostly.test")

    with app.app_context():
        with tenant_context(a):
            staff_a1 = db.session.scalar(
                select(StaffUser.id).where(StaffUser.company_id == a, StaffUser.email == "admin@a.test")
            )
            staff_a2 = db.session.scalar(
                select(StaffUser.id).where(StaffUser.company_id == a, StaffUser.email == "desk@a.test")
            )
            db.session.add(
                CompanyKnowledgeItem(
                    company_id=a,
                    title="Alpha Public",
                    content="Public guide for A",
                    visibility="public",
                    created_by_staff_id=staff_a1,
                )
            )
            db.session.commit()

        with tenant_context(b):
            db.session.add(
                CompanyKnowledgeItem(
                    company_id=b,
                    title="Beta Public",
                    content="Public guide for B",
                    visibility="public",
                )
            )
            db.session.commit()

        expires_v = utcnow()
        with visitor_context(va):
            cv_a = AssistantConversation(scope="visitor", visitor_id=va, company_id=a, expires_at=expires_v)
            db.session.add(cv_a)
            db.session.flush()
            cv_a_id = cv_a.id
            db.session.add(
                AssistantMessage(
                    conversation_id=cv_a_id,
                    scope="visitor",
                    visitor_id=va,
                    company_id=a,
                    role="user",
                    content="Visitor A secret question",
                )
            )
            db.session.commit()

        with staff_context(a, staff_a1):
            cs_a = AssistantConversation(scope="staff", company_id=a, staff_user_id=staff_a1, expires_at=expires_v)
            db.session.add(cs_a)
            db.session.flush()
            cs_a_id = cs_a.id
            db.session.add(
                AssistantMessage(
                    conversation_id=cs_a_id,
                    scope="staff",
                    company_id=a,
                    staff_user_id=staff_a1,
                    role="user",
                    content="Staff A1 question",
                )
            )
            db.session.commit()

        with platform_context(pm):
            cp = AssistantConversation(scope="platform", platform_manager_id=pm, expires_at=expires_v)
            db.session.add(cp)
            db.session.flush()
            cp_id = cp.id
            db.session.add(
                AssistantMessage(
                    conversation_id=cp_id,
                    scope="platform",
                    platform_manager_id=pm,
                    role="user",
                    content="Platform note",
                )
            )
            db.session.commit()

        # Knowledge isolated by company + direct SQL negative write across companies
        with tenant_context(a):
            assert [k.title for k in db.session.scalars(select(CompanyKnowledgeItem))] == ["Alpha Public"]
        with tenant_context(b):
            assert [k.title for k in db.session.scalars(select(CompanyKnowledgeItem))] == ["Beta Public"]
            db.session.add(
                CompanyKnowledgeItem(
                    company_id=a,
                    title="Cross Write Fail",
                    content="Blocked by RLS",
                    visibility="public",
                )
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        # Staff chat & messages isolated per-staff-user even within same company
        with staff_context(a, staff_a1):
            assert len(db.session.scalars(select(AssistantConversation)).all()) == 1
            assert len(db.session.scalars(select(AssistantMessage)).all()) == 1
        with staff_context(a, staff_a2):
            assert db.session.scalars(select(AssistantConversation)).all() == []
            assert db.session.scalars(select(AssistantMessage)).all() == []
            db.session.add(
                AssistantMessage(
                    conversation_id=cs_a_id,
                    scope="staff",
                    company_id=a,
                    staff_user_id=staff_a1,
                    role="user",
                    content="Forged staff message",
                )
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        # Visitor B sees zero conversations/messages of Visitor A and cannot insert under Visitor A
        with visitor_context(va):
            assert len(db.session.scalars(select(AssistantConversation)).all()) == 1
            assert len(db.session.scalars(select(AssistantMessage)).all()) == 1
        with visitor_context(vb):
            assert db.session.scalars(select(AssistantConversation)).all() == []
            assert db.session.scalars(select(AssistantMessage)).all() == []
            db.session.add(
                AssistantMessage(
                    conversation_id=cv_a_id,
                    scope="visitor",
                    visitor_id=va,
                    company_id=a,
                    role="user",
                    content="Forged visitor message",
                )
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        # Platform context WITHOUT manager_id cannot read/write any platform chats (tightened OWNER_MATCH)
        with platform_context():
            assert db.session.scalars(select(CompanyKnowledgeItem)).all() == []
            assert db.session.scalars(select(AssistantConversation)).all() == []
            assert db.session.scalars(select(AssistantMessage)).all() == []
            db.session.add(
                AssistantConversation(scope="platform", platform_manager_id=pm, expires_at=expires_v)
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        # Platform Manager 2 sees zero chats/messages of Platform Manager 1 and cannot write for pm1
        with platform_context(pm2):
            assert db.session.scalars(select(AssistantConversation)).all() == []
            assert db.session.scalars(select(AssistantMessage)).all() == []
            db.session.add(
                AssistantMessage(
                    conversation_id=cp_id,
                    scope="platform",
                    platform_manager_id=pm,
                    role="user",
                    content="Cross PM message",
                )
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        # D2 Platform context with verified manager sees only own platform chats, zero tenant/visitor/staff data
        with platform_context(pm):
            assert db.session.scalars(select(CompanyKnowledgeItem)).all() == []
            convs = db.session.scalars(select(AssistantConversation)).all()
            assert len(convs) == 1 and convs[0].scope == "platform"
            db.session.add(
                CompanyKnowledgeItem(
                    company_id=a,
                    title="Platform Write Fail",
                    content="Blocked by RLS",
                    visibility="public",
                )
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        # Usage counters: global user/platform buckets hidden from tenants; company_day isolated by company_id
        with assistant_usage_context():
            db.session.add_all([
                AssistantUsage(
                    bucket_type="company_day",
                    bucket_key=str(a),
                    period_key="2026-12-21",
                    company_id=a,
                    message_count=3,
                ),
                AssistantUsage(
                    bucket_type="user_hour",
                    bucket_key=f"visitor:{va}",
                    period_key="2026-12-21T10",
                    company_id=None,
                    message_count=2,
                ),
                AssistantUsage(
                    bucket_type="platform_month",
                    bucket_key="global",
                    period_key="2026-12",
                    company_id=None,
                    message_count=5,
                ),
            ])
            db.session.commit()

        with tenant_context(a):
            rows_a = db.session.scalars(select(AssistantUsage)).all()
            assert [r.bucket_type for r in rows_a] == ["company_day"]
        with tenant_context(b):
            assert db.session.scalars(select(AssistantUsage)).all() == []
            db.session.add(
                AssistantUsage(
                    bucket_type="platform_month",
                    bucket_key="global",
                    period_key="2026-13",
                    company_id=None,
                    message_count=1,
                )
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        # Unscoped context sees zero rows across all Stage 8.1 tables
        assert db.session.scalars(select(AssistantUsage)).all() == []
        assert db.session.scalars(select(CompanyKnowledgeItem)).all() == []
        assert db.session.scalars(select(AssistantConversation)).all() == []
        assert db.session.scalars(select(AssistantMessage)).all() == []