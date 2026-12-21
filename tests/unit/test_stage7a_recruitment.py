import io
import zipfile
from datetime import timedelta
from pathlib import Path

from click.testing import CliRunner
from sqlalchemy import select
from werkzeug.datastructures import FileStorage

from app.extensions import db
from app.models import (
    AuditLog,
    Department,
    JobApplication,
    JobApplicationFile,
    JobVacancy,
    StaffUser,
    Visitor,
    VisitorNotification,
)
from app.models.base import utcnow
from app.security.tenancy import tenant_context
from app.services import recruitment
from tests.conftest import PASSWORD, login_staff

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _make_docx_bytes(body: str = "Curriculum Vitae") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/></Types>',
        )
        zf.writestr("word/document.xml", f"<w:document><w:body><w:p><w:r><w:t>{body}</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


DOCX_BYTES = _make_docx_bytes()


def _create_visitor(client, email="candidate@example.test", name="Candidate One", phone="+919876543210"):
    return client.post(
        "/visitor/register",
        data={
            "full_name": name,
            "email": email,
            "phone": phone,
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )


def _login_visitor(client, email="candidate@example.test"):
    return client.post(
        "/visitor/login",
        data={"email": email, "password": PASSWORD},
    )


def _create_vacancy(app, seed, company_id, staff_id, *, title="Operations Coordinator", status="published"):
    with app.app_context(), tenant_context(company_id):
        dept = db.session.scalar(
            select(Department).where(
                Department.company_id == company_id,
                Department.name == "Operations",
            )
        )
        dept_id = dept.id if dept is not None else seed.department(company_id, "Operations")
    with app.app_context(), tenant_context(company_id):
        v = JobVacancy(
            company_id=company_id,
            department_id=dept_id,
            title=title,
            location="Kochi",
            employment_type="Full-time",
            description="Coordinate front-desk and scheduling operations.",
            status=status,
            published_at=utcnow() if status == "published" else None,
            closed_at=utcnow() if status == "closed" else None,
            created_by_staff_id=staff_id,
        )
        db.session.add(v)
        db.session.commit()
        return v.id


def test_public_jobs_search_visibility_and_auth_redirect_preserves_vacancy(client, app, seed):
    active_co = seed.company("harbor-co", name="Harbor Co")
    seed.application(active_co, "approved")
    admin_active = seed.staff(active_co, "hr@harbor.test", "company_admin")

    inactive_co = seed.company("pending-co", name="Pending Co", status="inactive")
    seed.application(inactive_co, "pending")
    admin_inactive = seed.staff(inactive_co, "hr@pending.test", "company_admin")

    pub_id = _create_vacancy(app, seed, active_co, admin_active, title="Accounts Assistant", status="published")
    _create_vacancy(app, seed, active_co, admin_active, title="Secret Draft Role", status="draft")
    _create_vacancy(app, seed, active_co, admin_active, title="Closed Reception Lead", status="closed")
    _create_vacancy(app, seed, inactive_co, admin_inactive, title="Unapproved Company Role", status="published")

    # Unauthenticated visitor can browse published vacancies at /jobs
    jobs_html = client.get("/jobs").get_data(as_text=True)
    assert "Accounts Assistant" in jobs_html
    assert 'class="g g-3"' in jobs_html
    assert f'/jobs/{pub_id}' in jobs_html
    assert f'/visitor/vacancies/{pub_id}/apply' in jobs_html
    assert "Secret Draft Role" not in jobs_html
    assert "Closed Reception Lead" not in jobs_html
    assert "Unapproved Company Role" not in jobs_html

    # Job-title search works
    search_html = client.get("/jobs?q=Accounts").get_data(as_text=True)
    assert "Accounts Assistant" in search_html
    empty_html = client.get("/jobs?q=Astronaut").get_data(as_text=True)
    assert "No matching vacancies found" in empty_html

    # Vacancy detail page shows back link & login/register links preserving vacancy target
    detail = client.get(f"/jobs/{pub_id}")
    assert detail.status_code == 200
    detail_html = detail.get_data(as_text=True)
    assert 'href="/jobs"' in detail_html
    assert f"/visitor/vacancies/{pub_id}/apply" in detail_html

    # Unauthenticated Apply redirects through visitor login with vacancy context intact
    apply_get = client.get(f"/visitor/vacancies/{pub_id}/apply")
    assert apply_get.status_code == 302
    assert f"/visitor/login?next=/visitor/vacancies/{pub_id}/apply" in apply_get.headers["Location"]

    # Unauthenticated POST cannot submit guest application
    guest_post = client.post(
        f"/visitor/vacancies/{pub_id}/apply",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(PDF_BYTES), "guest.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert guest_post.status_code == 302
    assert "/visitor/login" in guest_post.headers["Location"]
    assert seed.read(lambda: db.session.scalars(select(JobApplication)).all(), company_id=active_co) == []

    # Registering with ?next=/visitor/vacancies/<id>/apply logs in and continues to the vacancy
    reg = client.post(
        f"/visitor/register?next=/visitor/vacancies/{pub_id}/apply",
        data={
            "full_name": "Meera Nair",
            "email": "meera@example.test",
            "phone": "+919876543210",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )
    assert reg.status_code == 302
    assert reg.headers["Location"].endswith(f"/visitor/vacancies/{pub_id}/apply")


def test_vacancy_application_duplicate_rules_and_closure_resubmission(client, app, seed):
    co = seed.company("palm-tech", name="Palm Tech")
    seed.application(co, "approved")
    admin_id = seed.staff(co, "admin@palm.test", "company_admin")
    vac_id = _create_vacancy(app, seed, co, admin_id, title="Support Specialist", status="published")
    draft_id = _create_vacancy(app, seed, co, admin_id, title="Draft Specialist", status="draft")

    _create_visitor(client, "applicant@example.test", "Applicant A")

    # Unavailable vacancy cannot receive an application
    assert client.post(
        f"/visitor/vacancies/{draft_id}/apply",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(PDF_BYTES), "cv.pdf"),
        },
        content_type="multipart/form-data",
    ).status_code == 404

    # First submission succeeds (stored privately in cvs/, not static/)
    submit1 = client.post(
        f"/visitor/vacancies/{vac_id}/apply",
        data={
            "visitor_id": "00000000-0000-0000-0000-000000000000",  # ignored by backend
            "phone": "+919876543210",
            "cover_note": "Five years in customer support.",
            "consent": "on",
            "cv": (io.BytesIO(PDF_BYTES), "meera_cv.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert submit1.status_code == 302
    apps = seed.read(lambda: db.session.scalars(select(JobApplication)).all(), company_id=co)
    assert len(apps) == 1
    app1 = apps[0]
    assert app1.status == "Received"
    assert app1.closed_at is None
    assert app1.is_general_interest is False

    files = seed.read(lambda: db.session.scalars(select(JobApplicationFile)).all(), company_id=co)
    assert len(files) == 1
    cv_path = Path(app.config["UPLOAD_FOLDER"]) / "cvs" / files[0].stored_name
    assert cv_path.is_file()
    assert not (Path(app.static_folder) / "cvs").exists()

    # Duplicate active application (Received -> In review -> Shortlisted) is blocked
    dup1 = client.post(
        f"/visitor/vacancies/{vac_id}/apply",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(DOCX_BYTES), "cv2.docx"),
        },
        content_type="multipart/form-data",
    )
    assert dup1.status_code == 422
    assert "already have an active" in dup1.get_data(as_text=True)

    # Company Admin moves to Shortlisted -> still active -> duplicate still blocked
    staff_client = client.application.test_client()
    login_staff(staff_client, "palm-tech", "admin@palm.test")
    assert staff_client.post(
        f"/c/palm-tech/app/recruitment/applications/{app1.id}/update",
        data={"status": "Shortlisted", "message": "Great fit, moving forward."},
    ).status_code == 302
    dup2 = client.post(
        f"/visitor/vacancies/{vac_id}/apply",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(DOCX_BYTES), "cv2.docx"),
        },
        content_type="multipart/form-data",
    )
    assert dup2.status_code == 422

    # Once marked Not selected (closed), visitor can submit a new application for the same vacancy
    assert staff_client.post(
        f"/c/palm-tech/app/recruitment/applications/{app1.id}/update",
        data={"status": "Not selected", "message": "Role filled for this cycle."},
    ).status_code == 302
    submit2 = client.post(
        f"/visitor/vacancies/{vac_id}/apply",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(DOCX_BYTES), "updated_cv.docx"),
        },
        content_type="multipart/form-data",
    )
    assert submit2.status_code == 302
    all_apps = seed.read(lambda: db.session.scalars(select(JobApplication)).all(), company_id=co)
    assert len(all_apps) == 2


def test_general_cv_toggle_per_company_isolation_and_duplicates(client, app, seed):
    co_a = seed.company("co-alpha", name="Alpha Co")
    co_b = seed.company("co-beta", name="Beta Co")
    seed.application(co_a, "approved")
    seed.application(co_b, "approved")
    seed.staff(co_a, "admin@a.test", "company_admin")
    seed.staff(co_b, "admin@b.test", "company_admin")

    _create_visitor(client, "gen@example.test", "General Candidate")

    # Disabled by default -> server returns 403
    assert client.get("/visitor/companies/co-alpha/general-cv").status_code == 403
    assert client.post(
        "/visitor/companies/co-alpha/general-cv",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(PDF_BYTES), "cv.pdf"),
        },
        content_type="multipart/form-data",
    ).status_code == 403

    # Enable general CV submissions on both Alpha & Beta
    admin_a = client.application.test_client()
    login_staff(admin_a, "co-alpha", "admin@a.test")
    assert admin_a.post("/c/co-alpha/app/recruitment/general-cv-setting", data={"accepts_general_cvs": "true"}).status_code == 302

    admin_b = client.application.test_client()
    login_staff(admin_b, "co-beta", "admin@b.test")
    assert admin_b.post("/c/co-beta/app/recruitment/general-cv-setting", data={"accepts_general_cvs": "true"}).status_code == 302

    # Submit to Alpha succeeds
    res_a = client.post(
        "/visitor/companies/co-alpha/general-cv",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(PDF_BYTES), "alpha.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert res_a.status_code == 302

    # Active general duplicate at Alpha blocked
    dup_a = client.post(
        "/visitor/companies/co-alpha/general-cv",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(PDF_BYTES), "alpha2.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert dup_a.status_code == 422

    # Beta company limit is independent -> submission to Beta succeeds
    res_b = client.post(
        "/visitor/companies/co-beta/general-cv",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(DOCX_BYTES), "beta.docx"),
        },
        content_type="multipart/form-data",
    )
    assert res_b.status_code == 302


def test_cv_upload_validation_all_negative_and_positive_cases(client, app, seed):
    co = seed.company("val-co", name="Validation Co")
    seed.application(co, "approved")
    admin_id = seed.staff(co, "admin@val.test", "company_admin")
    vac_id = _create_vacancy(app, seed, co, admin_id, title="QA Engineer", status="published")

    _create_visitor(client, "val@example.test", "Validator")

    def _upload(raw_bytes, filename, mimetype=None):
        file_obj = FileStorage(
            stream=io.BytesIO(raw_bytes),
            filename=filename,
            content_type=mimetype,
        )
        with app.app_context():
            return recruitment.validate_and_store_cv(file_obj)

    # Valid PDF & DOCX accepted
    ok_pdf, err_pdf = _upload(PDF_BYTES, "resume.pdf", "application/pdf")
    assert err_pdf is None and ok_pdf["content_type"] == "application/pdf"
    ok_docx, err_docx = _upload(
        DOCX_BYTES,
        "resume.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert err_docx is None and ok_docx["content_type"] == recruitment.DOCX_MIME

    # Over 5 MB rejected
    oversized = b"%PDF-1.4\n" + b"A" * (5 * 1024 * 1024)
    res_big, err_big = _upload(oversized, "huge.pdf", "application/pdf")
    assert res_big is None and "5 MB" in err_big

    # Unsupported types rejected
    for bad_name, bad_bytes in [
        ("cv.txt", b"plain text cv"),
        ("cv.html", b"<script>alert(1)</script>"),
        ("cv.exe", b"MZ\x90\x00"),
        ("cv.doc", b"\xd0\xcf\x11\xe0"),
    ]:
        r, e = _upload(bad_bytes, bad_name)
        assert r is None and e

    # Fake extensions & malformed content rejected
    r_fake_pdf, _ = _upload(b"<html>not pdf</html>", "fake.pdf", "application/pdf")
    assert r_fake_pdf is None
    plain_zip = io.BytesIO()
    with zipfile.ZipFile(plain_zip, "w") as zf:
        zf.writestr("hello.txt", "not a docx")
    r_fake_docx, _ = _upload(plain_zip.getvalue(), "fake.docx")
    assert r_fake_docx is None
    r_bad_zip, _ = _upload(b"PK\x03\x04corrupted", "broken.docx")
    assert r_bad_zip is None

    # MIME-type mismatches handled safely
    r_mime_pdf, err_mime = _upload(PDF_BYTES, "mismatch.pdf", "text/html")
    assert r_mime_pdf is None and "MIME" in err_mime
    r_mime_docx, err_mime2 = _upload(DOCX_BYTES, "mismatch.docx", "application/pdf")
    assert r_mime_docx is None and "MIME" in err_mime2

    # Integration check via HTTP POST leaves no partial DB row on invalid CV
    resp = client.post(
        f"/visitor/vacancies/{vac_id}/apply",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(b"<html>bad</html>"), "evil.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 422
    assert seed.read(lambda: db.session.scalars(select(JobApplication)).all(), company_id=co) == []


def test_recruitment_permissions_cross_company_download_audit_and_visitor_isolation(client, app, seed):
    co_a = seed.company("rec-a", name="Rec A")
    co_b = seed.company("rec-b", name="Rec B")
    seed.application(co_a, "approved")
    seed.application(co_b, "approved")

    seed.staff(co_a, "admin@reca.test", "company_admin")
    rec_no = seed.staff(co_a, "rec_no@reca.test", "receptionist", login_id="recno")
    seed.staff(co_b, "admin@recb.test", "company_admin")
    admin_a_id = seed.read(
        lambda: db.session.scalar(
            select(StaffUser.id).where(StaffUser.company_id == co_a, StaffUser.email == "admin@reca.test")
        ),
        company_id=co_a,
    )
    vac_a = _create_vacancy(app, seed, co_a, admin_a_id, title="HR Assistant", status="published")

    # Visitor A applies to Company A
    v_a = client.application.test_client()
    _create_visitor(v_a, "va@example.test", "Visitor Alpha")
    assert v_a.post(
        f"/visitor/vacancies/{vac_a}/apply",
        data={
            "phone": "+919876543210",
            "consent": "on",
            "cv": (io.BytesIO(PDF_BYTES), "alpha_resume.pdf"),
        },
        content_type="multipart/form-data",
    ).status_code == 302
    app_row = seed.read(lambda: db.session.scalar(select(JobApplication)), company_id=co_a)

    # Visitor B cannot view Visitor A's application or download CV
    v_b = client.application.test_client()
    _create_visitor(v_b, "vb@example.test", "Visitor Beta")
    assert v_b.get(f"/visitor/applications/{app_row.id}").status_code == 404
    assert v_b.get(f"/c/rec-a/app/recruitment/applications/{app_row.id}/cv").status_code == 302

    # Receptionist WITHOUT can_manage_recruitment gets 403 across all recruitment routes
    rec_client = client.application.test_client()
    login_staff(rec_client, "rec-a", login_id="recno", login_role="receptionist")
    assert rec_client.get("/c/rec-a/app/today").status_code == 200
    assert "Recruitment" not in rec_client.get("/c/rec-a/app/today").get_data(as_text=True)
    for blocked in (
        "/c/rec-a/app/recruitment",
        f"/c/rec-a/app/recruitment/applications/{app_row.id}",
        f"/c/rec-a/app/recruitment/applications/{app_row.id}/cv",
        "/c/rec-a/app/recruitment/vacancies/new",
    ):
        assert rec_client.get(blocked).status_code == 403
    assert rec_client.post(
        f"/c/rec-a/app/recruitment/applications/{app_row.id}/update",
        data={"status": "In review"},
    ).status_code == 403

    # Company B admin cannot access Company A applications or CVs
    b_client = client.application.test_client()
    login_staff(b_client, "rec-b", "admin@recb.test")
    assert b_client.get(f"/c/rec-a/app/recruitment/applications/{app_row.id}/cv").status_code == 403

    # Company Admin grants recruitment permission to receptionist -> access succeeds & audited CV download works
    a_client = client.application.test_client()
    login_staff(a_client, "rec-a", "admin@reca.test")
    assert a_client.post(
        f"/c/rec-a/app/receptionists/{rec_no}/recruitment-permission",
        data={"enabled": "true"},
    ).status_code == 302

    assert rec_client.get("/c/rec-a/app/recruitment").status_code == 200
    assert "Recruitment" in rec_client.get("/c/rec-a/app/today").get_data(as_text=True)

    dl = rec_client.get(f"/c/rec-a/app/recruitment/applications/{app_row.id}/cv")
    assert dl.status_code == 200
    assert dl.data == PDF_BYTES
    assert "attachment" in dl.headers["Content-Disposition"]
    assert dl.headers["X-Content-Type-Options"] == "nosniff"
    assert "no-store" in dl.headers["Cache-Control"]

    audits = seed.read(
        lambda: db.session.scalars(
            select(AuditLog).where(AuditLog.action == "recruitment.cv_downloaded")
        ).all(),
        company_id=co_a,
    )
    assert len(audits) == 1
    assert audits[0].actor_id == rec_no

    # Message from staff appears in Visitor Alpha's application detail & notifications (not Beta's)
    assert rec_client.post(
        f"/c/rec-a/app/recruitment/applications/{app_row.id}/update",
        data={"status": "In review", "message": "Please share your notice period."},
    ).status_code == 302
    va_detail = v_a.get(f"/visitor/applications/{app_row.id}").get_data(as_text=True)
    assert "In review" in va_detail and "Please share your notice period." in va_detail
    va_dash = v_a.get("/visitor/?tab=applications").get_data(as_text=True)
    assert app_row.reference in va_dash
    vb_notifs = seed.read(
        lambda: db.session.scalars(
            select(VisitorNotification).where(VisitorNotification.category == "recruitment")
        ).all(),
        visitor_id=seed.read(
            lambda: db.session.scalar(select(Visitor.id).where(Visitor.email == "vb@example.test"))
        ),
    )
    assert vb_notifs == []


def test_cv_retention_90_day_post_closure_purge_and_cli(client, app, seed, monkeypatch):
    co = seed.company("ret-co", name="Retention Co")
    seed.application(co, "approved")
    admin_id = seed.staff(co, "admin@ret.test", "company_admin")
    vac_id = _create_vacancy(app, seed, co, admin_id, title="Retention Tester", status="published")

    # Visitor 1: Active application older than 180 days (must NEVER purge)
    v1 = client.application.test_client()
    _create_visitor(v1, "active180@example.test", "Active Old")
    v1.post(
        f"/visitor/vacancies/{vac_id}/apply",
        data={"phone": "+919876543210", "consent": "on", "cv": (io.BytesIO(PDF_BYTES), "active.pdf")},
        content_type="multipart/form-data",
    )

    # Visitor 2: Closed 89 days ago (must NOT purge yet)
    v2 = client.application.test_client()
    _create_visitor(v2, "closed89@example.test", "Closed 89d")
    v2.post(
        f"/visitor/vacancies/{vac_id}/apply",
        data={"phone": "+919876543210", "consent": "on", "cv": (io.BytesIO(PDF_BYTES), "closed89.pdf")},
        content_type="multipart/form-data",
    )

    # Visitor 3: Closed 91 days ago (MUST purge)
    v3 = client.application.test_client()
    _create_visitor(v3, "closed91@example.test", "Closed 91d")
    v3.post(
        f"/visitor/vacancies/{vac_id}/apply",
        data={"phone": "+919876543210", "consent": "on", "cv": (io.BytesIO(DOCX_BYTES), "closed91.docx")},
        content_type="multipart/form-data",
    )

    now = utcnow()
    with app.app_context(), tenant_context(co):
        rows = db.session.scalars(select(JobApplication).order_by(JobApplication.created_at.asc())).all()
        app_active, app_89, app_91 = rows
        app_active.created_at = now - timedelta(days=180)
        app_89.status = "Not selected"
        app_89.closed_at = now - timedelta(days=89)
        app_91.status = "Not selected"
        app_91.closed_at = now - timedelta(days=91)
        db.session.commit()

        files = {
            f.application_id: f.stored_name
            for f in db.session.scalars(select(JobApplicationFile)).all()
        }
        active_id, id_89, id_91 = app_active.id, app_89.id, app_91.id

    cvs_dir = Path(app.config["UPLOAD_FOLDER"]) / "cvs"
    assert (cvs_dir / files[active_id]).is_file()
    assert (cvs_dir / files[id_89]).is_file()
    assert (cvs_dir / files[id_91]).is_file()

    runner: CliRunner = app.test_cli_runner()

    # A physical deletion failure must leave the database record unpurged.
    original_unlink = Path.unlink

    def fail_target_unlink(self, *args, **kwargs):
        if self.name == files[id_91]:
            raise OSError("Simulated file deletion failure")
        return original_unlink(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_target_unlink)
        failed_res = runner.invoke(args=["purge-expired-cvs"])
        assert failed_res.exit_code == 0
        assert "Purged 0 expired CV file(s)." in failed_res.output
        assert (cvs_dir / files[id_91]).is_file()

        with app.app_context(), tenant_context(co):
            failed_file = db.session.scalar(
                select(JobApplicationFile).where(
                    JobApplicationFile.application_id == id_91
                )
            )
            assert failed_file.is_purged is False
            assert failed_file.purged_at is None
            assert db.session.scalar(
                select(AuditLog.id).where(
                    AuditLog.action == "recruitment.cv_purged"
                )
            ) is None

    # Run retention CLI command
    res = runner.invoke(args=["purge-expired-cvs"])
    assert res.exit_code == 0
    assert "Purged 1 expired CV file(s)." in res.output

    # Physical file for closed91 removed; active & 89-day preserved; metadata kept & marked purged
    assert (cvs_dir / files[active_id]).is_file()
    assert (cvs_dir / files[id_89]).is_file()
    assert not (cvs_dir / files[id_91]).exists()

    with app.app_context(), tenant_context(co):
        purged_file = db.session.scalar(
            select(JobApplicationFile).where(JobApplicationFile.application_id == id_91)
        )
        assert purged_file is not None
        assert purged_file.is_purged is True
        assert purged_file.purged_at is not None
        assert db.session.get(JobApplication, id_91) is not None
        purge_audits = db.session.scalars(
            select(AuditLog).where(AuditLog.action == "recruitment.cv_purged")
        ).all()
        assert len(purge_audits) == 1

    # Purged file is no longer downloadable
    admin_client = client.application.test_client()
    login_staff(admin_client, "ret-co", "admin@ret.test")
    assert admin_client.get(f"/c/ret-co/app/recruitment/applications/{id_89}/cv").status_code == 200
    assert admin_client.get(f"/c/ret-co/app/recruitment/applications/{id_91}/cv").status_code == 404

    # Safe to retry
    assert runner.invoke(args=["purge-expired-cvs"]).output.strip() == "Purged 0 expired CV file(s)."
