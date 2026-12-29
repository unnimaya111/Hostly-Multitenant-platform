from datetime import time

from sqlalchemy import select

from app.extensions import db
from app.models import (
    AccountStatus,
    AuditLog,
    AuthSession,
    CompanyHour,
    PlatformManager,
    StaffUser,
    Visitor,
)
from app.security.auth import verify_password
from tests.conftest import PASSWORD, login_platform, login_staff, login_visitor


def test_visitor_registration_hashes_password_and_rejects_duplicates_and_bad_input(client, seed):
    bad = client.post(
        "/visitor/register",
        data={
            "full_name": "   ",
            "email": "not-an-email",
            "phone": "bad<phone>",
            "password": "short",
            "confirm_password": "different-password",
        },
    )
    assert bad.status_code == 422
    body = bad.get_data(as_text=True)
    assert "Full name is required." in body
    assert "Enter a valid email address." in body
    assert "Enter a valid phone number" in body
    assert "Use at least 12 characters." in body
    assert "Passwords do not match." in body
    assert seed.read(lambda: db.session.scalars(select(Visitor)).all()) == []

    # Successful registration signs visitor in cleanly and never creates staff/platform rows
    ok = client.post(
        "/visitor/register",
        data={
            "full_name": "Ananya Menon",
            "email": "Ananya@Example.TEST ",
            "phone": "+91 9876543210",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )
    assert ok.status_code == 302 and ok.headers["Location"].endswith("/visitor/")
    assert client.get_cookie("hostly_visitor", path="/") is not None

    visitor = seed.read(lambda: db.session.scalar(select(Visitor)))
    assert visitor is not None
    assert visitor.email == "ananya@example.test"
    assert visitor.full_name == "Ananya Menon"
    assert visitor.phone == "+91 9876543210"
    assert visitor.status == AccountStatus.ACTIVE.value
    assert visitor.password_hash.startswith("scrypt:") and PASSWORD not in visitor.password_hash
    assert verify_password(visitor.password_hash, PASSWORD)
    assert seed.read(lambda: db.session.scalars(select(PlatformManager)).all()) == []
    assert seed.read(lambda: db.session.scalars(select(StaffUser)).all()) == []

    # Duplicate email (ignoring case) blocked on a separate client
    other = client.application.test_client()
    dup = other.post(
        "/visitor/register",
        data={
            "full_name": "Imposter",
            "email": "ANANYA@example.test",
            "phone": "",
            "password": "another-strong-password",
            "confirm_password": "another-strong-password",
        },
    )
    assert dup.status_code == 422
    assert "An account with this email already exists." in dup.get_data(as_text=True)
    assert len(seed.read(lambda: db.session.scalars(select(Visitor)).all())) == 1


def test_visitor_login_logout_lockout_and_access_portal_integration(client, seed):
    vid = seed.visitor(email="v@hostly.test", full_name="Vera Visitor")

    # Access Portal Visitor tab contains real POST sign-in form and registration link
    portal = client.get("/access?tab=visitor").get_data(as_text=True)
    assert 'action="/visitor/login"' in portal
    assert 'href="/visitor/register"' in portal
    assert "disabled" not in portal

    # Wrong password returns generic 401 and locks after 5 failed attempts
    for _ in range(5):
        res = login_visitor(client, "v@hostly.test", "wrong-password-123")
        assert res.status_code == 401
        assert "The email or password is not correct, or the account is temporarily locked." in res.get_data(as_text=True)
        assert client.get_cookie("hostly_visitor", path="/") is None

    # Even right password fails while locked
    assert login_visitor(client, "v@hostly.test", PASSWORD).status_code == 401

    # Fresh active visitor can sign in, open dashboard, and sign out cleanly
    seed.visitor(email="v2@hostly.test", full_name="Kiran Kumar")
    assert login_visitor(client, "v2@hostly.test", PASSWORD).status_code == 302
    assert client.get_cookie("hostly_visitor", path="/") is not None

    dash = client.get("/visitor/")
    assert dash.status_code == 200
    dash_html = dash.get_data(as_text=True)
    assert "Welcome, Kiran Kumar" in dash_html
    assert "v2@hostly.test" in dash_html
    assert "Vera Visitor" not in dash_html and "v@hostly.test" not in dash_html
    assert "No active appointments yet" in dash_html

    out = client.post("/visitor/logout")
    assert out.status_code == 302 and "/access?tab=visitor" in out.headers["Location"]
    assert client.get("/visitor/").status_code == 302

    # Disabled visitor cannot sign in
    seed.visitor(email="disabled@hostly.test", status="disabled")
    assert login_visitor(client, "disabled@hostly.test", PASSWORD).status_code == 401
    assert vid is not None


def test_visitor_account_security_password_change_and_cross_visitor_isolation(client, app, seed):
    va = seed.visitor(email="alice@hostly.test", full_name="Alice Visitor", phone="+91-1111111")
    seed.visitor(email="bob@hostly.test", full_name="Bob Private", phone="+91-9999999")

    # Open redirect protection on ?next=
    other = app.test_client()
    assert login_visitor(other, "alice@hostly.test", PASSWORD).status_code == 302
    login_with_bad_next = client.post(
        "/visitor/login",
        data={"email": "alice@hostly.test", "password": PASSWORD, "next": "https://evil.example/phish"},
    )
    assert login_with_bad_next.status_code == 302 and login_with_bad_next.headers["Location"].endswith("/visitor/")

    # Cross-visitor isolation: Alice never sees Bob's account details and profile updates affect only Alice
    acc_html = client.get("/visitor/account").get_data(as_text=True)
    assert "alice@hostly.test" in acc_html and "Bob Private" not in acc_html and "bob@hostly.test" not in acc_html

    prof = client.post(
        "/visitor/account",
        data={"action": "profile", "full_name": "Alice Updated", "phone": "+91-2222222"},
    )
    assert prof.status_code == 302
    assert seed.read(lambda: db.session.get(Visitor, va)).full_name == "Alice Updated"

    # Wrong current password and policy mismatch rejected on password change
    bad_cur = client.post(
        "/visitor/account/password",
        data={
            "action": "password",
            "current_password": "not-her-password",
            "new_password": "new-strong-password-1",
            "confirm_password": "new-strong-password-1",
        },
    )
    assert bad_cur.status_code == 422
    assert "Current password is not correct." in bad_cur.get_data(as_text=True)

    # Valid password change updates hash, keeps current session active, and revokes other active sessions
    new_pw = "calmer-front-desk-2026"
    ok_pw = client.post(
        "/visitor/account/password",
        data={
            "action": "password",
            "current_password": PASSWORD,
            "new_password": new_pw,
            "confirm_password": new_pw,
        },
    )
    assert ok_pw.status_code == 302
    assert client.get("/visitor/").status_code == 200
    assert other.get("/visitor/").status_code == 302  # previous session revoked

    updated = seed.read(lambda: db.session.get(Visitor, va))
    assert verify_password(updated.password_hash, new_pw)
    assert not verify_password(updated.password_hash, PASSWORD)
    actions = seed.read(lambda: [r.action for r in db.session.scalars(select(AuditLog)).all()])
    assert "visitor.password_changed" in actions
    assert "visitor.profile_updated" in actions
    sessions = seed.read(
        lambda: db.session.scalars(select(AuthSession).where(AuthSession.subject_id == va)).all()
    )
    assert sum(1 for s in sessions if s.revoked_at is None) == 1


def test_visitor_vs_staff_and_platform_role_isolation(client, app, seed):
    company = seed.company("acme", status="active", name="Acme Corp")
    seed.staff(company, "admin@acme.test", "company_admin")
    seed.staff(company, None, "receptionist", login_id="desk_acme")
    seed.manager("pm@hostly.test")
    seed.visitor("v@hostly.test", full_name="Vera Visitor")

    # Protected visitor routes require visitor auth (not anonymous, not staff, not platform)
    for path in ("/visitor/", "/visitor/account", "/visitor/account/password", "/visitor/companies/acme"):
        res = client.get(path)
        assert res.status_code == 302 and "/visitor/login" in res.headers["Location"]

    staff_only = app.test_client()
    assert login_staff(staff_only, "acme", "admin@acme.test").status_code == 302
    assert staff_only.get("/visitor/").status_code == 302

    pm_only = app.test_client()
    assert login_platform(pm_only, "pm@hostly.test").status_code == 302
    assert pm_only.get("/visitor/").status_code == 302

    # Signed-in visitor cannot open staff or platform workspaces, and token cookie-swap fails
    assert login_visitor(client, "v@hostly.test", PASSWORD).status_code == 302
    assert client.get("/c/acme/app/overview").status_code == 302
    assert client.get("/c/acme/app/today").status_code == 302
    assert client.get("/platform/").status_code == 302

    token = client.get_cookie("hostly_visitor", path="/").value
    tampered = app.test_client()
    tampered.set_cookie("hostly_staff", token, path="/c")
    tampered.set_cookie("hostly_platform", token, path="/platform")
    assert tampered.get("/c/acme/app/overview").status_code == 302
    assert tampered.get("/platform/").status_code == 302


def test_visitor_company_discovery_and_active_only_entry_points(client, seed):
    acme = seed.company("acme", status="active", name="Acme Corp")
    seed.application(acme, "approved")
    sales = seed.department(acme, "Sales")
    seed.employee(acme, sales, "Hidden Secret Employee", work_email="secret-emp@acme.test")
    seed.staff(acme, "hidden-admin@acme.test", "company_admin")
    with client.application.app_context():
        from app.security.tenancy import tenant_context

        with tenant_context(acme):
            db.session.add(CompanyHour(company_id=acme, day_of_week=0, is_open=True, open_time=time(9, 0), close_time=time(17, 0)))
            db.session.commit()

    beta = seed.company("beta", status="active", name="Beta Services")
    seed.application(beta, "approved")
    inactive = seed.company("pending-co", status="inactive", name="Pending Co")
    seed.application(inactive, "pending")
    paused = seed.company("paused-co", status="suspended", name="Paused Co")
    seed.application(paused, "approved")

    seed.visitor("v@hostly.test", full_name="Vera Visitor")

    # Public active company page links unauthenticated visitor to sign in / register with safe next
    pub = client.get("/c/acme").get_data(as_text=True)
    assert 'href="/visitor/login?next=/visitor/companies/acme"' in pub
    assert 'href="/visitor/register?next=/visitor/companies/acme"' in pub

    assert login_visitor(client, "v@hostly.test", PASSWORD).status_code == 302

    # Public active company page adapts cleanly when visitor is signed in
    pub_signed_in = client.get("/c/acme").get_data(as_text=True)
    assert "Welcome, Vera Visitor" in pub_signed_in
    assert 'href="/visitor/companies/acme"' in pub_signed_in

    # Global visitor accesses active approved companies only, never private staff/employees
    dash_html = client.get("/visitor/").get_data(as_text=True)
    assert "Acme Corp" in dash_html and "Beta Services" in dash_html
    assert "Pending Co" not in dash_html and "Paused Co" not in dash_html

    entry_acme = client.get("/visitor/companies/acme")
    assert entry_acme.status_code == 200
    entry_html = entry_acme.get_data(as_text=True)
    assert "Acme Corp" in entry_html and "Sales" in entry_html and "9:00 AM" in entry_html
    assert "Request an appointment" in entry_html
    assert "Hidden Secret Employee" not in entry_html
    assert "secret-emp@acme.test" not in entry_html
    assert "hidden-admin@acme.test" not in entry_html

    assert client.get("/visitor/companies/beta").status_code == 200
    assert client.get("/visitor/companies/pending-co").status_code == 404
    assert client.get("/visitor/companies/paused-co").status_code == 404
    assert client.get("/visitor/companies/does-not-exist").status_code == 404


def test_visitor_routes_enforce_csrf_and_rate_limiting(app, strict_app, seed):
    seed.visitor("v@hostly.test")

    prev = app.config["WTF_CSRF_ENABLED"]
    app.config["WTF_CSRF_ENABLED"] = True
    c = app.test_client()
    try:
        assert c.post("/visitor/register", data={"email": "new@hostly.test"}).status_code == 400
        assert c.post("/visitor/login", data={"email": "v@hostly.test", "password": PASSWORD}).status_code == 400
    finally:
        app.config["WTF_CSRF_ENABLED"] = prev

    sc = strict_app.test_client()
    statuses = [login_visitor(sc, "v@hostly.test", "wrong-password-1").status_code for _ in range(12)]
    assert statuses[:10] == [401] * 10 and 429 in statuses[10:]


def test_visitor_book_visit_entry_and_all_four_login_forms_autofill(client, seed):
    company = seed.company("acme", status="active", name="Acme Corp")
    seed.application(company, "approved")
    inactive = seed.company("pending-co", status="inactive", name="Pending Co")
    seed.application(inactive, "pending")
    seed.visitor("v@hostly.test", full_name="Vera Visitor")

    # /visitor/book is protected
    unauth = client.get("/visitor/book")
    assert unauth.status_code == 302 and "/visitor/login?next=/visitor/book" in unauth.headers["Location"]

    # Signed-in visitor sees Book a visit and Vacancies nav + page with active approved companies only
    assert login_visitor(client, "v@hostly.test", PASSWORD).status_code == 302
    dash = client.get("/visitor/").get_data(as_text=True)
    assert 'href="/visitor/book"' in dash
    assert 'href="/jobs"' in dash and "Vacancies" in dash

    book = client.get("/visitor/book")
    assert book.status_code == 200
    book_html = book.get_data(as_text=True)
    assert "Acme Corp" in book_html and 'href="/visitor/companies/acme"' in book_html
    assert "Pending Co" not in book_html
    assert "Choose an approved active company" in book_html

    # All four login forms & Access Portal use standards-compliant empty autofill inputs
    access_html = client.get("/access").get_data(as_text=True)
    assert 'id="platform-email" name="email" type="email" autocomplete="username"' in access_html
    assert 'id="platform-password" name="password" type="password" autocomplete="current-password"' in access_html
    assert 'id="visitor-email" name="email" type="email" autocomplete="username"' in access_html
    assert 'id="visitor-password" name="password" type="password" autocomplete="current-password"' in access_html
    assert 'aria-controls="platform-password"' in access_html
    assert 'aria-controls="visitor-password"' in access_html

    plat_html = client.get("/platform/login").get_data(as_text=True)
    assert 'id="email" name="email" type="email" autocomplete="username"' in plat_html
    assert 'id="password" name="password" type="password" autocomplete="current-password"' in plat_html

    comp_html = client.get("/c/acme/login").get_data(as_text=True)
    assert 'id="admin-email" name="email" type="email" autocomplete="username"' in comp_html
    assert 'id="admin-password" name="password" type="password" autocomplete="current-password"' in comp_html
    assert 'id="rec-login-id" name="login_id" type="text" autocomplete="username"' in comp_html
    assert 'id="rec-password" name="password" type="password" autocomplete="current-password"' in comp_html

    anon = client.application.test_client()
    vis_html = anon.get("/visitor/login").get_data(as_text=True)
    assert 'id="email" name="email" type="email" autocomplete="username"' in vis_html
    assert 'id="password" name="password" type="password" autocomplete="current-password"' in vis_html

    # No prefilled demo/default credentials anywhere in rendered login pages
    for page_html in (access_html, plat_html, comp_html, vis_html):
        assert "correct horse battery staple" not in page_html
        assert 'value="admin@' not in page_html
        assert 'value="pm@' not in page_html
        assert 'value="desk_' not in page_html
        assert 'value="reception"' not in page_html
        assert 'value="visitor@' not in page_html

