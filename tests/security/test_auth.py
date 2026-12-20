from sqlalchemy import select

from app.extensions import db
from app.models import AuditLog, AuthSession, StaffUser
from app.models.base import utcnow
from tests.conftest import PASSWORD, login_platform, login_staff


def _audit_actions(seed, company_id=None):
    return seed.read(lambda: list(db.session.scalars(select(AuditLog.action))), company_id=company_id)


# ---- Platform Manager ----

def test_platform_login_sets_a_secure_cookie_and_opens_the_workspace(client, seed):
    seed.manager()
    response = login_platform(client)
    assert response.status_code == 302 and response.headers["Location"].endswith("/platform/")
    cookie = response.headers["Set-Cookie"]
    assert "hostly_platform=" in cookie and "HttpOnly" in cookie and "SameSite=Lax" in cookie
    assert "Path=/platform" in cookie
    page = client.get("/platform/")
    assert page.status_code == 200 and b"Platform overview" in page.data
    assert b"Platform Manager" in page.data  # the label shown to people
    assert "platform.login_succeeded" in _audit_actions(seed)


def test_sessions_store_only_a_hash_of_the_token(client, seed):
    seed.manager()
    login_platform(client)
    token = client.get_cookie("hostly_platform", path="/platform").value
    stored = seed.read(lambda: db.session.scalar(select(AuthSession.token_hash)))
    assert stored != token and token not in stored and len(stored) == 64


def test_wrong_password_and_unknown_email_give_the_same_answer(client, seed):
    seed.manager()
    wrong = login_platform(client, password="not the password at all")
    unknown = login_platform(client, email="nobody@hostly.test")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.get_data(as_text=True).count("not correct") == unknown.get_data(as_text=True).count("not correct") == 1
    assert _audit_actions(seed).count("platform.login_failed") == 2


def test_account_locks_after_repeated_failures_even_for_the_right_password(client, seed):
    seed.manager()
    for _ in range(5):
        login_platform(client, password="wrong wrong wrong")
    assert login_platform(client).status_code == 401  # correct password, but locked


def test_platform_pages_need_a_session(client, seed):
    assert client.get("/platform/").headers["Location"].endswith("/platform/login")


def test_logout_ends_the_session_on_the_server(client, seed):
    seed.manager()
    login_platform(client)
    token = client.get_cookie("hostly_platform", path="/platform").value
    assert client.post("/platform/logout").status_code == 302
    client.set_cookie("hostly_platform", token, path="/platform")  # replay the old cookie
    assert client.get("/platform/").status_code == 302
    assert seed.read(lambda: db.session.scalar(select(AuthSession.revoked_at))) is not None


def test_idle_sessions_expire(client, seed, app):
    seed.manager()
    login_platform(client)

    def age():
        session = db.session.scalar(select(AuthSession))
        session.last_seen_at = utcnow().replace(year=utcnow().year - 1)
        db.session.commit()

    seed.read(age)
    assert client.get("/platform/").status_code == 302


def test_there_is_no_public_platform_registration(client):
    for path in ("/platform/register", "/platform/signup", "/register/platform"):
        assert client.get(path).status_code == 404
        assert client.post(path).status_code == 404


# ---- Company Portal ----

def test_company_admin_and_receptionist_use_one_login_and_land_in_their_own_workspace(client, seed, app):
    company = seed.company("acme")
    seed.staff(company, "admin@acme.test", "company_admin", name="Ada Admin")
    seed.staff(company, "desk@acme.test", "receptionist", name="Rita Desk")
    admin = login_staff(client, "acme", "admin@acme.test")
    assert admin.status_code == 302 and admin.headers["Location"].endswith("/c/acme/app/overview")
    assert b"Company Admin" in client.get("/c/acme/app/overview").data
    receptionist_client = app.test_client()
    rec = login_staff(receptionist_client, "acme", "desk@acme.test")
    assert rec.headers["Location"].endswith("/c/acme/app/today")
    assert b"Receptionist" in receptionist_client.get("/c/acme/app/today").data


def test_company_login_enforces_role_tabs_and_company_code(client, seed, app):
    company = seed.company("acme")
    seed.staff(company, "admin@acme.test", "company_admin", name="Ada Admin")
    seed.staff(company, "desk@acme.test", "receptionist", name="Rita Desk")

    login_html = client.get("/c/acme/login").get_data(as_text=True)
    assert "Company Admin Login" in login_html
    assert "Receptionist Login" in login_html
    assert "Company Admin Email Address" in login_html
    assert "Receptionist Login ID" in login_html
    assert 'name="login_id"' in login_html
    assert 'name="company_code"' in login_html

    # Cross-role attempts and unknown IDs are rejected with an identical generic error and no sessions
    r_bad_admin = login_staff(
        client, "acme", login_id="admin", login_role="receptionist", company_code="acme"
    )
    r_bad_rec = login_staff(
        client, "acme", "desk@acme.test", login_role="company_admin", company_code="acme"
    )
    r_unknown_rec = login_staff(
        client, "acme", login_id="unknown-id", login_role="receptionist", company_code="acme"
    )
    assert r_bad_admin.status_code == 401
    assert r_bad_rec.status_code == 401
    assert r_unknown_rec.status_code == 401
    err_phrase = "The company code, credentials, or sign-in option is not correct"
    assert err_phrase in r_bad_admin.get_data(as_text=True)
    assert err_phrase in r_bad_rec.get_data(as_text=True)
    assert err_phrase in r_unknown_rec.get_data(as_text=True)
    assert login_staff(
        client, "acme", "admin@acme.test", login_role="super_admin", company_code="acme"
    ).status_code == 401
    assert login_staff(
        client, "acme", "admin@acme.test", login_role="company_admin", company_code="wrong-co"
    ).status_code == 401
    assert seed.read(lambda: db.session.scalar(select(AuthSession.id))) is None

    # Correct role + company code succeed
    admin_resp = login_staff(
        client, "acme", "admin@acme.test", login_role="company_admin", company_code="acme"
    )
    assert admin_resp.status_code == 302 and admin_resp.headers["Location"].endswith("/c/acme/app/overview")

    rec_client = app.test_client()
    rec_resp = login_staff(
        rec_client, "acme", login_id="desk", login_role="receptionist", company_code="acme"
    )
    assert rec_resp.status_code == 302 and rec_resp.headers["Location"].endswith("/c/acme/app/today")

    # Inactive/rejected company blocks receptionist login tab on the server
    pending_co = seed.company("pending-co", status="inactive")
    seed.staff(pending_co, "desk@pending.test", "receptionist", login_id="desk")
    assert login_staff(
        app.test_client(),
        "pending-co",
        login_id="desk",
        login_role="receptionist",
        company_code="pending-co",
    ).status_code == 403
    assert "staff.login_blocked" in _audit_actions(seed, pending_co)


def test_roles_are_enforced_on_the_server(client, seed, app):
    company = seed.company("acme")
    seed.staff(company, "admin@acme.test", "company_admin")
    seed.staff(company, "desk@acme.test", "receptionist", login_id="desk")
    login_staff(client, "acme", login_id="desk", login_role="receptionist")
    assert client.get("/c/acme/app/overview").status_code == 403  # receptionist is not an admin
    other = app.test_client()
    login_staff(other, "acme", "admin@acme.test")
    assert other.get("/c/acme/app/today").status_code == 403  # roles do not blend
    assert "auth.forbidden" in _audit_actions(seed, company)


def test_staff_pages_need_a_session(client, seed):
    seed.company("acme")
    assert client.get("/c/acme/app/overview").headers["Location"].endswith("/c/acme/login")


def test_pending_staff_account_cannot_sign_in(client, seed):
    company = seed.company("acme")
    seed.staff(company, "new@acme.test", status="pending")
    assert login_staff(client, "acme", "new@acme.test").status_code == 401


def test_company_that_is_not_active_cannot_sign_in(client, seed):
    suspended = seed.company("suspendedco", status="suspended")
    seed.staff(suspended, "admin@suspended.test", status="active")
    response = login_staff(client, "suspendedco", "admin@suspended.test")
    assert response.status_code == 403
    assert seed.read(lambda: db.session.scalar(select(AuthSession.id))) is None
    assert "staff.login_blocked" in _audit_actions(seed, suspended)

    cancelled = seed.company("cancelledco", status="cancelled")
    seed.staff(cancelled, "admin@cancelled.test", status="active")
    assert login_staff(client, "cancelledco", "admin@cancelled.test").status_code == 403
    assert "staff.login_blocked" in _audit_actions(seed, cancelled)

    inactive = seed.company("inactiveco", status="inactive")
    seed.staff(inactive, "admin@inactive.test", role="company_admin", status="active")
    seed.staff(inactive, "desk@inactive.test", role="receptionist", status="active", login_id="desk")
    assert login_staff(client, "inactiveco", login_id="desk", login_role="receptionist").status_code == 403
    assert "staff.login_blocked" in _audit_actions(seed, inactive)

    admin_resp = login_staff(client, "inactiveco", "admin@inactive.test")
    assert admin_resp.status_code == 302
    assert admin_resp.headers["Location"].endswith("/c/inactiveco/onboarding")
    assert client.get("/c/inactiveco/app/overview").status_code == 403


def test_suspending_a_company_ends_access_for_signed_in_staff(client, seed):
    company = seed.company("acme")
    seed.staff(company, "admin@acme.test")
    login_staff(client, "acme", "admin@acme.test")
    assert client.get("/c/acme/app/overview").status_code == 200

    def suspend():
        from app.models import Company
        db.session.get(Company, company).status = "suspended"
        db.session.commit()

    seed.read(suspend)
    assert client.get("/c/acme/app/overview").status_code == 302


def test_rejected_company_sees_the_reason_but_cannot_sign_in(client, seed):
    company = seed.company("acme", status="inactive")
    application = seed.application(company, "rejected", reference="HST-REJ001")
    seed.review(company, application, "rejected", "The registration certificate is expired.")
    seed.staff(company, "pending@acme.test", status="pending")
    seed.staff(company, "admin@acme.test", role="company_admin", status="active")
    page = client.get("/c/acme/login")
    html = page.get_data(as_text=True)
    assert page.status_code == 200  # the page opens: no redirect, no bare 403
    assert "The registration certificate is expired." in html
    assert "HST-REJ001" in html and html.index("<form") < html.index("expired")  # reason sits below the form
    assert login_staff(client, "acme", "pending@acme.test").status_code == 401

    login_resp = login_staff(client, "acme", "admin@acme.test")
    assert login_resp.status_code == 302
    assert login_resp.headers["Location"].endswith("/c/acme/onboarding")
    onboarding_html = client.get("/c/acme/onboarding").get_data(as_text=True)
    assert "The registration certificate is expired." in onboarding_html
    assert client.get("/c/acme/app/overview").status_code == 403


def test_status_page_for_other_application_states(client, seed):
    cases = {
        "pending": "waiting for review",
        "under_review": "is being reviewed",
        "information_requested": "Send the tax certificate",
    }
    for index, (status, expected) in enumerate(cases.items()):
        company = seed.company(f"firm-{index}", status="inactive")
        application = seed.application(company, status)
        if status == "information_requested":
            seed.review(company, application, "information_requested", "Send the tax certificate.")
        assert expected in client.get(f"/c/firm-{index}/login").get_data(as_text=True)


def test_status_page_for_suspended_company(client, seed):
    seed.company("acme", status="suspended")
    assert "suspended" in client.get("/c/acme/login").get_data(as_text=True)


def test_active_company_shows_no_status_panel(client, seed):
    seed.company("acme")
    assert "status-panel" not in client.get("/c/acme/login").get_data(as_text=True)


def test_unknown_company_is_a_plain_404(client, seed):
    assert client.get("/c/does-not-exist/login").status_code == 404


def test_there_is_no_employee_login_or_portal(client, seed):
    seed.company("acme")
    for path in ("/employee/login", "/employee", "/c/acme/employee/login", "/c/acme/employee", "/c/acme/app/employee"):
        assert client.get(path).status_code == 404


def test_staff_passwords_are_hashed_in_the_database(seed):
    company = seed.company()
    seed.staff(company, "a@acme.test")
    stored = seed.read(lambda: db.session.scalar(select(StaffUser.password_hash)))
    assert stored != PASSWORD and stored.startswith("scrypt:")


# ---- Separation between the three audiences ----

def test_a_session_from_one_audience_does_not_work_in_another(client, seed, app):
    company = seed.company("acme")
    seed.staff(company, "admin@acme.test")
    seed.manager()
    login_platform(client)
    platform_token = client.get_cookie("hostly_platform", path="/platform").value
    staff_client = app.test_client()
    login_staff(staff_client, "acme", "admin@acme.test")
    staff_token = staff_client.get_cookie("hostly_staff", path="/c").value

    intruder = app.test_client()
    intruder.set_cookie("hostly_staff", platform_token, path="/c")  # platform token in the staff cookie
    assert intruder.get("/c/acme/app/overview").status_code == 302
    intruder.set_cookie("hostly_platform", staff_token, path="/platform")  # staff token in the platform cookie
    assert intruder.get("/platform/").status_code == 302


def test_a_visitor_session_cannot_open_staff_or_platform_pages(client, seed):
    company = seed.company("acme")

    def make_visitor_session():
        import uuid

        from app.security.auth import start_session
        token = start_session("visitor", uuid.uuid4(), company)
        db.session.commit()
        return token

    token = seed.read(make_visitor_session)
    client.set_cookie("hostly_staff", token, path="/c")
    client.set_cookie("hostly_platform", token, path="/platform")
    assert client.get("/c/acme/app/overview").status_code == 302
    assert client.get("/c/acme/app/today").status_code == 302
    assert client.get("/platform/").status_code == 302


# ---- Rate limiting and CSRF ----

def test_platform_login_is_rate_limited(strict_app):
    client = strict_app.test_client()
    statuses = [login_platform(client, password="nope nope nope nope").status_code for _ in range(12)]
    assert statuses[:10] == [401] * 10 and 429 in statuses[10:]
    assert b"Too many attempts" in client.post("/platform/login", data={}).data


def test_company_login_is_rate_limited(seed, strict_app):
    seed.company("acme")
    client = strict_app.test_client()
    statuses = [login_staff(client, "acme", "x@acme.test", "nope nope nope nope").status_code for _ in range(12)]
    assert 429 in statuses


def test_forms_without_a_csrf_token_are_rejected(client, app, seed):
    seed.company("acme")
    app.config["WTF_CSRF_ENABLED"] = True
    assert client.post("/platform/login", data={"email": "a@b.test", "password": "x"}).status_code == 400
    assert client.post("/c/acme/login", data={"email": "a@b.test", "password": "x"}).status_code == 400
    page = client.get("/c/acme/login").get_data(as_text=True)
    assert 'name="csrf_token"' in page


def test_receptionist_authentication_lockout_and_isolation(client, seed, app):
    acme = seed.company("acme", name="Acme Ltd")
    beta = seed.company("beta", name="Beta Ltd")
    seed.staff(acme, None, "receptionist", login_id="desk01", name="Rita Desk", must_change_password=False)
    seed.staff(acme, None, "receptionist", login_id="off01", status="disabled", name="Disabled Desk")
    seed.staff(beta, None, "receptionist", login_id="bdesk", name="Beta Desk", must_change_password=False)

    # Incorrect password, company code, and role are rejected cleanly
    assert login_staff(
        app.test_client(), "acme", login_id="desk01", password="wrong password 123", login_role="receptionist", company_code="acme"
    ).status_code == 401
    assert login_staff(
        app.test_client(), "acme", login_id="desk01", password=PASSWORD, login_role="receptionist", company_code="beta"
    ).status_code == 401
    assert login_staff(
        app.test_client(), "acme", email="desk01", password=PASSWORD, login_role="company_admin", company_code="acme"
    ).status_code == 401
    # Disabled receptionist cannot authenticate
    assert login_staff(
        app.test_client(), "acme", login_id="off01", password=PASSWORD, login_role="receptionist", company_code="acme"
    ).status_code == 401
    # Receptionist from another company cannot sign in to acme
    assert login_staff(
        app.test_client(), "acme", login_id="bdesk", password=PASSWORD, login_role="receptionist", company_code="acme"
    ).status_code == 401

    # Valid receptionist signs into /c/acme/app/today and is blocked from /c/beta/app/today
    ok_client = app.test_client()
    ok = login_staff(
        ok_client, "acme", login_id="DESK01", password=PASSWORD, login_role="receptionist", company_code="acme"
    )
    assert ok.status_code == 302 and ok.headers["Location"].endswith("/c/acme/app/today")
    assert ok_client.get("/c/acme/app/today").status_code == 200
    assert ok_client.get("/c/beta/app/today").status_code == 403

    # Lockout protects active receptionist after 5 failed attempts (dummy/lockout even with right password)
    for _ in range(5):
        assert login_staff(
            app.test_client(), "acme", login_id="desk01", password="bad-password-attempt", login_role="receptionist"
        ).status_code == 401
    assert login_staff(
        app.test_client(), "acme", login_id="desk01", password=PASSWORD, login_role="receptionist"
    ).status_code == 401