"""Stage 2 tests: registration, magic-byte uploads, platform review, D2 RLS, D3 invitations, resets, and audit."""
import io
import re
from datetime import timedelta
from pathlib import Path

from sqlalchemy import exc, select

from app.cli import recover_platform_manager
from app.extensions import db
from app.models import (
    ApplicationDocument,
    ApplicationResponseToken,
    AuditLog,
    Company,
    CompanyApplication,
    Department,
    Employee,
    StaffToken,
    StaffUser,
)
from app.models.base import utcnow
from app.security.auth import hash_token
from app.security.tenancy import platform_context, tenant_context
from tests.conftest import PASSWORD, login_platform, login_staff

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
JPG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _reg_payload(slug="acme-new", doc_name="cert.pdf", doc_bytes=PDF_BYTES):
    return {
        "legal_name": "Acme New Pvt Ltd",
        "display_name": "Acme New",
        "slug": slug,
        "company_type": "Private limited",
        "industry": "Software & Technology",
        "business_email": "office@acme-new.test",
        "country": "India",
        "city": "Kochi",
        "address": "101 Marine Drive",
        "rep_name": "Asha Nair",
        "rep_designation": "Director",
        "rep_email": "asha@acme-new.test",
        "proposed_departments": "HR, Engineering",
        "staffing_needs": "1 front desk receptionist",
        "employee_count": "25",
        "document": (io.BytesIO(doc_bytes), doc_name),
    }


def _assert_no_uploads(app):
    upload_dir = Path(app.config["UPLOAD_FOLDER"])
    assert not upload_dir.exists() or list(upload_dir.iterdir()) == []


def _extract_token(html: str, pattern: str) -> str:
    match = re.search(pattern, html)
    assert match, f"Token pattern {pattern!r} not found"
    return match.group(1)


# ---------------------------------------------------------------- Registration & uploads

def test_valid_company_registration_and_applicant_privacy(client, seed, app):
    res = client.post("/register", data=_reg_payload(), content_type="multipart/form-data")
    assert res.status_code == 200
    assert res.headers.get("Cache-Control") == "no-store"
    html = res.get_data(as_text=True)
    ref_match = re.search(r"(HST-[0-9A-F]{8})", html)
    assert ref_match
    ref = ref_match.group(1)

    # Company stays inactive, hidden from public search & public company page, visible on /c/<slug>/login
    assert client.get("/c/acme-new").status_code == 404
    assert "Acme New" not in client.get("/companies?q=Acme").get_data(as_text=True)
    status_page = client.get("/c/acme-new/login")
    assert status_page.status_code == 200 and ref in status_page.get_data(as_text=True)

    # Upload stored outside static/ with random filename
    upload_dir = Path(app.config["UPLOAD_FOLDER"])
    stored_files = list(upload_dir.iterdir())
    assert len(stored_files) == 1
    assert stored_files[0].name != "cert.pdf"
    assert not (Path(app.static_folder) / stored_files[0].name).exists()


def test_registration_validation_preserves_values_and_rejects_duplicate_slug(client, seed, app):
    seed.company("taken-co")
    bad = client.post(
        "/register",
        data={
            "legal_name": "Draft Co",
            "display_name": "",
            "slug": "taken-co",
            "company_type": "Private limited",
            "industry": "Software & Technology",
            "business_email": "not-an-email",
            "country": "India",
            "city": "Kochi",
            "address": "1 Road",
            "rep_name": "Rep",
            "rep_designation": "CEO",
            "rep_email": "rep@draft.test",
            "proposed_departments": "HR",
            "staffing_needs": "1",
            "employee_count": "0",
        },
        content_type="multipart/form-data",
    )
    assert bad.status_code == 422
    html = bad.get_data(as_text=True)
    assert "Draft Co" in html
    assert "already taken" in html
    assert "valid business email" in html
    _assert_no_uploads(app)


def test_upload_rejects_mismatched_magic_bytes_and_forbidden_types(client, seed, app):
    bad_cases = [
        ("evil.pdf", b"<html><script>alert(1)</script></html>"),
        ("fake.jpg", PNG_BYTES),
        ("vector.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"),
        ("archive.zip", b"PK\x03\x04test"),
        ("empty.pdf", b""),
        ("big.pdf", PDF_BYTES + b"x" * (2 * 1024 * 1024)),
    ]
    for idx, (fname, payload) in enumerate(bad_cases):
        res = client.post(
            "/register",
            data=_reg_payload(slug=f"bad-up-{idx}", doc_name=fname, doc_bytes=payload),
            content_type="multipart/form-data",
        )
        assert res.status_code in (413, 422), fname
        _assert_no_uploads(app)

    # DB failure cleans up stored file so no orphan remains
    from app.extensions import db as _db
    orig_commit = _db.session.commit

    def boom():
        raise RuntimeError("simulated db error")

    _db.session.commit = boom
    try:
        try:
            client.post(
                "/register",
                data=_reg_payload(slug="err-up"),
                content_type="multipart/form-data",
            )
        except RuntimeError:
            pass
    finally:
        _db.session.commit = orig_commit
    _assert_no_uploads(app)

    # Valid PNG and JPEG succeed
    for idx, (fname, payload) in enumerate([("id.png", PNG_BYTES), ("scan.jpeg", JPG_BYTES)]):
        ok = client.post(
            "/register",
            data=_reg_payload(slug=f"good-up-{idx}", doc_name=fname, doc_bytes=payload),
            content_type="multipart/form-data",
        )
        assert ok.status_code == 200


# ---------------------------------------------------------------- Platform review, response link & suspension

def test_platform_review_approval_creates_pending_admin_and_d3_invite(client, seed, app):
    seed.manager()
    client.post("/register", data=_reg_payload(slug="alpha-co"), content_type="multipart/form-data")

    app_id, doc_id = seed.read(
        lambda: (
            db.session.scalars(select(CompanyApplication.id)).one(),
            db.session.scalars(select(ApplicationDocument.id)).one(),
        )
    )

    # Signed out cannot access platform routes or download documents
    assert client.get(f"/platform/applications/{app_id}").status_code == 302
    assert client.get(f"/platform/applications/{app_id}/documents/{doc_id}").status_code == 302

    login_platform(client)
    # Authorised document download works
    dl = client.get(f"/platform/applications/{app_id}/documents/{doc_id}")
    assert dl.status_code == 200 and dl.data == PDF_BYTES
    assert dl.headers["Content-Disposition"].startswith("attachment")
    assert dl.headers.get("Cache-Control") == "no-store"

    # Start review
    assert client.post(f"/platform/applications/{app_id}/review").status_code == 302
    # Cannot start review twice
    dup_rev = client.post(f"/platform/applications/{app_id}/review", follow_redirects=True)
    assert b"Only pending" in dup_rev.data

    # Approve -> shows one-time 72h invite link, admin stays pending with unusable password
    approved = client.post(f"/platform/applications/{app_id}/approve")
    assert approved.status_code == 200
    assert approved.headers.get("Cache-Control") == "no-store"
    invite_token = _extract_token(approved.get_data(as_text=True), r"/c/alpha-co/invite/([A-Za-z0-9_-]+)")

    # Raw token is NOT stored in DB or audit logs
    def check_db():
        tok = db.session.scalars(select(StaffToken)).one()
        assert tok.token_hash == hash_token(invite_token)
        assert tok.token_hash != invite_token
        admin = db.session.scalars(select(StaffUser)).one()
        assert admin.status == "pending" and not admin.password_hash.startswith("scrypt:")
        audits = " ".join(str(a.detail) for a in db.session.scalars(select(AuditLog)))
        assert invite_token not in audits

    seed.read(check_db)

    # Pending admin cannot sign in before activating
    assert login_staff(client, "alpha-co", "asha@acme-new.test", "anything-at-all").status_code == 401

    # Admin activates via D3 invitation link
    staff_client = app.test_client()
    act_page = staff_client.get(f"/c/alpha-co/invite/{invite_token}")
    assert act_page.status_code == 200 and act_page.headers.get("Cache-Control") == "no-store"

    activated = staff_client.post(
        f"/c/alpha-co/invite/{invite_token}",
        data={"password": PASSWORD, "confirm_password": PASSWORD},
    )
    assert activated.status_code == 302 and activated.headers["Location"].endswith("/c/alpha-co/app/overview")
    assert staff_client.get("/c/alpha-co/app/overview").status_code == 200

    # Single-use: second attempt fails
    assert staff_client.get(f"/c/alpha-co/invite/{invite_token}").status_code == 404

    # Company Admin sees platform-issued admin invitation notice in Receptionists view
    rec_page = staff_client.get("/c/alpha-co/app/receptionists").get_data(as_text=True)
    assert "Company Admin invitation created" in rec_page


def test_request_information_one_time_168h_link_and_verification(client, seed, app):
    seed.manager()
    client.post("/register", data=_reg_payload(slug="info-co"), content_type="multipart/form-data")
    app_id, ref = seed.read(
        lambda: db.session.execute(
            select(CompanyApplication.id, CompanyApplication.reference)
        ).one()
    )
    login_platform(client)

    # Blank request message rejected
    bad_req = client.post(f"/platform/applications/{app_id}/request-info", data={"message": "   "})
    assert bad_req.status_code == 422

    ok_req = client.post(
        f"/platform/applications/{app_id}/request-info",
        data={"message": "Please upload a clearer tax certificate."},
    )
    assert ok_req.status_code == 200 and ok_req.headers.get("Cache-Control") == "no-store"
    resp_token = _extract_token(ok_req.get_data(as_text=True), r"/register/respond/([A-Za-z0-9_-]+)")

    # Verify 168-hour expiry and hashed storage
    def check_token():
        tok = db.session.scalars(select(ApplicationResponseToken)).one()
        assert tok.token_hash == hash_token(resp_token)
        delta = tok.expires_at - tok.created_at
        assert abs(delta.total_seconds() - 168 * 3600) < 5

    seed.read(check_token)

    # Anonymous viewer does NOT see company details on GET
    anon = app.test_client()
    get_resp = anon.get(f"/register/respond/{resp_token}")
    assert get_resp.status_code == 200 and get_resp.headers.get("Cache-Control") == "no-store"
    assert "Acme New" not in get_resp.get_data(as_text=True)

    # Wrong reference/email cannot submit
    wrong = anon.post(
        f"/register/respond/{resp_token}",
        data={"reference": "HST-WRONG999", "rep_email": "wrong@example.test", "message": "Hi"},
    )
    assert wrong.status_code == 422

    # Valid submission with optional PNG upload succeeds and consumes token
    done = anon.post(
        f"/register/respond/{resp_token}",
        data={
            "reference": ref,
            "rep_email": "asha@acme-new.test",
            "message": "Attached updated scan.",
            "document": (io.BytesIO(PNG_BYTES), "tax.png"),
        },
        content_type="multipart/form-data",
    )
    assert done.status_code == 200 and b"Response submitted" in done.data

    # Single-use: reusing returns 404
    assert anon.get(f"/register/respond/{resp_token}").status_code == 404

    # Expired (>168h) response token fails
    ok_req2 = client.post(
        f"/platform/applications/{app_id}/request-info",
        data={"message": "One more detail please."},
    )
    resp_token2 = _extract_token(ok_req2.get_data(as_text=True), r"/register/respond/([A-Za-z0-9_-]+)")

    def expire_it():
        tok = db.session.scalars(
            select(ApplicationResponseToken).where(ApplicationResponseToken.token_hash == hash_token(resp_token2))
        ).one()
        tok.expires_at = utcnow() - timedelta(minutes=1)
        db.session.commit()

    seed.read(expire_it)
    assert anon.get(f"/register/respond/{resp_token2}").status_code == 404


def test_rejection_cancellation_and_suspension_revokes_sessions(client, seed, app):
    seed.manager()
    login_platform(client)

    # Rejection preserves /c/<slug>/login with actual reason
    app.test_client().post("/register", data=_reg_payload(slug="rej-co"), content_type="multipart/form-data")
    rej_id = seed.read(lambda: db.session.scalars(select(CompanyApplication.id)).one())
    assert client.post(f"/platform/applications/{rej_id}/reject", data={"reason": " "}).status_code == 422
    assert client.post(f"/platform/applications/{rej_id}/reject", data={"reason": "Document unreadable."}).status_code == 302
    login_page = client.get("/c/rej-co/login")
    assert login_page.status_code == 200 and b"Document unreadable." in login_page.data
    assert client.get("/companies?q=Acme").get_data(as_text=True).find("rej-co") == -1

    # Suspension revokes active staff sessions immediately; reactivation does not restore them
    co = seed.company("live-co")
    seed.staff(co, "admin@live.test", "company_admin")
    staff_client = app.test_client()
    login_staff(staff_client, "live-co", "admin@live.test")
    assert staff_client.get("/c/live-co/app/overview").status_code == 200

    assert client.post(f"/platform/companies/{co}/suspend").status_code == 302
    assert staff_client.get("/c/live-co/app/overview").status_code == 302
    assert client.post(f"/platform/companies/{co}/reactivate").status_code == 302
    # Old cookie remains revoked
    assert staff_client.get("/c/live-co/app/overview").status_code == 302

    # Cancellation moves application and company to cancelled
    app.test_client().post("/register", data=_reg_payload(slug="can-co"), content_type="multipart/form-data")
    can_id = seed.read(
        lambda: db.session.scalars(
            select(CompanyApplication.id).join(Company).where(Company.slug == "can-co")
        ).one()
    )
    assert client.post(f"/platform/applications/{can_id}/cancel").status_code == 302
    assert "cancelled" in client.get("/c/can-co/login").get_data(as_text=True).lower()


# ---------------------------------------------------------------- Receptionists, D3 rules, resets, password change

def test_receptionist_invite_lifecycle_revoke_expiry_disable_and_reset(client, seed, app):
    a = seed.company("acme")
    b = seed.company("beta")
    seed.staff(a, "admin@acme.test", "company_admin")
    b_rec = seed.staff(b, "desk@beta.test", "receptionist")
    login_staff(client, "acme", "admin@acme.test")

    # Invite receptionist
    inv1 = client.post(
        "/c/acme/app/receptionists/invite",
        data={"full_name": "Rita Desk", "email": "rita@acme.test"},
    )
    assert inv1.status_code == 200 and inv1.headers.get("Cache-Control") == "no-store"
    tok1 = _extract_token(inv1.get_data(as_text=True), r"/c/acme/invite/([A-Za-z0-9_-]+)")

    # Re-inviting same pending receptionist cancels previous active invite
    inv2 = client.post(
        "/c/acme/app/receptionists/invite",
        data={"full_name": "Rita Desk", "email": "rita@acme.test"},
    )
    tok2 = _extract_token(inv2.get_data(as_text=True), r"/c/acme/invite/([A-Za-z0-9_-]+)")
    assert tok1 != tok2
    assert client.get(f"/c/acme/invite/{tok1}").status_code == 404

    # Revoking cancels tok2
    tok2_id = seed.read(
        lambda: db.session.scalars(select(StaffToken.id).where(StaffToken.token_hash == hash_token(tok2))).one(),
        company_id=a,
    )
    assert client.post(f"/c/acme/app/receptionists/invitations/{tok2_id}/revoke").status_code == 302
    assert client.get(f"/c/acme/invite/{tok2}").status_code == 404

    # New invite, verify 72h expiry blocks activation when expired
    inv3 = client.post(
        "/c/acme/app/receptionists/invite",
        data={"full_name": "Rita Desk", "email": "rita@acme.test"},
    )
    tok3 = _extract_token(inv3.get_data(as_text=True), r"/c/acme/invite/([A-Za-z0-9_-]+)")

    def age_invite():
        t = db.session.scalars(select(StaffToken).where(StaffToken.token_hash == hash_token(tok3))).one()
        t.expires_at = utcnow() - timedelta(minutes=1)
        db.session.commit()

    seed.read(age_invite, company_id=a)
    assert client.get(f"/c/acme/invite/{tok3}").status_code == 404

    # Fresh invite -> activate -> lands on /c/acme/app/today as receptionist
    inv4 = client.post(
        "/c/acme/app/receptionists/invite",
        data={"full_name": "Rita Desk", "email": "rita@acme.test"},
    )
    tok4 = _extract_token(inv4.get_data(as_text=True), r"/c/acme/invite/([A-Za-z0-9_-]+)")
    rec_client = app.test_client()
    act = rec_client.post(
        f"/c/acme/invite/{tok4}",
        data={"password": PASSWORD, "confirm_password": PASSWORD},
    )
    assert act.status_code == 302 and act.headers["Location"].endswith("/c/acme/app/today")
    assert rec_client.get("/c/acme/app/today").status_code == 200
    assert rec_client.get("/c/acme/app/receptionists").status_code == 403  # receptionist cannot manage staff

    # Cross-company protection: admin A cannot manage beta's receptionist
    assert client.post(f"/c/acme/app/receptionists/{b_rec}/disable").status_code == 404
    assert client.post(f"/c/beta/app/receptionists/{b_rec}/disable").status_code == 403

    # 1-hour password reset for receptionist
    rita_id = seed.read(
        lambda: db.session.scalars(select(StaffUser.id).where(StaffUser.email == "rita@acme.test")).one(),
        company_id=a,
    )
    rst = client.post(f"/c/acme/app/receptionists/{rita_id}/reset")
    assert rst.status_code == 200 and rst.headers.get("Cache-Control") == "no-store"
    rtok = _extract_token(rst.get_data(as_text=True), r"/c/acme/reset/([A-Za-z0-9_-]+)")

    # Verify 1h expiry enforced
    def check_reset_expiry():
        t = db.session.scalars(select(StaffToken).where(StaffToken.token_hash == hash_token(rtok))).one()
        assert abs((t.expires_at - t.created_at).total_seconds() - 3600) < 5

    seed.read(check_reset_expiry, company_id=a)
    new_pw = "brand new secret passphrase 99"
    done_reset = app.test_client().post(
        f"/c/acme/reset/{rtok}",
        data={"password": new_pw, "confirm_password": new_pw},
    )
    assert done_reset.status_code == 302
    assert app.test_client().get(f"/c/acme/reset/{rtok}").status_code == 404
    # Old receptionist session was revoked by reset; new password works
    assert rec_client.get("/c/acme/app/today").status_code == 302
    assert login_staff(rec_client, "acme", "rita@acme.test", new_pw).status_code == 302

    # Disabling receptionist revokes session immediately
    assert client.post(f"/c/acme/app/receptionists/{rita_id}/disable").status_code == 302
    assert rec_client.get("/c/acme/app/today").status_code == 302
    assert login_staff(app.test_client(), "acme", "rita@acme.test", new_pw).status_code == 401


def test_platform_admin_reset_and_self_service_password_change_and_cli_recovery(client, seed, app):
    co = seed.company("acme")
    admin_id = seed.staff(co, "admin@acme.test", "company_admin")
    seed.manager()

    # Two sessions for admin@acme.test
    s1 = app.test_client()
    s2 = app.test_client()
    login_staff(s1, "acme", "admin@acme.test")
    login_staff(s2, "acme", "admin@acme.test")

    # Wrong current password fails
    bad_pw = s1.post(
        "/c/acme/app/account/password",
        data={"current_password": "wrong", "new_password": "new passphrase 1234", "confirm_password": "new passphrase 1234"},
    )
    assert bad_pw.status_code == 422

    # Valid password change revokes other session (s2) while keeping s1 active
    ok_pw = s1.post(
        "/c/acme/app/account/password",
        data={"current_password": PASSWORD, "new_password": "new passphrase 1234", "confirm_password": "new passphrase 1234"},
    )
    assert ok_pw.status_code == 302
    assert s1.get("/c/acme/app/overview").status_code == 200
    assert s2.get("/c/acme/app/overview").status_code == 302

    # Platform Manager 1h reset for Company Admin
    login_platform(client)
    rst = client.post(f"/platform/companies/{co}/admins/{admin_id}/reset")
    assert rst.status_code == 200
    rtok = _extract_token(rst.get_data(as_text=True), r"/c/acme/reset/([A-Za-z0-9_-]+)")
    assert app.test_client().post(
        f"/c/acme/reset/{rtok}",
        data={"password": "another passphrase 5678", "confirm_password": "another passphrase 5678"},
    ).status_code == 302

    # CLI recover-platform-manager resets password and revokes active platform sessions
    res = app.test_cli_runner().invoke(
        recover_platform_manager,
        input="pm@hostly.test\nrecovered passphrase 99\nrecovered passphrase 99\n",
    )
    assert res.exit_code == 0
    assert client.get("/platform/").status_code == 302
    assert login_platform(client, "pm@hostly.test", "recovered passphrase 99").status_code == 302


def test_d2_platform_audit_and_staff_token_rls_restrictions(client, seed, app):
    co = seed.company("acme")
    rec_id = seed.staff(co, "desk@acme.test", "receptionist")
    admin_id = seed.staff(co, "admin@acme.test", "company_admin")
    dept_id = seed.department(co, "HR")
    seed.employee(co, dept_id, "Eve")
    seed.manager()

    # Seed a receptionist token and a staff audit event inside company context
    with app.app_context(), tenant_context(co):
        db.session.add(
            StaffToken(
                company_id=co,
                staff_user_id=rec_id,
                purpose="invite",
                token_hash=hash_token("rec-secret"),
                issued_by_audience="staff",
                expires_at=utcnow() + timedelta(hours=72),
            )
        )
        db.session.add(
            AuditLog(action="directory.secret_staff_action", actor_audience="staff", company_id=co)
        )
        db.session.commit()

    # Platform context cannot read receptionist tokens, departments, employees, or staff audit events
    with app.app_context(), platform_context():
        assert db.session.scalars(select(StaffToken)).all() == []
        assert db.session.scalars(select(Department)).all() == []
        assert db.session.scalars(select(Employee)).all() == []
        assert [u.id for u in db.session.scalars(select(StaffUser)).all()] == [admin_id]
        # Platform cannot insert a StaffToken pointing to a receptionist
        db.session.add(
            StaffToken(
                company_id=co,
                staff_user_id=rec_id,
                purpose="reset",
                token_hash=hash_token("illegal-admin-token"),
                issued_by_audience="platform",
                expires_at=utcnow() + timedelta(hours=1),
            )
        )
        try:
            db.session.flush()
            raise AssertionError("Expected RLS error for receptionist token in platform_context")
        except exc.DBAPIError:
            db.session.rollback()

    # /platform/audit hides company staff-internal events
    login_platform(client)
    audit_html = client.get("/platform/audit").get_data(as_text=True)
    assert "platform.login_succeeded" in audit_html
    assert "directory.secret_staff_action" not in audit_html


def test_stage2_csrf_protection(client, seed, app):
    co = seed.company("acme")
    seed.staff(co, "admin@acme.test", "company_admin")
    seed.manager()
    app.config["WTF_CSRF_ENABLED"] = True
    assert client.post("/register", data={}).status_code == 400
    login_platform(client)
    assert client.post(f"/platform/companies/{co}/suspend", data={}).status_code == 400
