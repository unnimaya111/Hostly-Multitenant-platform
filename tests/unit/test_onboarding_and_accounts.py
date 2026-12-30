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
WEBP_BYTES = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x000\x01\x00\x9d\x01*\x01\x00\x01\x00\x00\x00"


def _initial_reg_payload(slug="acme-new", email="asha@acme-new.test", password=PASSWORD, confirm_password=None):
    return {
        "company_name": "Acme New",
        "company_code": slug,
        "admin_email": email,
        "password": password,
        "confirm_password": password if confirm_password is None else confirm_password,
    }


def _complete_reg_payload(
    doc_name="cert.pdf",
    doc_bytes=PDF_BYTES,
    departments=None,
    logo=None,
    cover=None,
    country="India",
    state_region="Kerala",
    city="Kochi",
):
    data = {
        "legal_name": "Acme New Pvt Ltd",
        "display_name": "Acme New",
        "company_type": "Private limited",
        "industry": "Software & Technology",
        "country": country,
        "state_region": state_region,
        "city": city,
        "address": "101 Marine Drive",
        "departments": ["Human Resources", "Engineering"] if departments is None else departments,
        "staffing_needs": "1 front desk receptionist",
        "employee_count": "25",
        "document": (io.BytesIO(doc_bytes), doc_name),
    }
    if logo is not None:
        data["logo"] = (io.BytesIO(logo[1]), logo[0])
    if cover is not None:
        data["cover"] = (io.BytesIO(cover[1]), cover[0])
    return data


def _submit_full_application(
    app,
    slug="acme-new",
    email="asha@acme-new.test",
    doc_name="cert.pdf",
    doc_bytes=PDF_BYTES,
    departments=None,
    logo=None,
    cover=None,
):
    c = app.test_client()
    reg = c.post("/register", data=_initial_reg_payload(slug=slug, email=email))
    assert reg.status_code == 200
    assert login_staff(c, slug, email).status_code == 302
    res = c.post(
        f"/c/{slug}/onboarding/complete",
        data=_complete_reg_payload(
            doc_name=doc_name,
            doc_bytes=doc_bytes,
            departments=departments,
            logo=logo,
            cover=cover,
        ),
        content_type="multipart/form-data",
    )
    assert res.status_code == 302
    assert res.headers["Location"].endswith(f"/c/{slug}/onboarding")
    return c


def _assert_no_uploads(app):
    upload_dir = Path(app.config["UPLOAD_FOLDER"])
    assert not upload_dir.exists() or list(upload_dir.iterdir()) == []


def _extract_token(html: str, pattern: str) -> str:
    match = re.search(pattern, html)
    assert match, f"Token pattern {pattern!r} not found"
    return match.group(1)


# ---------------------------------------------------------------- Registration & uploads

def test_initial_company_registration_and_restricted_onboarding_dashboard(client, seed, app):
    # Initial GET /register contains exactly the 5 required fields
    reg_form_html = client.get("/register").get_data(as_text=True)
    for field in ("company_name", "company_code", "admin_email", "password", "confirm_password"):
        assert field in reg_form_html
    assert "data-password-toggle" in reg_form_html
    for deferred in ("legal_name", "proposed_departments", "document"):
        assert deferred not in reg_form_html

    # Missing or mismatched confirm_password rejected without creating company
    missing_confirm = client.post(
        "/register",
        data=_initial_reg_payload(slug="noconf-co", confirm_password=""),
    )
    assert missing_confirm.status_code == 422
    assert "Please confirm your password." in missing_confirm.get_data(as_text=True)

    mismatch = client.post(
        "/register",
        data=_initial_reg_payload(slug="mismatch-co", confirm_password="different-password-99"),
    )
    assert mismatch.status_code == 422
    assert "Passwords do not match." in mismatch.get_data(as_text=True)
    assert seed.read(lambda: db.session.scalars(select(Company)).all()) == []

    # Validation preserves values and rejects missing fields, invalid email, weak password, and duplicate code
    seed.company("taken-co")
    bad = client.post(
        "/register",
        data={
            "company_name": "Draft Co",
            "company_code": "taken-co",
            "admin_email": "not-an-email",
            "password": "short",
            "confirm_password": "short",
        },
    )
    assert bad.status_code == 422
    bad_html = bad.get_data(as_text=True)
    assert "Draft Co" in bad_html
    assert "already taken" in bad_html
    assert "Enter a valid email address" in bad_html
    assert "at least 12 characters" in bad_html

    # Valid 5-field registration creates inactive company + scrypt-hashed admin and prevents login leak
    ok = client.post("/register", data=_initial_reg_payload())
    assert ok.status_code == 200
    assert ok.headers.get("Cache-Control") == "no-store"
    assert "/c/acme-new/login" in ok.get_data(as_text=True)

    # Company stays inactive and hidden from public search & public company page
    assert client.get("/c/acme-new").status_code == 404
    assert "Acme New" not in client.get("/companies?q=Acme").get_data(as_text=True)

    def check_hashed_admin():
        co = db.session.scalars(select(Company).where(Company.slug == "acme-new")).one()
        assert co.status == "inactive"
        with tenant_context(co.id):
            admin = db.session.scalars(select(StaffUser)).one()
            assert admin.role == "company_admin" and admin.status == "active"
            assert admin.password_hash.startswith("scrypt:") and PASSWORD not in admin.password_hash
            audits = " ".join(str(a.detail) for a in db.session.scalars(select(AuditLog)))
            assert PASSWORD not in audits
        return co.id

    new_co_id = seed.read(check_hashed_admin)

    # Newly registered company logs into restricted onboarding dashboard, NOT operational routes
    staff_client = app.test_client()
    login_resp = login_staff(
        staff_client, "acme-new", "asha@acme-new.test", login_role="company_admin", company_code="acme-new"
    )
    assert login_resp.status_code == 302
    assert login_resp.headers["Location"].endswith("/c/acme-new/onboarding")

    dash = staff_client.get("/c/acme-new/onboarding")
    dash_html = dash.get_data(as_text=True)
    assert dash.status_code == 200
    assert "Acme New" in dash_html and "acme-new" in dash_html
    assert "Complete Registration" in dash_html
    assert "Registration progress" in dash_html
    assert "Initial registration completed" in dash_html
    assert "Company Admin account" in dash_html
    assert "Receptionist accounts" in dash_html
    assert "Unavailable while company status is awaiting approval" in dash_html
    assert "/c/acme-new/onboarding/complete" in dash_html

    for op_path in (
        "/c/acme-new/app/overview",
        "/c/acme-new/app/departments",
        "/c/acme-new/app/receptionists",
        "/c/acme-new/app/staffing",
    ):
        assert staff_client.get(op_path).status_code == 403
    assert staff_client.post(
        "/c/acme-new/app/receptionists/create",
        data={
            "full_name": "Rita",
            "login_id": "rita",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    ).status_code == 403

    # Cross-company isolation: another company cannot open acme-new's onboarding dashboard
    other_co = seed.company("beta-co", status="inactive")
    seed.staff(other_co, "admin@beta.test", role="company_admin", status="active")
    other_client = app.test_client()
    login_staff(other_client, "beta-co", "admin@beta.test")
    assert other_client.get("/c/acme-new/onboarding").status_code == 403
    assert staff_client.get("/c/beta-co/onboarding").status_code == 403
    assert new_co_id != other_co


def test_complete_registration_departments_and_duplicate_submission_prevention(client, seed, app):
    reg_client = app.test_client()
    assert reg_client.post("/register", data=_initial_reg_payload(slug="dept-co", email="lead@dept.test")).status_code == 200
    login_staff(reg_client, "dept-co", "lead@dept.test")

    # Missing or invalid/arbitrary department selection rejected
    no_dept = reg_client.post(
        "/c/dept-co/onboarding/complete",
        data=_complete_reg_payload(departments=[]),
        content_type="multipart/form-data",
    )
    assert no_dept.status_code == 422
    assert "Select at least one planned department." in no_dept.get_data(as_text=True)
    _assert_no_uploads(app)

    bad_dept = reg_client.post(
        "/c/dept-co/onboarding/complete",
        data=_complete_reg_payload(departments=["Arbitrary Made Up Dept"]),
        content_type="multipart/form-data",
    )
    assert bad_dept.status_code == 422
    assert "Only predefined department options are allowed." in bad_dept.get_data(as_text=True)
    _assert_no_uploads(app)

    # Valid multi-department selection succeeds and stores upload outside static/
    ok = reg_client.post(
        "/c/dept-co/onboarding/complete",
        data=_complete_reg_payload(departments=["Human Resources", "Engineering", "IT & Security"]),
        content_type="multipart/form-data",
    )
    assert ok.status_code == 302 and ok.headers["Location"].endswith("/c/dept-co/onboarding")

    dash_html = reg_client.get("/c/dept-co/onboarding").get_data(as_text=True)
    ref_match = re.search(r"(HST-[0-9A-F]{8})", dash_html)
    assert ref_match
    assert "Engineering, Human Resources, IT &amp; Security" in dash_html
    assert "Submit for Approval" not in dash_html

    upload_dir = Path(app.config["UPLOAD_FOLDER"])
    stored_files = list(upload_dir.iterdir())
    assert len(stored_files) == 1
    assert stored_files[0].name != "cert.pdf"
    assert not (Path(app.static_folder) / stored_files[0].name).exists()

    # Duplicate submission does not create a second CompanyApplication
    dup = reg_client.post(
        "/c/dept-co/onboarding/complete",
        data=_complete_reg_payload(),
        content_type="multipart/form-data",
    )
    assert dup.status_code == 302 and dup.headers["Location"].endswith("/c/dept-co/onboarding")
    assert seed.read(lambda: len(db.session.scalars(select(CompanyApplication)).all())) == 1


def test_upload_rejects_mismatched_magic_bytes_and_forbidden_types(client, seed, app):
    reg_client = app.test_client()
    assert reg_client.post("/register", data=_initial_reg_payload(slug="upload-co", email="up@upload.test")).status_code == 200
    login_staff(reg_client, "upload-co", "up@upload.test")

    bad_cases = [
        ("evil.pdf", b"<html><script>alert(1)</script></html>"),
        ("fake.jpg", PNG_BYTES),
        ("vector.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"),
        ("archive.zip", b"PK\x03\x04test"),
        ("empty.pdf", b""),
        ("big.pdf", PDF_BYTES + b"x" * (10 * 1024 * 1024)),
    ]
    for fname, payload in bad_cases:
        res = reg_client.post(
            "/c/upload-co/onboarding/complete",
            data=_complete_reg_payload(doc_name=fname, doc_bytes=payload),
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
            reg_client.post(
                "/c/upload-co/onboarding/complete",
                data=_complete_reg_payload(),
                content_type="multipart/form-data",
            )
        except RuntimeError:
            pass
    finally:
        _db.session.commit = orig_commit
    _assert_no_uploads(app)

    # Valid PNG and JPEG succeed
    for idx, (fname, payload) in enumerate([("id.png", PNG_BYTES), ("scan.jpeg", JPG_BYTES)]):
        _submit_full_application(
            app,
            slug=f"good-up-{idx}",
            email=f"good{idx}@up.test",
            doc_name=fname,
            doc_bytes=payload,
        )


def test_logo_cover_uploads_per_route_10mb_limits_and_cleanup(client, seed, app):
    reg_client = app.test_client()
    assert reg_client.post("/register", data=_initial_reg_payload(slug="img-co", email="img@up.test")).status_code == 200
    login_staff(reg_client, "img-co", "img@up.test")

    # Ordinary non-upload routes retain the 2 MB request limit
    oversize_other = reg_client.post(
        "/platform/login",
        data={"email": "pm@hostly.test", "password": "x" * (2 * 1024 * 1024 + 64)},
    )
    assert oversize_other.status_code == 413

    # Invalid logo / cover signatures, SVG, PDF-as-image, spoofed WebP RIFF-WAVE, and >2MB image clean up ALL files (incl. valid doc)
    bad_images = [
        {"logo": ("vector.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")},
        {"logo": ("doc.pdf", PDF_BYTES)},
        {"logo": ("fake.webp", b"RIFF\x18\x00\x00\x00WAVEfmt ")},
        {"cover": ("spoof.png", JPG_BYTES)},
        {"logo": ("big-logo.png", PNG_BYTES + b"x" * (2 * 1024 * 1024))},
        {"cover": ("big-cover.webp", WEBP_BYTES + b"x" * (2 * 1024 * 1024))},
    ]
    for extra in bad_images:
        res = reg_client.post(
            "/c/img-co/onboarding/complete",
            data=_complete_reg_payload(**extra),
            content_type="multipart/form-data",
        )
        assert res.status_code == 422, extra
        _assert_no_uploads(app)

    # Registration accepts 9.5 MB PDF + 1.8 MB WebP logo + 1.8 MB PNG cover together (~13.1 MB within 15 MB route envelope)
    big_pdf = PDF_BYTES + b"x" * (9 * 1024 * 1024 + 500 * 1024)
    big_logo = WEBP_BYTES + b"y" * (1800 * 1024)
    big_cover = PNG_BYTES + b"z" * (1800 * 1024)
    res_ok = reg_client.post(
        "/c/img-co/onboarding/complete",
        data=_complete_reg_payload(
            doc_name="licence.pdf",
            doc_bytes=big_pdf,
            logo=("brand.webp", big_logo),
            cover=("hero.png", big_cover),
        ),
        content_type="multipart/form-data",
    )
    assert res_ok.status_code == 302
    uploads = list(Path(app.config["UPLOAD_FOLDER"]).iterdir())
    assert len(uploads) == 3 and all(p.suffix in {".pdf", ".webp", ".png"} for p in uploads)

    # Info-response route supports 10 MB attachment (3 MB succeeds; >10 MB rejected with 413/422)
    seed.manager()
    login_platform(client)
    app_id, ref = seed.read(lambda: db.session.execute(select(CompanyApplication.id, CompanyApplication.reference)).one())
    req_resp = client.post(f"/platform/applications/{app_id}/request-info", data={"message": "Need 3 MB scan."})
    resp_token = _extract_token(req_resp.get_data(as_text=True), r"/register/respond/([A-Za-z0-9_-]+)")
    anon = app.test_client()
    too_big_resp = anon.post(
        f"/register/respond/{resp_token}",
        data={
            "reference": ref,
            "rep_email": "img@up.test",
            "message": "Oversize attachment",
            "document": (io.BytesIO(PDF_BYTES + b"x" * (10 * 1024 * 1024)), "huge.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert too_big_resp.status_code in (413, 422)
    ok_resp = anon.post(
        f"/register/respond/{resp_token}",
        data={
            "reference": ref,
            "rep_email": "img@up.test",
            "message": "3 MB PDF attached.",
            "document": (io.BytesIO(PDF_BYTES + b"x" * (3 * 1024 * 1024)), "extra.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert ok_resp.status_code == 200 and b"Response submitted" in ok_resp.data


def test_branding_transfer_on_approval_and_private_document_preview_audit(client, seed, app):
    seed.manager()
    admin_a = _submit_full_application(
        app,
        slug="brand-co",
        email="owner@brand.test",
        logo=("logo.webp", WEBP_BYTES),
        cover=("cover.jpg", JPG_BYTES),
    )
    plain_admin = _submit_full_application(app, slug="plain-co", email="owner@plain.test")
    _submit_full_application(
        app,
        slug="rej-brand",
        email="rej@brand.test",
        logo=("logo.png", PNG_BYTES),
    )

    def _ids():
        rows = db.session.execute(
            select(Company.slug, Company.id, CompanyApplication.id)
            .join(CompanyApplication, CompanyApplication.company_id == Company.id)
        ).all()
        return {slug: (cid, aid) for slug, cid, aid in rows}

    ids = seed.read(_ids)
    brand_cid, brand_app_id = ids["brand-co"]
    _plain_cid, plain_app_id = ids["plain-co"]
    rej_cid, rej_app_id = ids["rej-brand"]
    brand_doc_id = seed.read(
        lambda: db.session.scalars(
            select(ApplicationDocument.id).where(
                ApplicationDocument.application_id == brand_app_id,
                ApplicationDocument.doc_type == "registration_proof",
            )
        ).one()
    )

    # Pre-approval: Company record has NO transferred branding fields
    def _company_branding(cid):
        co = db.session.get(Company, cid)
        return (co.logo_stored_name, co.logo_content_type, co.cover_stored_name, co.cover_content_type)

    assert seed.read(lambda: _company_branding(brand_cid)) == (None, None, None, None)

    # Unauthenticated and Company Admin (cross-tenant or same-tenant) cannot access platform documents, previews, or branding assets
    anon = app.test_client()
    for url in (
        f"/platform/applications/{brand_app_id}/documents/{brand_doc_id}",
        f"/platform/applications/{brand_app_id}/documents/{brand_doc_id}/preview",
        f"/platform/applications/{brand_app_id}/branding/logo",
        f"/platform/applications/{brand_app_id}/branding/cover",
    ):
        assert anon.get(url).status_code == 302
        assert admin_a.get(url).status_code == 302
        assert plain_admin.get(url).status_code == 302

    login_platform(client)

    # Applications list renders uploaded logo asset for brand-co and initials fallback for plain-co
    apps_html = client.get("/platform/applications").get_data(as_text=True)
    assert f"/platform/applications/{brand_app_id}/branding/logo" in apps_html
    assert f"/platform/applications/{plain_app_id}/branding/logo" not in apps_html

    # Detail shows green Approve (.btn-ok), red Reject (.btn-no), logo/cover assets, and Preview + Download links
    detail_html = client.get(f"/platform/applications/{brand_app_id}").get_data(as_text=True)
    assert 'class="btn btn-ok"' in detail_html and 'class="btn btn-no"' in detail_html
    assert f"/platform/applications/{brand_app_id}/branding/cover" in detail_html
    assert f"/platform/applications/{brand_app_id}/documents/{brand_doc_id}/preview" in detail_html

    # Branding assets serve privately with no-store & restrictive headers
    logo_resp = client.get(f"/platform/applications/{brand_app_id}/branding/logo")
    assert logo_resp.status_code == 200 and logo_resp.data == WEBP_BYTES
    assert logo_resp.headers.get("Cache-Control") == "no-store"
    assert logo_resp.headers.get("X-Content-Type-Options") == "nosniff"

    # Preview returns inline PDF with strict CSP + no-store + nosniff + X-Frame-Options: DENY + audit row
    prev_resp = client.get(f"/platform/applications/{brand_app_id}/documents/{brand_doc_id}/preview")
    assert prev_resp.status_code == 200 and prev_resp.data == PDF_BYTES
    assert "inline" in prev_resp.headers.get("Content-Disposition", "")
    assert prev_resp.headers.get("Cache-Control") == "no-store"
    assert prev_resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert "default-src 'none'" in prev_resp.headers.get("Content-Security-Policy", "")
    assert prev_resp.headers.get("X-Frame-Options") == "DENY"

    # Download writes audit row too
    dl_resp = client.get(f"/platform/applications/{brand_app_id}/documents/{brand_doc_id}")
    assert dl_resp.status_code == 200 and dl_resp.data == PDF_BYTES

    def _doc_audit_actions():
        return db.session.scalars(
            select(AuditLog.action)
            .where(
                AuditLog.company_id == brand_cid,
                AuditLog.action.in_(("application.document_previewed", "application.document_downloaded")),
            )
            .order_by(AuditLog.created_at.asc())
        ).all()

    assert seed.read(_doc_audit_actions) == [
        "application.document_previewed",
        "application.document_downloaded",
    ]

    # Wrong document/application pairing -> 404
    assert client.get(f"/platform/applications/{plain_app_id}/documents/{brand_doc_id}/preview").status_code == 404

    # Path traversal / missing storage file handling -> 404, and audit log omits raw storage path
    def _audit_details():
        return db.session.scalars(
            select(AuditLog.detail).where(
                AuditLog.company_id == brand_cid,
                AuditLog.action.in_(("application.document_previewed", "application.document_downloaded")),
            )
        ).all()

    reg_stored_name = seed.read(lambda: db.session.get(ApplicationDocument, brand_doc_id).stored_name)
    for detail in seed.read(_audit_details):
        assert reg_stored_name not in str(detail) and "uploads" not in str(detail).lower()

    def _corrupt_stored_name():
        doc = db.session.get(ApplicationDocument, brand_doc_id)
        doc.stored_name = "../secret.pdf"
        db.session.commit()

    seed.read(_corrupt_stored_name)
    assert client.get(f"/platform/applications/{brand_app_id}/documents/{brand_doc_id}/preview").status_code == 404
    assert client.get(f"/platform/applications/{brand_app_id}/documents/{brand_doc_id}").status_code == 404

    def _restore_stored_name():
        doc = db.session.get(ApplicationDocument, brand_doc_id)
        doc.stored_name = reg_stored_name
        db.session.commit()

    seed.read(_restore_stored_name)

    # Rejection never transfers logo/cover onto Company
    assert client.post(f"/platform/applications/{rej_app_id}/reject", data={"reason": "Invalid document."}).status_code == 302
    assert seed.read(lambda: _company_branding(rej_cid)) == (None, None, None, None)

    # Approval transfers ONLY logo & cover metadata (never registration_proof) onto active Company
    assert client.post(f"/platform/applications/{brand_app_id}/approve").status_code == 302
    transferred = seed.read(lambda: _company_branding(brand_cid))
    assert transferred[1] == "image/webp" and transferred[3] == "image/jpeg"
    assert transferred[0].endswith(".webp") and transferred[2].endswith(".jpg")
    # Registration document stayed solely in ApplicationDocument (not transferred into Company branding)
    reg_stored = seed.read(lambda: db.session.get(ApplicationDocument, brand_doc_id).stored_name)
    assert reg_stored not in (transferred[0], transferred[2])


# ---------------------------------------------------------------- Platform review, response link & suspension

def test_platform_review_approval_retains_initial_admin_password_and_unlocks_workspace(client, seed, app):
    seed.manager()
    staff_client = _submit_full_application(app, slug="alpha-co", email="asha@acme-new.test")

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
    detail_html = client.get(f"/platform/applications/{app_id}").get_data(as_text=True)
    assert "alpha-co" in detail_html
    assert "asha@acme-new.test" in detail_html
    assert "Engineering, Human Resources" in detail_html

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

    # Approve -> activates company and retains initial Company Admin password (no duplicate invite/admin)
    approved = client.post(f"/platform/applications/{app_id}/approve", follow_redirects=False)
    assert approved.status_code == 302

    def check_db():
        assert db.session.scalars(select(StaffToken)).all() == []
        admins = db.session.scalars(select(StaffUser)).all()
        assert len(admins) == 1
        assert admins[0].status == "active" and admins[0].password_hash.startswith("scrypt:")

    seed.read(check_db)

    # Initial admin signs in via Company Admin tab with original registration password and sees workspace overview
    assert staff_client.get("/c/alpha-co/app/overview").status_code == 200
    fresh_admin = app.test_client()
    fresh_login = login_staff(
        fresh_admin, "alpha-co", "asha@acme-new.test", login_role="company_admin", company_code="alpha-co"
    )
    assert fresh_login.status_code == 302 and fresh_login.headers["Location"].endswith("/c/alpha-co/app/overview")
    overview_html = fresh_admin.get("/c/alpha-co/app/overview").get_data(as_text=True)
    assert "Acme New overview" in overview_html
    assert "Departments" in overview_html and "Receptionists" in overview_html
    assert "Hours &amp; holidays" in overview_html


def test_request_information_one_time_168h_link_and_verification(client, seed, app):
    seed.manager()
    _submit_full_application(app, slug="info-co", email="asha@acme-new.test")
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

    # Two-step rejection confirmation and onboarding dashboard reason display
    rej_staff = _submit_full_application(app, slug="rej-co", email="rej@acme-new.test")
    rej_id = seed.read(lambda: db.session.scalars(select(CompanyApplication.id)).one())
    confirm_page = client.get(f"/platform/applications/{rej_id}/reject")
    assert confirm_page.status_code == 200 and b"Confirm Rejection" in confirm_page.data
    blank_rej = client.post(f"/platform/applications/{rej_id}/reject", data={"reason": " "})
    assert blank_rej.status_code == 422 and b"Confirm Rejection" in blank_rej.data
    assert client.post(f"/platform/applications/{rej_id}/reject", data={"reason": "Document unreadable."}).status_code == 302

    login_page = client.get("/c/rej-co/login")
    login_html = login_page.get_data(as_text=True)
    assert login_page.status_code == 200 and "Document unreadable." in login_html
    assert "You cannot sign in" not in login_html
    assert "Operational workspace access is blocked" in login_html
    assert client.get("/companies?q=Acme").get_data(as_text=True).find("rej-co") == -1

    # Rejected company sees prominent rejection notification + reason + date, no resubmit form, operational routes blocked
    rej_dash = rej_staff.get("/c/rej-co/onboarding")
    rej_html = rej_dash.get_data(as_text=True)
    assert rej_dash.status_code == 200
    assert "Company Registration Rejected" in rej_html
    assert "Document unreadable." in rej_html
    assert "IST" in rej_html
    assert "Complete Registration" not in rej_html
    assert rej_staff.get("/c/rej-co/onboarding/complete").status_code == 302
    assert rej_staff.get("/c/rej-co/app/overview").status_code == 403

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
    _submit_full_application(app, slug="can-co", email="can@acme-new.test")
    can_id = seed.read(
        lambda: db.session.scalars(
            select(CompanyApplication.id).join(Company).where(Company.slug == "can-co")
        ).one()
    )
    assert client.post(f"/platform/applications/{can_id}/cancel").status_code == 302
    assert "cancelled" in client.get("/c/can-co/login").get_data(as_text=True).lower()
    assert login_staff(app.test_client(), "can-co", "can@acme-new.test").status_code == 403


# ---------------------------------------------------------------- Receptionists, D3 rules, resets, password change

def test_receptionist_direct_creation_first_login_reset_disable_enable(client, seed, app):
    a = seed.company("acme")
    b = seed.company("beta")
    seed.staff(a, "admin@acme.test", "company_admin")
    b_rec = seed.staff(b, None, "receptionist", login_id="desk-beta")
    login_staff(client, "acme", "admin@acme.test")

    # Old receptionist invite-link endpoint is removed
    assert client.post("/c/acme/app/receptionists/invite", data={}).status_code == 404

    # Create receptionist directly with Login ID + Password + Confirm Password (normalized lowercase)
    bad = client.post(
        "/c/acme/app/receptionists/create",
        data={
            "full_name": "Rita Desk",
            "login_id": "x",
            "password": "short",
            "confirm_password": "different",
        },
    )
    assert bad.status_code == 422

    created = client.post(
        "/c/acme/app/receptionists/create",
        data={
            "full_name": "Rita Desk",
            "login_id": "Rita.Desk_1",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )
    assert created.status_code == 200
    assert created.headers.get("Cache-Control") == "no-store"
    created_html = created.get_data(as_text=True)
    assert "acme" in created_html
    assert "rita.desk_1" in created_html
    assert PASSWORD in created_html

    # Password is displayed ONCE at creation and never shown on subsequent reloads
    reloaded = client.get("/c/acme/app/receptionists")
    assert reloaded.status_code == 200 and reloaded.headers.get("Cache-Control") == "no-store"
    assert PASSWORD not in reloaded.get_data(as_text=True)

    # Duplicate login ID (ignoring case) rejected
    dup = client.post(
        "/c/acme/app/receptionists/create",
        data={
            "full_name": "Rita Clone",
            "login_id": "rita.desk_1",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )
    assert dup.status_code == 422 and "already exists" in dup.get_data(as_text=True)

    # Stored without email, active, must_change_password=False, zero invite tokens, no plaintext password in DB/logs
    def check_rec():
        u = db.session.scalars(
            select(StaffUser).where(StaffUser.company_id == a, StaffUser.login_id == "rita.desk_1")
        ).one()
        assert u.email is None and u.status == "active" and u.must_change_password is False
        assert PASSWORD not in u.password_hash and u.password_hash.startswith("scrypt:")
        assert db.session.scalars(select(StaffToken).where(StaffToken.staff_user_id == u.id)).all() == []
        audits = " ".join(str(row.detail) for row in db.session.scalars(select(AuditLog)))
        assert PASSWORD not in audits
        return u.id

    rita_id = seed.read(check_rec, company_id=a)

    # Receptionist logs directly into /app/today and CANNOT change the admin-created password
    rec_client = app.test_client()
    first_login = login_staff(
        rec_client, "acme", login_id="rita.desk_1", password=PASSWORD, login_role="receptionist", company_code="acme"
    )
    assert first_login.status_code == 302 and first_login.headers["Location"].endswith("/c/acme/app/today")
    today_res = rec_client.get("/c/acme/app/today")
    assert today_res.status_code == 200
    assert "/app/account/password" not in today_res.get_data(as_text=True)
    assert rec_client.get("/c/acme/app/account/password").status_code == 403
    assert rec_client.post(
        "/c/acme/app/account/password",
        data={"current_password": PASSWORD, "new_password": "new passphrase 12", "confirm_password": "new passphrase 12"},
    ).status_code == 403
    assert rec_client.get("/c/acme/app/receptionists").status_code == 403
    assert rec_client.get("/c/acme/app/staffing").status_code == 403

    # Cross-company protection: admin A cannot manage beta's receptionist
    assert client.post(f"/c/acme/app/receptionists/{b_rec}/disable").status_code == 404
    assert client.post(f"/c/acme/app/receptionists/{b_rec}/enable").status_code == 404
    assert client.post(f"/c/beta/app/receptionists/{b_rec}/disable").status_code == 403

    # Admin password reset sets new temporary password, displays it ONCE, invalidates old password, and revokes sessions
    temp_pw = "admin reset secret phrase 88"
    assert client.get(f"/c/acme/app/receptionists/{rita_id}/reset").status_code == 200
    rst = client.post(
        f"/c/acme/app/receptionists/{rita_id}/reset",
        data={"password": temp_pw, "confirm_password": temp_pw},
    )
    assert rst.status_code == 200 and rst.headers.get("Cache-Control") == "no-store"
    rst_html = rst.get_data(as_text=True)
    assert temp_pw in rst_html and "rita.desk_1" in rst_html
    assert temp_pw not in client.get("/c/acme/app/receptionists").get_data(as_text=True)

    # Old receptionist session was revoked and old password no longer works
    assert rec_client.get("/c/acme/app/today").status_code == 302
    assert login_staff(app.test_client(), "acme", login_id="rita.desk_1", password=PASSWORD, login_role="receptionist").status_code == 401

    # Logging in with new temporary password goes straight to /app/today
    rec2 = app.test_client()
    rlogin = login_staff(rec2, "acme", login_id="rita.desk_1", password=temp_pw, login_role="receptionist")
    assert rlogin.status_code == 302 and rlogin.headers["Location"].endswith("/c/acme/app/today")
    assert rec2.get("/c/acme/app/today").status_code == 200

    # Disable revokes sessions immediately and blocks sign-in; enable restores sign-in
    assert client.post(f"/c/acme/app/receptionists/{rita_id}/disable").status_code == 302
    assert rec2.get("/c/acme/app/today").status_code == 302
    assert login_staff(app.test_client(), "acme", login_id="rita.desk_1", password=temp_pw, login_role="receptionist").status_code == 401
    assert client.post(f"/c/acme/app/receptionists/{rita_id}/enable").status_code == 302
    assert login_staff(app.test_client(), "acme", login_id="rita.desk_1", password=temp_pw, login_role="receptionist").status_code == 302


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


def test_dynamic_department_staffing_onboarding_and_workspace(client, seed, app):
    # Register initial company and sign into onboarding
    assert client.post("/register", data=_initial_reg_payload(slug="staff-co")).status_code == 200
    admin_client = app.test_client()
    login_staff(admin_client, "staff-co", "asha@acme-new.test", login_role="company_admin", company_code="staff-co")

    # Stage 2 registration collects planned departments WITHOUT asking for employees needed
    reg_html = admin_client.get("/c/staff-co/onboarding/complete").get_data(as_text=True)
    assert 'name="staff_dept"' in reg_html
    assert 'name="staff_needed"' not in reg_html
    assert "Employees needed" not in reg_html
    assert "staffing-row-depts-only" in reg_html

    # Non-JS Add/Remove row submission works for planned departments without counts
    added = admin_client.post(
        "/c/staff-co/onboarding/complete",
        data={"staff_dept": ["Engineering"], "staff_action": "add"},
    )
    assert added.status_code == 200
    added_html = added.get_data(as_text=True)
    assert added_html.count('name="staff_dept"') == 2
    assert 'name="staff_needed"' not in added_html

    # Duplicate department rejected on server
    dup_payload = _complete_reg_payload()
    dup_payload.pop("departments")
    dup_payload["staff_dept"] = ["Engineering", "Engineering"]
    dup = admin_client.post("/c/staff-co/onboarding/complete", data=dup_payload)
    assert dup.status_code == 422 and "only once" in dup.get_data(as_text=True)

    # Submitting planned departments without any staff_needed succeeds cleanly
    good_payload = _complete_reg_payload()
    good_payload.pop("departments")
    good_payload.pop("staffing_needs", None)
    good_payload["staff_dept"] = ["Engineering", "Sales"]
    ok = admin_client.post("/c/staff-co/onboarding/complete", data=good_payload)
    assert ok.status_code == 302

    # Approve via Platform Manager; department_staffing JSON stays unused (None)
    seed.manager()
    pm = app.test_client()
    login_platform(pm)
    app_id = seed.read(
        lambda: db.session.scalars(
            select(CompanyApplication.id).where(CompanyApplication.proposed_departments == "Engineering, Sales")
        ).one()
    )
    assert seed.read(lambda: db.session.get(CompanyApplication, app_id).department_staffing) is None
    assert pm.post(f"/platform/applications/{app_id}/approve").status_code == 302

    # Overview seeds departments cleanly and lists planned departments without fake (0) counts
    overview_html = admin_client.get("/c/staff-co/app/overview").get_data(as_text=True)
    assert "Engineering, Sales" in overview_html
    staff_html = admin_client.get("/c/staff-co/app/staffing").get_data(as_text=True)
    assert "Engineering" in staff_html and "Sales" in staff_html and 'name="staff_needed"' in staff_html

    # Admin can still manage department staffing later in workspace
    saved = admin_client.post(
        "/c/staff-co/app/staffing",
        data={"staff_dept": ["Engineering", "Finance"], "staff_needed": ["12", "2"]},
    )
    assert saved.status_code == 302
    ov_after_save = admin_client.get("/c/staff-co/app/overview").get_data(as_text=True)
    assert "Engineering · 12 needed" in ov_after_save and "Finance · 2 needed" in ov_after_save
    reloaded = admin_client.get("/c/staff-co/app/staffing").get_data(as_text=True)
    assert 'value="12"' in reloaded and 'value="2"' in reloaded

    # Receptionist cannot open /app/staffing
    admin_client.post(
        "/c/staff-co/app/receptionists/create",
        data={"full_name": "Rec User", "login_id": "recuser", "password": PASSWORD, "confirm_password": PASSWORD},
    )
    rec = app.test_client()
    login_staff(rec, "staff-co", login_id="recuser", password=PASSWORD, login_role="receptionist")
    assert rec.get("/c/staff-co/app/staffing").status_code == 403


def test_company_branding_header_and_asset_protection(client, seed, app):
    co_a = seed.company("brand-a", status="active", name="Brand Alpha")
    co_b = seed.company("brand-b", status="active", name="Brand Beta")
    seed.staff(co_a, "admin@a.test", "company_admin")
    seed.staff(co_b, "admin@b.test", "company_admin")

    # Without branding uploads, fallback spot-building + monogram render cleanly
    a_client = app.test_client()
    login_staff(a_client, "brand-a", "admin@a.test")
    fallback_html = a_client.get("/c/brand-a/app/overview").get_data(as_text=True)
    assert "spot-building.svg" in fallback_html
    assert "company-monogram" in fallback_html
    assert a_client.get("/c/brand-a/app/branding/logo").status_code == 404

    # Store private branding files and attach to Brand Alpha
    from io import BytesIO

    from werkzeug.datastructures import FileStorage

    from app.services.onboarding import validate_and_store_upload

    with app.app_context():
        logo_meta, _ = validate_and_store_upload(
            FileStorage(BytesIO(PNG_BYTES), filename="logo.png", content_type="image/png"),
            kind="image",
            required=True,
        )
        cover_meta, _ = validate_and_store_upload(
            FileStorage(BytesIO(PNG_BYTES), filename="cover.png", content_type="image/png"),
            kind="image",
            required=True,
        )

    def attach():
        c = db.session.get(Company, co_a)
        c.logo_stored_name = logo_meta["stored_name"]
        c.logo_content_type = logo_meta["content_type"]
        c.cover_stored_name = cover_meta["stored_name"]
        c.cover_content_type = cover_meta["content_type"]
        db.session.commit()

    seed.read(attach)

    home_html = a_client.get("/c/brand-a/app/overview").get_data(as_text=True)
    assert "/c/brand-a/app/branding/logo" in home_html
    assert "/c/brand-a/app/branding/cover" in home_html

    logo_res = a_client.get("/c/brand-a/app/branding/logo")
    assert logo_res.status_code == 200
    assert logo_res.headers["X-Content-Type-Options"] == "nosniff"
    assert "private" in logo_res.headers.get("Cache-Control", "")

    # Unauthenticated and cross-tenant users are blocked
    assert client.get("/c/brand-a/app/branding/logo").status_code == 302
    b_client = app.test_client()
    login_staff(b_client, "brand-b", "admin@b.test")
    assert b_client.get("/c/brand-a/app/branding/logo").status_code == 403


def test_platform_overview_links_and_disable_reason_and_password_toggles(client, seed, app):
    co = seed.company("ops-co", status="active", name="Ops Corp")
    app_id = seed.application(co, "pending", reference="HST-OPS01")
    seed.staff(co, "admin@ops.test", "company_admin")
    seed.manager()

    # Every password screen renders consistent inside-input toggle markup
    for path in ("/platform/login", "/access", "/c/ops-co/login", "/register"):
        html = client.get(path).get_data(as_text=True)
        assert "password-wrap" in html and "data-password-toggle" in html

    login_platform(client)
    ov_html = client.get("/platform/").get_data(as_text=True)
    assert f'/platform/companies/{co}' in ov_html
    assert f'/platform/applications/{app_id}' in ov_html
    assert '/platform/audit' in ov_html
    assert "password-wrap" in client.get("/platform/account/password").get_data(as_text=True)

    # Platform disables active company with optional reason stored in audit log
    detail_html = client.get(f"/platform/companies/{co}").get_data(as_text=True)
    assert 'class="btn btn-no"' in detail_html and "Disable" in detail_html
    client.post(f"/platform/companies/{co}/suspend", data={"reason": "Verification hold"})
    assert client.get(f"/platform/companies/{co}").get_data(as_text=True).count("btn-ok") == 1
    audit_details = seed.read(
        lambda: db.session.scalars(
            select(AuditLog.detail).where(AuditLog.company_id == co, AuditLog.action == "company.suspended")
        ).all()
    )
    assert audit_details and audit_details[0].get("reason") == "Verification hold"
    # Re-enable returns company to active
    client.post(f"/platform/companies/{co}/reactivate")
    assert seed.read(lambda: db.session.get(Company, co).status) == "active"

    # Cancelled company cannot be disabled or re-enabled
    c_co = seed.company("dead-co", status="cancelled")
    assert client.post(f"/platform/companies/{c_co}/reactivate").status_code == 302
    assert seed.read(lambda: db.session.get(Company, c_co).status) == "cancelled"

    # Staff change password page also uses toggle
    staff = app.test_client()
    login_staff(staff, "ops-co", "admin@ops.test")
    assert "password-wrap" in staff.get("/c/ops-co/app/account/password").get_data(as_text=True)


def test_stage2_simplified_form_cascading_locations_and_ist_timezone(client, seed, app):
    from app.services import scheduling

    assert client.post("/register", data=_initial_reg_payload(slug="loc-co", email="lead@loc.test")).status_code == 200
    admin_c = app.test_client()
    login_staff(admin_c, "loc-co", "lead@loc.test")

    page = admin_c.get("/c/loc-co/onboarding/complete")
    assert page.status_code == 200
    html = page.get_data(as_text=True)

    # First-stage email is shown read-only; duplicate/removed representative inputs are absent
    assert "lead@loc.test" in html
    assert "readonly" in html
    for removed in (
        'name="business_email"',
        'name="rep_name"',
        'name="rep_designation"',
        'name="rep_email"',
        'name="rep_phone"',
    ):
        assert removed not in html

    # Selectable Country -> State -> City dropdowns and progressive /locations/options API
    assert '<select class="input" id="country" name="country"' in html
    assert '<select class="input" id="state_region" name="state_region"' in html
    assert '<select class="input" id="city" name="city"' in html

    loc_india = client.get("/locations/options?country=India")
    assert loc_india.status_code == 200
    assert "Kerala" in loc_india.get_json()["states"]
    assert "California" not in loc_india.get_json()["states"]

    loc_kerala = client.get("/locations/options?country=India&state=Kerala")
    assert loc_kerala.status_code == 200
    assert "Kochi" in loc_kerala.get_json()["cities"]
    assert "Seattle" not in loc_kerala.get_json()["cities"]

    bad_loc = client.get("/locations/options?country=India&state=California")
    assert bad_loc.status_code == 400 and "error" in bad_loc.get_json()

    # Mismatched country/state/city rejected cleanly
    bad_post = admin_c.post(
        "/c/loc-co/onboarding/complete",
        data=_complete_reg_payload(country="India", state_region="California", city="Kochi"),
        content_type="multipart/form-data",
    )
    assert bad_post.status_code == 422

    # Valid submission preserves address validation & copies stage-1 admin email to application records
    ok_post = admin_c.post(
        "/c/loc-co/onboarding/complete",
        data=_complete_reg_payload(country="India", state_region="Kerala", city="Kochi"),
        content_type="multipart/form-data",
    )
    assert ok_post.status_code == 302

    def _check_app():
        co_row = db.session.scalars(select(Company).where(Company.slug == "loc-co")).one()
        with tenant_context(co_row.id):
            app_row = db.session.scalars(select(CompanyApplication)).one()
            assert app_row.country == "India"
            assert app_row.state_region == "Kerala"
            assert app_row.city == "Kochi"
            assert app_row.address == "101 Marine Drive"
            assert app_row.rep_email == "lead@loc.test"
            assert app_row.business_email == "lead@loc.test"

    seed.read(_check_app)

    # IST timezone defaults cleanly on Indian registration and shows friendly label
    opts = dict(scheduling.timezone_options())
    assert "Asia/Kolkata" in opts
    assert opts["Asia/Kolkata"] == "India Standard Time (IST, UTC+05:30) — Asia/Kolkata"
    assert seed.read(lambda: db.session.scalars(select(Company).where(Company.slug == "loc-co")).one().timezone) == "Asia/Kolkata"

    # Active company can save Asia/Kolkata in /app/hours without changing other companies' timezones
    co_ist = seed.company("ist-co", status="active", name="IST Co")
    co_utc = seed.company("utc-co", status="active", name="UTC Co")
    seed.staff(co_ist, "adm@ist.test", "company_admin")
    ist_c = app.test_client()
    login_staff(ist_c, "ist-co", "adm@ist.test")
    hours_html = ist_c.get("/c/ist-co/app/hours").get_data(as_text=True)
    assert "India Standard Time (IST, UTC+05:30) — Asia/Kolkata" in hours_html
    saved = ist_c.post(
        "/c/ist-co/app/hours",
        data={
            "timezone": "Asia/Kolkata",
            "slot_duration_minutes": "30",
            "pending_expiry_hours": "48",
            "day_0_open": "on",
            "day_0_start": "09:00",
            "day_0_end": "17:00",
        },
    )
    assert saved.status_code == 302
    assert seed.read(lambda: db.session.get(Company, co_ist).timezone) == "Asia/Kolkata"
    assert seed.read(lambda: db.session.get(Company, co_utc).timezone) == "UTC"


def test_visitor_portal_lighter_accent_and_button_layout_and_recruitment_perm(client, seed, app):
    tokens_css = Path("app/static/css/tokens.css").read_text(encoding="utf-8")
    layouts_css = Path("app/static/css/layouts.css").read_text(encoding="utf-8")
    components_css = Path("app/static/css/components.css").read_text(encoding="utf-8")

    # Visitor accent uses the selected Access Portal light teal (#16756e) with high-contrast ink
    assert "#c96f52" not in tokens_css.lower()
    assert "--role-visitor: #16756e" in tokens_css
    assert "--role-visitor-on:" in tokens_css
    assert ".btn-visitor" in components_css
    assert ".portal-form-actions" in layouts_css
    assert ".portal-subactions" in layouts_css
    assert "@media (max-width: 640px)" in layouts_css

    for auth_path in ("/access?tab=visitor", "/visitor/login", "/visitor/register"):
        res = client.get(auth_path)
        assert res.status_code == 200
        body = res.get_data(as_text=True)
        assert "visitor-auth" in body
        assert "btn-visitor" in body
    login_html = client.get("/visitor/login").get_data(as_text=True)
    assert "portal-form-actions" in login_html
    assert "portal-tl" in login_html
    assert "Create a visitor account" in login_html or "Create visitor account" in login_html
    assert "Find a company" in login_html

    # Receptionist recruitment permission still toggles without enabling password self-change
    co = seed.company("perm-co", status="active")
    seed.staff(co, "admin@perm.test", "company_admin")
    admin_c = app.test_client()
    login_staff(admin_c, "perm-co", "admin@perm.test")
    create_res = admin_c.post(
        "/c/perm-co/app/receptionists/create",
        data={
            "full_name": "Rec Perm",
            "login_id": "recperm",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
            "can_manage_recruitment": "on",
        },
    )
    assert create_res.status_code == 200
    assert "Receptionists only gain recruitment access when explicitly granted here." in create_res.get_data(as_text=True)
    rec_c = app.test_client()
    assert login_staff(rec_c, "perm-co", login_id="recperm", password=PASSWORD, login_role="receptionist").status_code == 302
    assert rec_c.get("/c/perm-co/app/recruitment").status_code == 200
    assert rec_c.get("/c/perm-co/app/account/password").status_code == 403


def test_custom_departments_onboarding_and_platform_audit_filters(client, seed, app):
    # 1. Initial company registration & onboarding form exposes custom department entry
    assert client.post("/register", data=_initial_reg_payload(slug="cust-co")).status_code == 200
    admin_c = app.test_client()
    login_staff(admin_c, "cust-co", "asha@acme-new.test", login_role="company_admin", company_code="cust-co")

    form_html = admin_c.get("/c/cust-co/onboarding/complete").get_data(as_text=True)
    assert 'name="custom_dept_input"' in form_html
    assert 'value="add_custom"' in form_html
    assert "Add custom department" in form_html

    # 2. Non-JS add_custom trims whitespace and preserves added custom chips
    step1 = admin_c.post(
        "/c/cust-co/onboarding/complete",
        data={
            "staff_dept": ["Engineering"],
            "custom_dept_input": "  Research   & Development  ",
            "staff_action": "add_custom",
        },
    )
    assert step1.status_code == 200
    step1_html = step1.get_data(as_text=True)
    assert 'value="Research &amp; Development"' in step1_html or 'value="Research & Development"' in step1_html

    # 3. Case-insensitive duplicates rejected against both predefined and custom lists
    dup_predefined = admin_c.post(
        "/c/cust-co/onboarding/complete",
        data={
            "staff_dept": ["Engineering"],
            "custom_departments": ["Research & Development"],
            "custom_dept_input": "engineering",
            "staff_action": "add_custom",
        },
    )
    assert "already been added" in dup_predefined.get_data(as_text=True)

    dup_custom = admin_c.post(
        "/c/cust-co/onboarding/complete",
        data={
            "staff_dept": ["Engineering"],
            "custom_departments": ["Research & Development"],
            "custom_dept_input": "research & development",
            "staff_action": "add_custom",
        },
    )
    assert "already been added" in dup_custom.get_data(as_text=True)

    # 4. Removing custom department works without JS
    removed = admin_c.post(
        "/c/cust-co/onboarding/complete",
        data={
            "staff_dept": ["Engineering"],
            "custom_departments": ["Research & Development", "Sustainability"],
            "staff_action": "remove_custom:0",
        },
    )
    assert removed.status_code == 200
    rem_html = removed.get_data(as_text=True)
    assert "Sustainability" in rem_html
    assert 'value="Research &amp; Development"' not in rem_html
    assert 'value="Research & Development"' not in rem_html

    # 5. Submitting invalid/comma/oversized custom department is rejected with 422
    bad_custom = _complete_reg_payload()
    bad_custom.pop("departments")
    bad_custom["staff_dept"] = [""]
    bad_custom["custom_departments"] = ["A, B"]
    assert admin_c.post("/c/cust-co/onboarding/complete", data=bad_custom).status_code == 422

    # 6. Submitting multiple custom departments + predefined (including custom-only readiness) saves to DB
    good_custom = _complete_reg_payload()
    good_custom.pop("departments")
    good_custom["staff_dept"] = ["Engineering"]
    good_custom["custom_departments"] = ["Research & Development", "Sustainability"]
    ok = admin_c.post("/c/cust-co/onboarding/complete", data=good_custom)
    assert ok.status_code == 302

    # Custom-only submission without predefined selection works too
    assert client.post("/register", data=_initial_reg_payload(slug="onlycust", email="only@cust.test")).status_code == 200
    only_c = app.test_client()
    login_staff(only_c, "onlycust", "only@cust.test", login_role="company_admin", company_code="onlycust")
    only_payload = _complete_reg_payload()
    only_payload.pop("departments")
    only_payload["staff_dept"] = [""]
    only_payload["custom_departments"] = ["Robotics Lab", "Field Services"]
    assert only_c.post("/c/onlycust/onboarding/complete", data=only_payload).status_code == 302

    # 7. Approval seeds both predefined and custom departments without schema changes
    seed.manager()
    pm_c = app.test_client()
    login_platform(pm_c)
    cust_co_id = seed.read(lambda: db.session.scalars(select(Company.id).where(Company.slug == "cust-co")).one())
    cust_app_id = seed.read(
        lambda: db.session.scalars(
            select(CompanyApplication.id).where(CompanyApplication.company_id == cust_co_id)
        ).one()
    )
    assert pm_c.post(f"/platform/applications/{cust_app_id}/approve").status_code == 302
    assert "Research &amp; Development" in admin_c.get("/c/cust-co/app/overview").get_data(as_text=True)
    with app.app_context(), tenant_context(cust_co_id):
        dept_names = set(db.session.scalars(select(Department.name)).all())
        assert {"Engineering", "Research & Development", "Sustainability"}.issubset(dept_names)

    # 8. Platform audit filters work cleanly (plain humanized actions, no raw codes or Metadata)
    audit_all = pm_c.get("/platform/audit")
    assert audit_all.status_code == 200
    audit_body = audit_all.get_data(as_text=True)
    assert "Platform Governance" in audit_body
    assert "Company application approved" in audit_body
    assert "Metadata" not in audit_body
    assert "Time (UTC)" not in audit_body

    filtered_cat = pm_c.get("/platform/audit?category=application&company_id=" + str(cust_co_id)).get_data(as_text=True)
    cat_tbody = filtered_cat.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert "Company application approved" in cat_tbody
    assert "Platform admin signed in" not in cat_tbody

    filtered_q = pm_c.get("/platform/audit?q=platform.login_succeeded&audience=platform").get_data(as_text=True)
    q_tbody = filtered_q.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert "Platform admin signed in" in q_tbody
    assert "Company application approved" not in q_tbody

    bad_filters = pm_c.get("/platform/audit?date_from=not-a-date&company_id=bad-uuid")
    assert bad_filters.status_code == 200
    assert "Start date must use YYYY-MM-DD format." in bad_filters.get_data(as_text=True)
    assert "Invalid company filter ignored." in bad_filters.get_data(as_text=True)


def test_vercel_readonly_filesystem_and_missing_logo_fail_gracefully(
    app, client, seed, monkeypatch, tmp_path
):
    """Reading missing/inaccessible uploads must never create dirs or crash public/company routes."""
    import errno

    from werkzeug.datastructures import FileStorage

    from app.services import onboarding, recruitment

    co_id = seed.company("vercelco", status="active", name="Vercel Safe Co")
    seed.application(co_id, status="approved")
    with app.app_context():
        co = db.session.get(Company, co_id)
        co.logo_stored_name = "missing-logo-token.png"
        co.logo_content_type = "image/png"
        db.session.commit()

    # 1. Missing directory on read must not call mkdir or create folders
    missing_dir = tmp_path / "never_created_uploads"
    orig_upload_folder = app.config.get("UPLOAD_FOLDER")
    orig_instance_path = app.instance_path
    try:
        app.config["UPLOAD_FOLDER"] = str(missing_dir)
        with app.app_context():
            assert onboarding.resolve_stored_file("missing-logo-token.png") is None
            assert not missing_dir.exists()
            assert recruitment.cv_upload_root(create=False) == (missing_dir / "cvs").resolve()
            assert not (missing_dir / "cvs").exists()

        # 2. Simulated Vercel read-only deployment bundle (/var/task/instance, VERCEL=1, no UPLOAD_FOLDER)
        app.config["UPLOAD_FOLDER"] = None
        app.instance_path = "/var/task/instance"
        mkdir_calls = []

        def _fail_mkdir(self, *args, **kwargs):
            mkdir_calls.append(str(self))
            raise OSError(errno.EROFS, "Read-only file system", str(self))

        with monkeypatch.context() as mp:
            mp.setenv("VERCEL", "1")
            mp.setattr(Path, "mkdir", _fail_mkdir)

            home_res = client.get("/")
            assert home_res.status_code == 200
            assert "Vercel Safe Co" in home_res.get_data(as_text=True)
            assert "/c/vercelco/branding/logo" not in home_res.get_data(as_text=True)

            companies_res = client.get("/companies")
            assert companies_res.status_code == 200
            assert "Vercel Safe Co" in companies_res.get_data(as_text=True)

            co_res = client.get("/c/vercelco")
            assert co_res.status_code == 200
            assert "/c/vercelco/branding/logo" not in co_res.get_data(as_text=True)

            assert client.get("/c/vercelco/branding/logo").status_code == 404
            assert mkdir_calls == []

            # Write helpers must fail gracefully (never write to /tmp or call mkdir inside /var/task)
            with app.app_context():
                fake_pdf = FileStorage(stream=io.BytesIO(PDF_BYTES), filename="doc.pdf", content_type="application/pdf")
                meta, err = onboarding.validate_and_store_upload(fake_pdf)
                assert meta is None and err is not None and "read-only" in err.lower()
                fake_cv = FileStorage(stream=io.BytesIO(PDF_BYTES), filename="cv.pdf", content_type="application/pdf")
                cv_meta, cv_err = recruitment.validate_and_store_cv(fake_cv)
                assert cv_meta is None and cv_err is not None and "read-only" in cv_err.lower()
                assert mkdir_calls == []
    finally:
        app.config["UPLOAD_FOLDER"] = orig_upload_folder
        app.instance_path = orig_instance_path

    # 3. Local writable development behavior remains preserved
    local_dir = tmp_path / "local_uploads"
    try:
        app.config["UPLOAD_FOLDER"] = str(local_dir)
        with app.app_context():
            fake_png = FileStorage(stream=io.BytesIO(PNG_BYTES), filename="logo.png", content_type="image/png")
            stored_meta, stored_err = onboarding.validate_and_store_upload(fake_png, kind="image")
            assert stored_err is None and stored_meta is not None
            resolved = onboarding.resolve_stored_file(stored_meta["stored_name"])
            assert resolved is not None and resolved.is_file()
            onboarding.remove_upload_file(stored_meta["stored_name"])
            assert onboarding.resolve_stored_file(stored_meta["stored_name"]) is None
    finally:
        app.config["UPLOAD_FOLDER"] = orig_upload_folder

