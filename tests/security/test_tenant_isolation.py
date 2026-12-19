import pytest
from sqlalchemy import exc, select

from app.extensions import db
from app.models import AuditLog, CompanyApplication, Department, Employee, StaffUser
from app.security.tenancy import platform_context, tenant_context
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