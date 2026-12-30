"""Stage 7A recruitment service: vacancies, applications, private CV validation/storage, messages, and retention."""
import errno
import hashlib
import io
import secrets
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from flask import current_app
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models.accounts import AccountStatus, StaffUser, Visitor
from app.models.appointments import VisitorNotification
from app.models.base import utcnow
from app.models.company import ApplicationStatus, Company, CompanyApplication, CompanyStatus
from app.models.directory import Department, Employee
from app.models.recruitment import (
    CLOSED_RECRUITMENT_STATUSES,
    CV_MAX_BYTES,
    CV_RETENTION_DAYS,
    DOCX_MIME,
    JobApplication,
    JobApplicationFile,
    JobApplicationUpdate,
    JobVacancy,
    RecruitmentApplicationStatus,
    RecruitmentUpdateKind,
    VacancyStatus,
)
from app.models.system import AuditLog
from app.security.tenancy import tenant_context, visitor_context
from app.services import audit, onboarding
from app.services.directory import CONTROL_CHARS, PHONE_PATTERN, like_pattern, parse_uuid

EMPLOYMENT_TYPE_OPTIONS = (
    ("Full-time", "Full-time"),
    ("Part-time", "Part-time"),
    ("Contract", "Contract"),
    ("Internship", "Internship"),
)
ALLOWED_CV_FORMATS = {
    ".pdf": "application/pdf",
    ".docx": DOCX_MIME,
}
VACANCY_STATUS_VALUES = tuple(item.value for item in VacancyStatus)
APPLICATION_STATUS_VALUES = tuple(item.value for item in RecruitmentApplicationStatus)
STAFF_REVIEW_STATUS_VALUES = (
    RecruitmentApplicationStatus.RECEIVED.value,
    RecruitmentApplicationStatus.IN_REVIEW.value,
    RecruitmentApplicationStatus.SHORTLISTED.value,
    RecruitmentApplicationStatus.OFFER_SENT.value,
    RecruitmentApplicationStatus.NOT_SELECTED.value,
)
ACTIVE_APPLICATION_STATUS_SET = {
    RecruitmentApplicationStatus.RECEIVED.value,
    RecruitmentApplicationStatus.IN_REVIEW.value,
    RecruitmentApplicationStatus.SHORTLISTED.value,
    RecruitmentApplicationStatus.OFFER_SENT.value,
    RecruitmentApplicationStatus.OFFER_ACCEPTED.value,
}


def _clean_line(raw: str | None, maximum: int) -> str:
    cleaned = CONTROL_CHARS.sub(" ", raw or "")
    return " ".join(cleaned.split())[:maximum]


def _clean_text(raw: str | None, maximum: int) -> str:
    cleaned = CONTROL_CHARS.sub("", (raw or "").replace("\r\n", "\n")).strip()
    return cleaned[:maximum]


def _require_recruitment_staff(staff_user: StaffUser, company: Company) -> None:
    if (
        staff_user is None
        or staff_user.company_id != company.id
        or company.status != CompanyStatus.ACTIVE.value
        or not staff_user.has_recruitment_access
    ):
        raise PermissionError("Recruitment permission is required.")


def cv_upload_root(*, create: bool = False) -> Path:
    """Private directory `<upload_root>/cvs` kept strictly outside `static/`."""
    base = onboarding.upload_root(create=create)
    static_root = Path(current_app.static_folder).resolve()
    cvs_root = (base / "cvs").resolve()
    if cvs_root == static_root or static_root in cvs_root.parents:
        raise RuntimeError("CV upload directory must never reside inside static/.")
    if create:
        if onboarding._is_vercel_readonly_target(base / "cvs", cvs_root):
            raise OSError(
                errno.EROFS,
                "CV upload directory cannot be created inside Vercel's read-only filesystem.",
                str(cvs_root),
            )
        cvs_root.mkdir(parents=True, exist_ok=True)
    return cvs_root


def _is_valid_pdf_bytes(data: bytes) -> bool:
    if len(data) < 12 or not data.startswith(b"%PDF-"):
        return False
    return chr(data[5]).isdigit()


def _is_valid_docx_bytes(data: bytes) -> bool:
    if len(data) < 30 or not data.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            names = set(zf.namelist())
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                return False
            for required_member in ("[Content_Types].xml", "word/document.xml"):
                info = zf.getinfo(required_member)
                if info.file_size > 20 * 1024 * 1024:
                    return False
                content = zf.read(required_member)
                if not content.strip():
                    return False
            return True
    except (zipfile.BadZipFile, KeyError, RuntimeError, ValueError):
        return False


def validate_and_store_cv(file_storage) -> tuple[dict | None, str | None]:
    """Validate PDF/DOCX CV (<= 5 MB) via content inspection and store privately in `cvs/`."""
    has_file = file_storage is not None and bool((file_storage.filename or "").strip())
    if not has_file:
        return None, "A CV file (PDF or DOCX, up to 5 MB) is required."

    max_bytes = int(current_app.config.get("MAX_CV_BYTES") or CV_MAX_BYTES)
    original = Path(file_storage.filename).name.strip()[:255]
    ext = Path(original).suffix.lower()
    canonical_mime = ALLOWED_CV_FORMATS.get(ext)
    if canonical_mime is None:
        return None, "Only PDF and DOCX CV files are permitted."

    declared_mime = (getattr(file_storage, "mimetype", None) or "").strip().lower()
    if declared_mime and declared_mime not in (canonical_mime, "application/octet-stream"):
        return None, "Uploaded CV MIME type does not match the selected PDF or DOCX format."

    stream = file_storage.stream
    stream.seek(0)
    data = stream.read(max_bytes + 1)
    if not data:
        return None, "Uploaded CV file is empty."
    if len(data) > max_bytes:
        return None, "CV file exceeds the 5 MB upload limit."

    valid_content = _is_valid_pdf_bytes(data) if ext == ".pdf" else _is_valid_docx_bytes(data)
    if not valid_content:
        return None, "CV file contents do not match a valid PDF or DOCX document."

    stored_name = f"{secrets.token_hex(24)}{ext}"
    digest = hashlib.sha256(data).hexdigest()
    try:
        dest = cv_upload_root(create=True) / stored_name
        dest.write_bytes(data)
    except OSError:
        return None, "CV uploads are unavailable because storage is read-only or not writable."
    return {
        "original_filename": original,
        "stored_name": stored_name,
        "content_type": canonical_mime,
        "size_bytes": len(data),
        "sha256": digest,
    }, None


def remove_cv_file(stored_name: str | None) -> None:
    if not stored_name or "/" in stored_name or "\\" in stored_name or ".." in stored_name:
        return
    try:
        root = cv_upload_root(create=False)
        if not root.is_dir():
            return
        candidate = (root / stored_name).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            candidate.unlink()
    except OSError:
        pass


def resolve_cv_file(cv_file: JobApplicationFile | None) -> Path | None:
    """Resolve an unpurged CV inside `cvs/`, refusing purged or out-of-bounds paths."""
    if cv_file is None or cv_file.is_purged or cv_file.purged_at is not None:
        return None
    name = cv_file.stored_name or ""
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    try:
        root = cv_upload_root(create=False)
        if not root.is_dir():
            return None
        candidate = (root / name).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
        return candidate
    except OSError:
        return None


def _active_approved_companies() -> list[Company]:
    companies = db.session.scalars(
        select(Company)
        .where(Company.status == CompanyStatus.ACTIVE.value)
        .order_by(func.lower(Company.display_name), Company.id)
    ).all()
    eligible: list[Company] = []
    for company in companies:
        with tenant_context(company.id):
            app_status = db.session.scalar(
                select(CompanyApplication.status).where(
                    CompanyApplication.company_id == company.id
                )
            )
        if app_status is not None and app_status != ApplicationStatus.APPROVED.value:
            continue
        eligible.append(company)
    return eligible


def is_company_publicly_eligible(company: Company | None) -> bool:
    if company is None or company.status != CompanyStatus.ACTIVE.value:
        return False
    with tenant_context(company.id):
        app_status = db.session.scalar(
            select(CompanyApplication.status).where(CompanyApplication.company_id == company.id)
        )
    return app_status is None or app_status == ApplicationStatus.APPROVED.value


def list_public_vacancies(
    *,
    query_text: str | None = None,
    company_slug: str | None = None,
    limit: int = 60,
) -> list[dict]:
    """Return published vacancies belonging only to active/approved companies."""
    q = _clean_line(query_text, 100) if query_text else ""
    slug_filter = (company_slug or "").strip().lower()
    items: list[dict] = []
    for company in _active_approved_companies():
        if slug_filter and company.slug != slug_filter:
            continue
        with tenant_context(company.id):
            stmt = (
                select(JobVacancy)
                .options(joinedload(JobVacancy.department))
                .where(
                    JobVacancy.company_id == company.id,
                    JobVacancy.status == VacancyStatus.PUBLISHED.value,
                )
            )
            if q:
                stmt = stmt.where(JobVacancy.title.ilike(like_pattern(q), escape="\\"))
            rows = db.session.scalars(
                stmt.order_by(JobVacancy.published_at.desc().nullslast(), JobVacancy.created_at.desc())
            ).all()
            cap_map = vacancy_capacity_map(company.id, [v.id for v in rows], vacancies=rows)
            for v in rows:
                cap = cap_map[v.id]
                items.append(
                    {
                        "id": v.id,
                        "title": v.title,
                        "company_name": company.display_name,
                        "company_slug": company.slug,
                        "company_initials": "".join(p[:1].upper() for p in (company.display_name or "").split()[:2]) or company.slug[:2].upper(),
                        "department_name": v.department.name if v.department else None,
                        "location": v.location,
                        "employment_type": v.employment_type,
                        "positions_needed": cap["positions_needed"],
                        "hired_count": cap["hired_count"],
                        "remaining_positions": cap["remaining_positions"],
                        "is_filled": cap["is_filled"],
                        "published_at": v.published_at or v.created_at,
                    }
                )
                if len(items) >= limit:
                    return items
    return items


def vacancy_capacity_map(
    company_id,
    vacancy_ids: list,
    *,
    vacancies: list[JobVacancy] | None = None,
) -> dict:
    """Calculate hired positions strictly from linked Employee records for each vacancy."""
    if not vacancy_ids:
        return {}
    if vacancies is None:
        vacancies = list(
            db.session.scalars(
                select(JobVacancy).where(
                    JobVacancy.company_id == company_id,
                    JobVacancy.id.in_(vacancy_ids),
                )
            ).all()
        )
    needed_map = {v.id: max(1, int(getattr(v, "positions_needed", 1) or 1)) for v in vacancies}
    hired_rows = db.session.execute(
        select(JobApplication.vacancy_id, func.count(Employee.id))
        .join(
            Employee,
            (Employee.company_id == JobApplication.company_id)
            & (Employee.job_application_id == JobApplication.id),
        )
        .where(
            JobApplication.company_id == company_id,
            JobApplication.vacancy_id.in_(vacancy_ids),
            JobApplication.status == RecruitmentApplicationStatus.HIRED.value,
        )
        .group_by(JobApplication.vacancy_id)
    ).all()
    hired_map = {vid: int(cnt) for vid, cnt in hired_rows}
    out = {}
    for vid in vacancy_ids:
        needed = needed_map.get(vid, 1)
        hired = hired_map.get(vid, 0)
        rem = max(0, needed - hired)
        out[vid] = {
            "positions_needed": needed,
            "hired_count": hired,
            "remaining_positions": rem,
            "is_filled": hired >= needed,
        }
    return out


def vacancy_capacity_summary(company_id, vacancy: JobVacancy) -> dict[str, int | bool]:
    with tenant_context(company_id):
        return vacancy_capacity_map(company_id, [vacancy.id], vacancies=[vacancy])[vacancy.id]


def list_company_public_vacancies(company: Company) -> list[JobVacancy]:
    if not is_company_publicly_eligible(company):
        return []
    with tenant_context(company.id):
        return list(
            db.session.scalars(
                select(JobVacancy)
                .options(joinedload(JobVacancy.department))
                .where(
                    JobVacancy.company_id == company.id,
                    JobVacancy.status == VacancyStatus.PUBLISHED.value,
                )
                .order_by(JobVacancy.published_at.desc().nullslast(), JobVacancy.created_at.desc())
            ).all()
        )


def get_public_vacancy(vacancy_id) -> tuple[Company | None, JobVacancy | None]:
    for company in _active_approved_companies():
        with tenant_context(company.id):
            vacancy = db.session.scalar(
                select(JobVacancy)
                .options(joinedload(JobVacancy.department))
                .where(
                    JobVacancy.id == vacancy_id,
                    JobVacancy.company_id == company.id,
                    JobVacancy.status == VacancyStatus.PUBLISHED.value,
                )
            )
            if vacancy is not None:
                return company, vacancy
    return None, None


def visitor_vacancy_application(company_id, vacancy_id, visitor_id) -> JobApplication | None:
    """Return any existing application by this visitor for this vacancy (permanent per-vacancy limit)."""
    with tenant_context(company_id), visitor_context(visitor_id):
        return db.session.scalar(
            select(JobApplication).where(
                JobApplication.company_id == company_id,
                JobApplication.vacancy_id == vacancy_id,
                JobApplication.visitor_id == visitor_id,
            )
        )


def visitor_has_active_vacancy_application(company_id, vacancy_id, visitor_id) -> JobApplication | None:
    """Permanent per-vacancy application check (preserves call-site signature cleanly)."""
    return visitor_vacancy_application(company_id, vacancy_id, visitor_id)


def visitor_applied_vacancies_map(visitor_id) -> dict:
    """Return {vacancy_id: JobApplication} across all applications owned by visitor_id."""
    if visitor_id is None:
        return {}
    with visitor_context(visitor_id):
        rows = db.session.scalars(
            select(JobApplication).where(
                JobApplication.visitor_id == visitor_id,
                JobApplication.vacancy_id.is_not(None),
            )
        ).all()
    return {row.vacancy_id: row for row in rows if row.vacancy_id is not None}


def visitor_has_active_general_submission(company_id, visitor_id) -> JobApplication | None:
    with tenant_context(company_id), visitor_context(visitor_id):
        return db.session.scalar(
            select(JobApplication).where(
                JobApplication.company_id == company_id,
                JobApplication.visitor_id == visitor_id,
                JobApplication.is_general_interest.is_(True),
                JobApplication.status.notin_(CLOSED_RECRUITMENT_STATUSES),
            )
        )


def _new_reference(prefix: str = "REC") -> str:
    return f"{prefix}-{secrets.token_hex(4).upper()}"


def submit_vacancy_application(
    company: Company,
    vacancy_id,
    visitor: Visitor,
    *,
    phone: str | None,
    cover_note: str | None,
    consent: bool,
    cv_upload,
) -> tuple[JobApplication | None, dict[str, str]]:
    """Submit a vacancy-specific application for an authenticated visitor with mandatory PDF/DOCX CV."""
    errors: dict[str, str] = {}
    if visitor is None or visitor.status != AccountStatus.ACTIVE.value:
        return None, {"_form": "A valid signed-in visitor account is required."}
    if not is_company_publicly_eligible(company):
        return None, {"_form": "This company is not accepting applications."}

    with tenant_context(company.id):
        vacancy = db.session.scalar(
            select(JobVacancy).where(
                JobVacancy.id == vacancy_id,
                JobVacancy.company_id == company.id,
                JobVacancy.status == VacancyStatus.PUBLISHED.value,
            )
        )
    if vacancy is None:
        return None, {"_form": "This vacancy is no longer open for applications."}

    cleaned_phone = _clean_line(phone, 30)
    if not cleaned_phone:
        errors["phone"] = "Phone number is required."
    elif not PHONE_PATTERN.match(cleaned_phone):
        errors["phone"] = "Enter a valid phone number (7 to 25 digits)."

    note = _clean_text(cover_note, 2000) or None
    if not consent:
        errors["consent"] = "You must confirm that authorised HR staff at this company may open your CV."

    cap = vacancy_capacity_summary(company.id, vacancy)
    if cap["is_filled"]:
        return None, {"_form": "All positions for this vacancy have been filled."}

    if visitor_vacancy_application(company.id, vacancy.id, visitor.id) is not None:
        errors["_form"] = "You have already applied for this job at this company."
    if errors:
        return None, errors

    stored, cv_err = validate_and_store_cv(cv_upload)
    if cv_err or stored is None:
        return None, {"cv": cv_err or "A valid CV file is required."}

    now_utc = utcnow()
    try:
        with tenant_context(company.id), visitor_context(visitor.id):
            application = JobApplication(
                company_id=company.id,
                vacancy_id=vacancy.id,
                visitor_id=visitor.id,
                reference=_new_reference("APP"),
                is_general_interest=False,
                applicant_name=visitor.full_name,
                applicant_email=visitor.email,
                applicant_phone=cleaned_phone,
                cover_note=note,
                consent_acknowledged=True,
                status=RecruitmentApplicationStatus.RECEIVED.value,
                closed_at=None,
            )
            db.session.add(application)
            db.session.flush()

            db.session.add(
                JobApplicationFile(
                    company_id=company.id,
                    application_id=application.id,
                    visitor_id=visitor.id,
                    original_filename=stored["original_filename"],
                    stored_name=stored["stored_name"],
                    content_type=stored["content_type"],
                    size_bytes=stored["size_bytes"],
                    sha256=stored["sha256"],
                    is_purged=False,
                )
            )
            db.session.add(
                JobApplicationUpdate(
                    company_id=company.id,
                    application_id=application.id,
                    visitor_id=visitor.id,
                    kind=RecruitmentUpdateKind.SUBMITTED.value,
                    from_status=None,
                    to_status=RecruitmentApplicationStatus.RECEIVED.value,
                    message=f"Application submitted for {vacancy.title}.",
                    actor_audience="visitor",
                    actor_id=visitor.id,
                    created_at=now_utc,
                )
            )
            db.session.add(
                VisitorNotification(
                    visitor_id=visitor.id,
                    company_id=company.id,
                    appointment_id=None,
                    category="recruitment",
                    title=f"Application received: {vacancy.title}",
                    message=f"Your application {application.reference} to {company.display_name} was received.",
                )
            )
            audit.record(
                "recruitment.application_submitted",
                actor_audience="visitor",
                actor_id=visitor.id,
                company_id=company.id,
                target_type="job_application",
                target_id=application.id,
                detail={
                    "reference": application.reference,
                    "vacancy_id": str(vacancy.id),
                    "is_general_interest": False,
                },
            )
            db.session.commit()
            return application, {}
    except IntegrityError:
        db.session.rollback()
        remove_cv_file(stored["stored_name"])
        return None, {
            "_form": "You have already applied for this job at this company."
        }
    except Exception:
        db.session.rollback()
        remove_cv_file(stored["stored_name"])
        raise


def submit_general_cv(
    company: Company,
    visitor: Visitor,
    *,
    phone: str | None,
    cover_note: str | None,
    consent: bool,
    cv_upload,
) -> tuple[JobApplication | None, dict[str, str]]:
    """Submit a General Interest CV when enabled by an active company."""
    errors: dict[str, str] = {}
    if visitor is None or visitor.status != AccountStatus.ACTIVE.value:
        return None, {"_form": "A valid signed-in visitor account is required."}
    if not is_company_publicly_eligible(company) or not company.accepts_general_cvs:
        return None, {"_form": "This company is not currently accepting general-interest CV submissions."}

    cleaned_phone = _clean_line(phone, 30)
    if not cleaned_phone:
        errors["phone"] = "Phone number is required."
    elif not PHONE_PATTERN.match(cleaned_phone):
        errors["phone"] = "Enter a valid phone number (7 to 25 digits)."

    note = _clean_text(cover_note, 2000) or None
    if not consent:
        errors["consent"] = "You must confirm that authorised HR staff at this company may open your CV."

    if visitor_has_active_general_submission(company.id, visitor.id) is not None:
        errors["_form"] = (
            f"You already have an active general-interest submission with {company.display_name}. "
            "You can submit another only after the current one is closed."
        )
    if errors:
        return None, errors

    stored, cv_err = validate_and_store_cv(cv_upload)
    if cv_err or stored is None:
        return None, {"cv": cv_err or "A valid CV file is required."}

    now_utc = utcnow()
    try:
        with tenant_context(company.id), visitor_context(visitor.id):
            submission = JobApplication(
                company_id=company.id,
                vacancy_id=None,
                visitor_id=visitor.id,
                reference=_new_reference("GEN"),
                is_general_interest=True,
                applicant_name=visitor.full_name,
                applicant_email=visitor.email,
                applicant_phone=cleaned_phone,
                cover_note=note,
                consent_acknowledged=True,
                status=RecruitmentApplicationStatus.RECEIVED.value,
                closed_at=None,
            )
            db.session.add(submission)
            db.session.flush()

            db.session.add(
                JobApplicationFile(
                    company_id=company.id,
                    application_id=submission.id,
                    visitor_id=visitor.id,
                    original_filename=stored["original_filename"],
                    stored_name=stored["stored_name"],
                    content_type=stored["content_type"],
                    size_bytes=stored["size_bytes"],
                    sha256=stored["sha256"],
                    is_purged=False,
                )
            )
            db.session.add(
                JobApplicationUpdate(
                    company_id=company.id,
                    application_id=submission.id,
                    visitor_id=visitor.id,
                    kind=RecruitmentUpdateKind.SUBMITTED.value,
                    from_status=None,
                    to_status=RecruitmentApplicationStatus.RECEIVED.value,
                    message=f"General-interest CV submitted to {company.display_name}.",
                    actor_audience="visitor",
                    actor_id=visitor.id,
                    created_at=now_utc,
                )
            )
            db.session.add(
                VisitorNotification(
                    visitor_id=visitor.id,
                    company_id=company.id,
                    appointment_id=None,
                    category="recruitment",
                    title=f"General CV received: {company.display_name}",
                    message=(
                        f"Your general-interest CV submission {submission.reference} to "
                        f"{company.display_name} was received."
                    ),
                )
            )
            audit.record(
                "recruitment.general_cv_submitted",
                actor_audience="visitor",
                actor_id=visitor.id,
                company_id=company.id,
                target_type="job_application",
                target_id=submission.id,
                detail={"reference": submission.reference, "is_general_interest": True},
            )
            db.session.commit()
            return submission, {}
    except IntegrityError:
        db.session.rollback()
        remove_cv_file(stored["stored_name"])
        return None, {
            "_form": f"You already have an active general-interest submission with {company.display_name}."
        }
    except Exception:
        db.session.rollback()
        remove_cv_file(stored["stored_name"])
        raise


def list_visitor_applications(visitor_id) -> list[JobApplication]:
    with visitor_context(visitor_id):
        apps = list(
            db.session.scalars(
                select(JobApplication)
                .options(
                    joinedload(JobApplication.company),
                    joinedload(JobApplication.cv_file),
                )
                .where(JobApplication.visitor_id == visitor_id)
                .order_by(JobApplication.created_at.desc())
            ).unique().all()
        )
    _hydrate_visitor_application_refs(apps)
    return apps


def _hydrate_visitor_application_refs(apps: list[JobApplication]) -> None:
    """Safely hydrate vacancy and department details for a visitor's own applications."""
    by_company: dict = {}
    for row in apps:
        if row.vacancy_id is not None or row.hired_department_id is not None:
            by_company.setdefault(row.company_id, []).append(row)
    for company_id, comp_apps in by_company.items():
        with tenant_context(company_id):
            vac_ids = {a.vacancy_id for a in comp_apps if a.vacancy_id is not None}
            vacs = (
                {
                    v.id: v
                    for v in db.session.scalars(
                        select(JobVacancy)
                        .options(joinedload(JobVacancy.department))
                        .where(JobVacancy.company_id == company_id, JobVacancy.id.in_(vac_ids))
                    ).unique().all()
                }
                if vac_ids
                else {}
            )
            dept_ids = {a.hired_department_id for a in comp_apps if a.hired_department_id is not None}
            depts = (
                {
                    d.id: d
                    for d in db.session.scalars(
                        select(Department).where(
                            Department.company_id == company_id, Department.id.in_(dept_ids)
                        )
                    ).all()
                }
                if dept_ids
                else {}
            )
            for row in comp_apps:
                if row.vacancy_id is not None and row.vacancy_id in vacs:
                    row.vacancy = vacs[row.vacancy_id]
                if row.hired_department_id is not None and row.hired_department_id in depts:
                    row.hired_department = depts[row.hired_department_id]


def get_visitor_application(visitor_id, application_id) -> JobApplication | None:
    with visitor_context(visitor_id):
        app_row = db.session.scalars(
            select(JobApplication)
            .options(
                joinedload(JobApplication.company),
                joinedload(JobApplication.cv_file),
                joinedload(JobApplication.updates),
            )
            .where(
                JobApplication.id == application_id,
                JobApplication.visitor_id == visitor_id,
            )
        ).unique().one_or_none()
    if app_row is not None:
        _hydrate_visitor_application_refs([app_row])
    return app_row


# ---- Company HR / Recruitment staff operations ----

def list_company_vacancies(company: Company, staff_user: StaffUser) -> list[JobVacancy]:
    _require_recruitment_staff(staff_user, company)
    return list(
        db.session.scalars(
            select(JobVacancy)
            .options(joinedload(JobVacancy.department))
            .where(JobVacancy.company_id == company.id)
            .order_by(JobVacancy.created_at.desc())
        ).all()
    )


def get_company_vacancy(company: Company, staff_user: StaffUser, vacancy_id) -> JobVacancy | None:
    _require_recruitment_staff(staff_user, company)
    return db.session.scalar(
        select(JobVacancy)
        .options(joinedload(JobVacancy.department))
        .where(JobVacancy.id == vacancy_id, JobVacancy.company_id == company.id)
    )


def _validate_vacancy_fields(company: Company, form_data) -> tuple[dict | None, dict[str, str]]:
    errors: dict[str, str] = {}
    title = _clean_line(form_data.get("title"), 140)
    location = _clean_line(form_data.get("location"), 120) or None
    emp_type = _clean_line(form_data.get("employment_type"), 40)
    description = _clean_text(form_data.get("description"), 5000)
    status = (form_data.get("status") or VacancyStatus.DRAFT.value).strip().lower()
    raw_dept = (form_data.get("department_id") or "").strip()
    raw_positions = (form_data.get("positions_needed") or "").strip()

    positions_needed = 1
    if raw_positions:
        try:
            positions_needed = int(raw_positions)
        except ValueError:
            errors["positions_needed"] = "Enter a whole number between 1 and 1000."
        else:
            if positions_needed < 1 or positions_needed > 1000:
                errors["positions_needed"] = "Positions needed must be between 1 and 1000."

    if not title:
        errors["title"] = "Vacancy title is required."
    valid_types = {opt[0] for opt in EMPLOYMENT_TYPE_OPTIONS}
    if emp_type not in valid_types:
        errors["employment_type"] = "Select a valid employment type."
    if not description:
        errors["description"] = "Vacancy description is required."
    if status not in VACANCY_STATUS_VALUES:
        errors["status"] = "Choose a valid vacancy status."

    dept_id = None
    if raw_dept:
        parsed_dept = parse_uuid(raw_dept)
        dept = (
            db.session.scalar(
                select(Department).where(
                    Department.id == parsed_dept,
                    Department.company_id == company.id,
                )
            )
            if parsed_dept is not None
            else None
        )
        if dept is None:
            errors["department_id"] = "Select a valid department in your company."
        else:
            dept_id = dept.id

    if errors:
        return None, errors
    return {
        "title": title,
        "location": location,
        "employment_type": emp_type,
        "positions_needed": positions_needed,
        "description": description,
        "status": status,
        "department_id": dept_id,
    }, {}


def create_vacancy(company: Company, staff_user: StaffUser, form_data) -> tuple[JobVacancy | None, dict[str, str]]:
    _require_recruitment_staff(staff_user, company)
    cleaned, errors = _validate_vacancy_fields(company, form_data)
    if errors or cleaned is None:
        return None, errors

    now_utc = utcnow()
    vacancy = JobVacancy(
        company_id=company.id,
        department_id=cleaned["department_id"],
        title=cleaned["title"],
        location=cleaned["location"],
        employment_type=cleaned["employment_type"],
        positions_needed=cleaned["positions_needed"],
        description=cleaned["description"],
        status=cleaned["status"],
        published_at=now_utc if cleaned["status"] == VacancyStatus.PUBLISHED.value else None,
        closed_at=now_utc if cleaned["status"] == VacancyStatus.CLOSED.value else None,
        created_by_staff_id=staff_user.id,
    )
    db.session.add(vacancy)
    db.session.flush()
    audit.record(
        "recruitment.vacancy_created",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="job_vacancy",
        target_id=vacancy.id,
        detail={"status": vacancy.status},
    )
    db.session.commit()
    return vacancy, {}


def update_vacancy(
    company: Company,
    staff_user: StaffUser,
    vacancy: JobVacancy,
    form_data,
) -> dict[str, str]:
    _require_recruitment_staff(staff_user, company)
    if vacancy.company_id != company.id:
        raise PermissionError("Cross-company vacancy update denied.")
    cleaned, errors = _validate_vacancy_fields(company, form_data)
    if errors or cleaned is None:
        return errors

    cap = vacancy_capacity_summary(company.id, vacancy)
    if cleaned["positions_needed"] < cap["hired_count"]:
        return {
            "positions_needed": (
                f"Positions needed cannot be less than {cap['hired_count']} already hired employee(s)."
            )
        }

    old_status = vacancy.status
    now_utc = utcnow()
    vacancy.department_id = cleaned["department_id"]
    vacancy.title = cleaned["title"]
    vacancy.location = cleaned["location"]
    vacancy.employment_type = cleaned["employment_type"]
    vacancy.positions_needed = cleaned["positions_needed"]
    vacancy.description = cleaned["description"]
    vacancy.status = cleaned["status"]
    if cleaned["status"] == VacancyStatus.PUBLISHED.value and vacancy.published_at is None:
        vacancy.published_at = now_utc
    if cleaned["status"] == VacancyStatus.CLOSED.value:
        vacancy.closed_at = vacancy.closed_at or now_utc
    else:
        vacancy.closed_at = None

    audit.record(
        "recruitment.vacancy_updated",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="job_vacancy",
        target_id=vacancy.id,
        detail={"from_status": old_status, "to_status": vacancy.status},
    )
    db.session.commit()
    return {}


def publish_vacancy(company: Company, staff_user: StaffUser, vacancy: JobVacancy) -> str | None:
    """Publish a draft/closed company vacancy onto public listings after verifying ownership."""
    _require_recruitment_staff(staff_user, company)
    if vacancy.company_id != company.id:
        raise PermissionError("Cross-company vacancy update denied.")
    old_status = vacancy.status
    if old_status == VacancyStatus.PUBLISHED.value:
        return None
    vacancy.status = VacancyStatus.PUBLISHED.value
    vacancy.published_at = vacancy.published_at or utcnow()
    vacancy.closed_at = None
    audit.record(
        "recruitment.vacancy_updated",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="job_vacancy",
        target_id=vacancy.id,
        detail={"from_status": old_status, "to_status": vacancy.status},
    )
    db.session.commit()
    return None


def set_accepts_general_cvs(company: Company, staff_user: StaffUser, enabled: bool) -> None:
    _require_recruitment_staff(staff_user, company)
    company.accepts_general_cvs = bool(enabled)
    audit.record(
        "recruitment.general_cv_setting_updated",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="company",
        target_id=company.id,
        detail={"accepts_general_cvs": bool(enabled)},
    )
    db.session.commit()


def list_company_applications(
    company: Company,
    staff_user: StaffUser,
    *,
    status: str = "",
    kind: str = "",
    q: str = "",
) -> list[JobApplication]:
    _require_recruitment_staff(staff_user, company)
    stmt = (
        select(JobApplication)
        .options(
            joinedload(JobApplication.vacancy),
            joinedload(JobApplication.cv_file),
            joinedload(JobApplication.updates),
        )
        .where(JobApplication.company_id == company.id)
    )
    if status in APPLICATION_STATUS_VALUES:
        stmt = stmt.where(JobApplication.status == status)
    if kind == "vacancy":
        stmt = stmt.where(JobApplication.is_general_interest.is_(False))
    elif kind == "general":
        stmt = stmt.where(JobApplication.is_general_interest.is_(True))
    cleaned_q = _clean_line(q, 100)
    if cleaned_q:
        pat = like_pattern(cleaned_q)
        stmt = stmt.where(
            or_(
                JobApplication.applicant_name.ilike(pat, escape="\\"),
                JobApplication.applicant_email.ilike(pat, escape="\\"),
                JobApplication.reference.ilike(pat, escape="\\"),
            )
        )
    return list(db.session.scalars(stmt.order_by(JobApplication.created_at.desc())).unique().all())


def get_company_application(company: Company, staff_user: StaffUser, application_id) -> JobApplication | None:
    _require_recruitment_staff(staff_user, company)
    return db.session.scalars(
        select(JobApplication)
        .options(
            joinedload(JobApplication.vacancy).joinedload(JobVacancy.department),
            joinedload(JobApplication.cv_file),
            joinedload(JobApplication.updates),
            joinedload(JobApplication.hired_department),
            joinedload(JobApplication.hired_employee),
        )
        .where(
            JobApplication.id == application_id,
            JobApplication.company_id == company.id,
        )
    ).unique().one_or_none()


def update_application_and_message(
    company: Company,
    staff_user: StaffUser,
    application: JobApplication,
    *,
    new_status: str | None,
    message_text: str | None,
) -> dict[str, str]:
    """Update recruitment review status / send selection offer or message with visitor notification."""
    _require_recruitment_staff(staff_user, company)
    if application.company_id != company.id:
        raise PermissionError("Cross-company recruitment update denied.")

    target_status = (new_status or application.status).strip()
    msg = _clean_text(message_text, 2000) or None
    errors: dict[str, str] = {}

    if application.status in CLOSED_RECRUITMENT_STATUSES and target_status != application.status:
        errors["status"] = f"Closed applications ('{application.status}') cannot be reopened."
    elif application.status == RecruitmentApplicationStatus.OFFER_ACCEPTED.value and target_status != application.status:
        errors["status"] = (
            "The candidate already accepted the offer. Complete hiring or keep status unchanged."
        )
    elif target_status != application.status and target_status not in STAFF_REVIEW_STATUS_VALUES:
        errors["status"] = "Choose a valid recruitment review status."
    elif target_status == RecruitmentApplicationStatus.OFFER_SENT.value and target_status != application.status and not msg:
        errors["message"] = "Enter the selection/offer message for the candidate before sending an offer."
    elif (
        target_status == RecruitmentApplicationStatus.OFFER_SENT.value
        and target_status != application.status
        and application.vacancy is not None
        and vacancy_capacity_summary(company.id, application.vacancy)["is_filled"]
    ):
        errors["status"] = "All positions for this vacancy have been filled."

    status_changed = target_status != application.status
    if not status_changed and not msg and not errors:
        errors["message"] = "Change the status or enter a message for the applicant."
    if errors:
        return errors

    now_utc = utcnow()
    old_status = application.status
    application.reviewed_by_staff_id = staff_user.id
    application.reviewed_at = now_utc

    if status_changed:
        application.status = target_status
        if target_status == RecruitmentApplicationStatus.NOT_SELECTED.value:
            application.closed_at = application.closed_at or now_utc
        elif target_status == RecruitmentApplicationStatus.OFFER_SENT.value:
            application.offer_message = msg
            application.offer_sent_at = now_utc
        db.session.add(
            JobApplicationUpdate(
                company_id=company.id,
                application_id=application.id,
                visitor_id=application.visitor_id,
                kind=RecruitmentUpdateKind.STATUS_CHANGED.value,
                from_status=old_status,
                to_status=target_status,
                message=msg,
                actor_audience="staff",
                actor_id=staff_user.id,
                created_at=now_utc,
            )
        )
        notif_title = (
            f"Selection offer: {application.target_title}"
            if target_status == RecruitmentApplicationStatus.OFFER_SENT.value
            else f"Application update: {application.target_title}"
        )
        notif_body = (
            f"Your application {application.reference} at {company.display_name} moved from "
            f"{old_status} to {target_status}."
        )
        if msg:
            notif_body += f" Message: {msg}"
        db.session.add(
            VisitorNotification(
                visitor_id=application.visitor_id,
                company_id=company.id,
                appointment_id=None,
                category="recruitment",
                title=notif_title[:160],
                message=notif_body,
            )
        )
        audit.record(
            "recruitment.application_status_updated",
            actor_audience="staff",
            actor_id=staff_user.id,
            company_id=company.id,
            target_type="job_application",
            target_id=application.id,
            detail={
                "reference": application.reference,
                "from_status": old_status,
                "to_status": target_status,
                "closed": target_status in CLOSED_RECRUITMENT_STATUSES,
            },
        )
    elif msg:
        db.session.add(
            JobApplicationUpdate(
                company_id=company.id,
                application_id=application.id,
                visitor_id=application.visitor_id,
                kind=RecruitmentUpdateKind.MESSAGE.value,
                from_status=application.status,
                to_status=application.status,
                message=msg,
                actor_audience="staff",
                actor_id=staff_user.id,
                created_at=now_utc,
            )
        )
        db.session.add(
            VisitorNotification(
                visitor_id=application.visitor_id,
                company_id=company.id,
                appointment_id=None,
                category="recruitment",
                title=f"Message regarding {application.target_title}"[:160],
                message=f"{company.display_name} ({application.reference}): {msg}",
            )
        )

    if msg:
        audit.record(
            "recruitment.applicant_message_sent",
            actor_audience="staff",
            actor_id=staff_user.id,
            company_id=company.id,
            target_type="job_application",
            target_id=application.id,
            detail={"reference": application.reference},
        )

    db.session.commit()
    return {}


def _create_hired_employee_in_tx(
    company: Company,
    application: JobApplication,
    dept: Department,
    *,
    final_code: str,
    job_title: str | None,
) -> Employee:
    """Create and flush the new active Employee record inside the caller's transaction."""
    emp = Employee(
        company_id=company.id,
        department_id=dept.id,
        job_application_id=application.id,
        full_name=application.applicant_name[:120],
        employee_code=final_code,
        job_title=job_title,
        work_email=application.applicant_email,
        work_phone=application.applicant_phone,
        is_active=True,
    )
    db.session.add(emp)
    db.session.flush()
    return emp


def _complete_hire_in_tx(
    company: Company,
    application: JobApplication,
    dept: Department,
    *,
    from_status: str,
    final_code: str,
    job_title: str | None,
    actor_audience: str,
    actor_id,
    staff_user: StaffUser | None = None,
    note: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[Employee | None, dict[str, str]]:
    """Create Employee first, then close application as Hired in one atomic transaction."""
    ts = now_utc or utcnow()
    if application.vacancy_id is not None:
        locked_vacancy = db.session.scalar(
            select(JobVacancy)
            .where(
                JobVacancy.company_id == company.id,
                JobVacancy.id == application.vacancy_id,
            )
            .with_for_update()
        )
        if locked_vacancy is not None:
            hired_cnt = (
                db.session.scalar(
                    select(func.count(Employee.id))
                    .join(
                        JobApplication,
                        (Employee.company_id == JobApplication.company_id)
                        & (Employee.job_application_id == JobApplication.id),
                    )
                    .where(
                        JobApplication.company_id == company.id,
                        JobApplication.vacancy_id == locked_vacancy.id,
                        JobApplication.status == RecruitmentApplicationStatus.HIRED.value,
                    )
                )
                or 0
            )
            if int(hired_cnt) >= int(locked_vacancy.positions_needed or 1):
                db.session.rollback()
                return None, {"_form": "All positions for this vacancy have been filled."}
    try:
        emp = _create_hired_employee_in_tx(
            company,
            application,
            dept,
            final_code=final_code,
            job_title=job_title,
        )
    except IntegrityError as exc_err:
        db.session.rollback()
        err_msg = str(exc_err.orig).lower() if getattr(exc_err, "orig", None) else ""
        if "uq_employees_company_employee_code" in err_msg:
            return None, {"employee_code": f"Employee ID '{final_code}' is already in use."}
        return None, {"_form": "An employee record already exists for this application."}
    except SQLAlchemyError:
        db.session.rollback()
        return None, {"_form": "Hiring could not be completed. Please try again."}

    application.status = RecruitmentApplicationStatus.HIRED.value
    application.hired_at = ts
    application.hired_department_id = dept.id
    application.closed_at = ts
    if staff_user is not None:
        application.reviewed_by_staff_id = staff_user.id
        application.reviewed_at = ts
    if from_status == RecruitmentApplicationStatus.OFFER_SENT.value:
        application.offer_responded_at = ts

    vacancy_title = application.target_title
    base_msg = f"Hired automatically in {dept.name} (Employee ID: {final_code})." if actor_audience == "visitor" else f"Hiring completed in {dept.name} (Employee ID: {final_code})."
    update_msg = f"{note} {base_msg}" if note else base_msg

    db.session.add(
        JobApplicationUpdate(
            company_id=company.id,
            application_id=application.id,
            visitor_id=application.visitor_id,
            kind=RecruitmentUpdateKind.STATUS_CHANGED.value,
            from_status=from_status,
            to_status=RecruitmentApplicationStatus.HIRED.value,
            message=update_msg,
            actor_audience=actor_audience,
            actor_id=actor_id,
            created_at=ts,
        )
    )
    db.session.add(
        VisitorNotification(
            visitor_id=application.visitor_id,
            company_id=company.id,
            appointment_id=None,
            category="recruitment",
            title=f"Welcome aboard: {company.display_name}"[:160],
            message=(
                f"Your hiring for {vacancy_title} at {company.display_name} "
                f"({dept.name}, Employee ID {final_code}) has been completed."
            ),
        )
    )
    try:
        db.session.flush()
    except IntegrityError as exc_err:
        db.session.rollback()
        err_msg = str(exc_err.orig).lower() if getattr(exc_err, "orig", None) else ""
        if "uq_employees_company_employee_code" in err_msg:
            return None, {"employee_code": f"Employee ID '{final_code}' is already in use."}
        return None, {"_form": "Hiring could not be completed for this application."}
    except SQLAlchemyError:
        db.session.rollback()
        return None, {"_form": "Hiring could not be completed. Please try again."}

    audit.record(
        "employee.created",
        actor_audience=actor_audience,
        actor_id=actor_id,
        company_id=company.id,
        target_type="employee",
        target_id=emp.id,
        detail={"source": "recruitment", "application_id": str(application.id)},
    )
    audit.record(
        "recruitment.candidate_hired",
        actor_audience=actor_audience,
        actor_id=actor_id,
        company_id=company.id,
        target_type="job_application",
        target_id=application.id,
        detail={
            "reference": application.reference,
            "employee_id": str(emp.id),
            "employee_code": emp.employee_code,
            "department_id": str(dept.id),
        },
    )
    if actor_audience == "visitor":
        audit.record(
            "recruitment.offer_accepted",
            actor_audience="visitor",
            actor_id=actor_id,
            company_id=company.id,
            target_type="job_application",
            target_id=application.id,
            detail={
                "reference": application.reference,
                "applicant_name": application.applicant_name,
                "vacancy_title": vacancy_title,
                "department_id": str(dept.id),
                "department_name": dept.name,
                "decision": "accepted_hired",
                "employee_id": str(emp.id),
                "employee_code": emp.employee_code,
            },
        )
    db.session.commit()
    return emp, {}


def respond_to_offer(
    visitor: Visitor,
    application_id,
    decision: str | None,
    *,
    note: str | None = None,
) -> tuple[bool, str]:
    """Candidate accepts (auto-hiring atomically) or rejects their 'Offer sent' application."""
    clean_decision = (decision or "").strip().lower()
    if clean_decision not in ("accept", "decline", "reject"):
        return False, "Choose Accept offer or Reject offer."
    is_accept = clean_decision == "accept"
    clean_note = _clean_text(note, 500) or None

    with visitor_context(visitor.id):
        existing = db.session.scalar(
            select(JobApplication).where(
                JobApplication.id == application_id,
                JobApplication.visitor_id == visitor.id,
            )
        )
        if existing is None:
            return False, "Application not found."
        if existing.status != RecruitmentApplicationStatus.OFFER_SENT.value:
            return False, f"Offer response is not available while status is {existing.status}."

        company_id = existing.company_id
        with tenant_context(company_id):
            application = db.session.scalar(
                select(JobApplication)
                .where(
                    JobApplication.id == application_id,
                    JobApplication.visitor_id == visitor.id,
                    JobApplication.company_id == company_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if application is None:
                return False, "Application not found."
            if application.status != RecruitmentApplicationStatus.OFFER_SENT.value:
                return False, f"Offer response is not available while status is {application.status}."

            company = db.session.get(Company, company_id)
            if company is None or company.status != CompanyStatus.ACTIVE.value:
                db.session.rollback()
                return False, "This company is not currently active."

            vacancy = (
                db.session.get(JobVacancy, application.vacancy_id)
                if application.vacancy_id is not None
                else None
            )
            now_utc = utcnow()

            if not is_accept:
                dept_name = "General"
                dept_id_str = None
                if vacancy is not None and vacancy.department_id is not None:
                    v_dept = db.session.scalar(
                        select(Department).where(
                            Department.company_id == company.id,
                            Department.id == vacancy.department_id,
                        )
                    )
                    if v_dept is not None:
                        dept_name = v_dept.name
                        dept_id_str = str(v_dept.id)

                application.status = RecruitmentApplicationStatus.OFFER_DECLINED.value
                application.offer_responded_at = now_utc
                application.closed_at = now_utc
                db.session.add(
                    JobApplicationUpdate(
                        company_id=application.company_id,
                        application_id=application.id,
                        visitor_id=visitor.id,
                        kind=RecruitmentUpdateKind.STATUS_CHANGED.value,
                        from_status=RecruitmentApplicationStatus.OFFER_SENT.value,
                        to_status=RecruitmentApplicationStatus.OFFER_DECLINED.value,
                        message=clean_note or "Candidate rejected the offer.",
                        actor_audience="visitor",
                        actor_id=visitor.id,
                        created_at=now_utc,
                    )
                )
                audit.record(
                    "recruitment.offer_declined",
                    actor_audience="visitor",
                    actor_id=visitor.id,
                    company_id=application.company_id,
                    target_type="job_application",
                    target_id=application.id,
                    detail={
                        "reference": application.reference,
                        "applicant_name": application.applicant_name,
                        "vacancy_title": vacancy.title if vacancy is not None else "General interest CV",
                        "department_id": dept_id_str,
                        "department_name": dept_name,
                        "decision": "declined",
                    },
                )
                db.session.commit()
                return True, "You rejected the offer."

            # Accept offer -> automatic atomic hiring in ONE transaction
            existing_emp = db.session.scalar(
                select(Employee).where(
                    Employee.company_id == company.id,
                    Employee.job_application_id == application.id,
                )
            )
            if existing_emp is not None:
                db.session.rollback()
                return False, "An employee record already exists for this application."

            dept = None
            if vacancy is not None and vacancy.department_id is not None:
                dept = db.session.scalar(
                    select(Department).where(
                        Department.company_id == company.id,
                        Department.id == vacancy.department_id,
                        Department.is_active.is_(True),
                    )
                )
                if dept is None:
                    db.session.rollback()
                    return False, "Hiring could not be completed because the vacancy department is inactive."
            else:
                dept = db.session.scalar(
                    select(Department)
                    .where(
                        Department.company_id == company.id,
                        Department.is_active.is_(True),
                    )
                    .order_by(func.lower(Department.name), Department.id)
                    .limit(1)
                )
                if dept is None:
                    db.session.rollback()
                    return False, "Hiring could not be completed because no active department is available."

            final_code = _generate_unique_employee_code(company.id)
            clean_title = vacancy.title[:120] if vacancy is not None else None
            emp, hire_errors = _complete_hire_in_tx(
                company,
                application,
                dept,
                from_status=RecruitmentApplicationStatus.OFFER_SENT.value,
                final_code=final_code,
                job_title=clean_title,
                actor_audience="visitor",
                actor_id=visitor.id,
                note=clean_note,
                now_utc=now_utc,
            )
            if emp is None or hire_errors:
                return False, next(iter(hire_errors.values()), "Hiring could not be completed.")
            return (
                True,
                f"Offer accepted. You are now hired in {dept.name} (Employee ID: {emp.employee_code}).",
            )


def list_offer_decision_notices(company_id, *, limit: int = 10) -> list[dict]:
    """Return company-scoped recruitment offer acceptance/rejection notices for staff dashboards."""
    rows = db.session.scalars(
        select(AuditLog)
        .where(
            AuditLog.company_id == company_id,
            AuditLog.action.in_(("recruitment.offer_accepted", "recruitment.offer_declined")),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
    ).all()
    notices: list[dict] = []
    for row in rows:
        detail = row.detail or {}
        is_accepted = row.action == "recruitment.offer_accepted"
        notices.append(
            {
                "id": row.id,
                "application_id": parse_uuid(row.target_id),
                "created_at": row.created_at,
                "action": row.action,
                "applicant_name": detail.get("applicant_name") or "Candidate",
                "vacancy_title": detail.get("vacancy_title") or "Recruitment application",
                "department_name": detail.get("department_name") or "General",
                "reference": detail.get("reference") or "—",
                "decision": detail.get("decision") or ("accepted_hired" if is_accepted else "declined"),
                "decision_label": "Accepted · Hired" if is_accepted else "Offer rejected",
                "is_accepted": is_accepted,
                "employee_code": detail.get("employee_code"),
            }
        )
    return notices


def _generate_unique_employee_code(company_id) -> str:
    for _ in range(12):
        candidate = f"EMP-{secrets.token_hex(3).upper()}"
        exists = db.session.scalar(
            select(Employee.id).where(
                Employee.company_id == company_id,
                func.lower(Employee.employee_code) == candidate.lower(),
            )
        )
        if exists is None:
            return candidate
    return f"EMP-{secrets.token_hex(5).upper()}"


def complete_hiring(
    company: Company,
    staff_user: StaffUser,
    application_id,
    *,
    department_id=None,
    employee_code: str | None = None,
    job_title: str | None = None,
) -> tuple[Employee | None, dict[str, str]]:
    """Fallback manual hiring handler; normal offers now auto-hire when accepted."""
    if (
        staff_user is None
        or staff_user.company_id != company.id
        or staff_user.role != "company_admin"
        or company.status != CompanyStatus.ACTIVE.value
    ):
        raise PermissionError("Only an active Company Admin can complete hiring.")

    with tenant_context(company.id):
        application = db.session.scalar(
            select(JobApplication)
            .where(
                JobApplication.id == application_id,
                JobApplication.company_id == company.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if application is None:
            return None, {"_form": "Application not found."}
        if application.status == RecruitmentApplicationStatus.HIRED.value:
            return None, {"_form": "This candidate has already been hired."}
        if application.status != RecruitmentApplicationStatus.OFFER_ACCEPTED.value:
            return None, {
                "_form": "Hiring can only be completed after the candidate has accepted the offer."
            }

        existing_emp = db.session.scalar(
            select(Employee).where(
                Employee.company_id == company.id,
                Employee.job_application_id == application.id,
            )
        )
        if existing_emp is not None:
            return None, {"_form": "An employee record already exists for this application."}

        errors: dict[str, str] = {}
        assigned_dept_id = application.vacancy.department_id if application.vacancy else None
        posted_dept_id = parse_uuid(department_id)
        if assigned_dept_id is not None:
            if posted_dept_id is not None and posted_dept_id != assigned_dept_id:
                errors["department_id"] = "Hiring department must match the vacancy department."
            target_dept_id = assigned_dept_id
        else:
            target_dept_id = posted_dept_id
        dept = None
        if target_dept_id is None:
            errors["department_id"] = "Select an active department for the new employee."
        else:
            dept = db.session.scalar(
                select(Department).where(
                    Department.company_id == company.id,
                    Department.id == target_dept_id,
                    Department.is_active.is_(True),
                )
            )
            if dept is None:
                errors["department_id"] = "Select an active department belonging to this company."

        raw_code = _clean_line(employee_code, 50)
        if raw_code:
            code_exists = db.session.scalar(
                select(Employee.id).where(
                    Employee.company_id == company.id,
                    func.lower(Employee.employee_code) == raw_code.lower(),
                )
            )
            if code_exists is not None:
                errors["employee_code"] = f"Employee ID '{raw_code}' is already in use."
            final_code = raw_code
        else:
            final_code = _generate_unique_employee_code(company.id)

        default_title = (
            application.vacancy.title if application.vacancy is not None else None
        )
        clean_title = _clean_line(job_title, 120) or (default_title[:120] if default_title else None)

        if errors or dept is None:
            return None, errors

        return _complete_hire_in_tx(
            company,
            application,
            dept,
            from_status=RecruitmentApplicationStatus.OFFER_ACCEPTED.value,
            final_code=final_code,
            job_title=clean_title,
            actor_audience="staff",
            actor_id=staff_user.id,
            staff_user=staff_user,
        )


def authorize_cv_download(
    company: Company,
    staff_user: StaffUser,
    application_id,
) -> tuple[JobApplication, JobApplicationFile, Path] | tuple[None, None, None]:
    """Verify staff permission, ownership, unpurged state, and file existence; audit download."""
    _require_recruitment_staff(staff_user, company)
    application = db.session.scalar(
        select(JobApplication)
        .options(joinedload(JobApplication.cv_file))
        .where(
            JobApplication.id == application_id,
            JobApplication.company_id == company.id,
        )
    )
    if application is None or application.cv_file is None:
        return None, None, None
    cv_file = application.cv_file
    if cv_file.company_id != company.id or cv_file.application_id != application.id:
        return None, None, None
    if cv_file.is_purged or cv_file.purged_at is not None:
        return application, cv_file, None
    path = resolve_cv_file(cv_file)
    if path is None:
        return application, cv_file, None

    audit.record(
        "recruitment.cv_downloaded",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="job_application_file",
        target_id=cv_file.id,
        detail={"reference": application.reference},
    )
    db.session.commit()
    return application, cv_file, path


def purge_expired_cvs(*, now_utc: datetime | None = None) -> int:
    """Purge expired CVs only after their physical files are deleted."""
    now = now_utc or utcnow()
    cutoff = now - timedelta(days=CV_RETENTION_DAYS)
    purged_total = 0
    companies = list(db.session.scalars(select(Company)).all())

    for company in companies:
        with tenant_context(company.id):
            rows = db.session.execute(
                select(JobApplicationFile, JobApplication.reference)
                .join(
                    JobApplication,
                    (JobApplication.id == JobApplicationFile.application_id)
                    & (JobApplication.company_id == JobApplicationFile.company_id),
                )
                .where(
                    JobApplicationFile.company_id == company.id,
                    JobApplicationFile.is_purged.is_(False),
                    JobApplication.status.in_(CLOSED_RECRUITMENT_STATUSES),
                    JobApplication.closed_at.is_not(None),
                    JobApplication.closed_at <= cutoff,
                )
                .with_for_update(skip_locked=True)
            ).all()

            changed = 0

            for cv_file, app_ref in rows:
                stored_name = cv_file.stored_name

                if not stored_name or "/" in stored_name or "\\\\" in stored_name or ".." in stored_name:
                    continue

                try:
                    root = cv_upload_root(create=False).resolve()
                    if not root.is_dir():
                        continue
                    candidate = (root / stored_name).resolve()

                    if not candidate.is_relative_to(root):
                        continue

                    if candidate.is_file():
                        candidate.unlink()

                    if candidate.exists():
                        continue

                except OSError:
                    continue

                cv_file.is_purged = True
                cv_file.purged_at = now
                cv_file.purge_reason = (
                    f"{CV_RETENTION_DAYS}-day post-closure retention expiry"
                )
                audit.record(
                    "recruitment.cv_purged",
                    actor_audience="system",
                    company_id=company.id,
                    target_type="job_application_file",
                    target_id=cv_file.id,
                    detail={
                        "application_reference": app_ref,
                        "retention_days": CV_RETENTION_DAYS,
                    },
                )
                changed += 1

            if changed:
                db.session.commit()
                purged_total += changed

    return purged_total


def company_overview_counts(company_id) -> dict:
    """Return real DB counts for published/draft vacancies and application pipeline stages for one company."""
    vac_published = (
        db.session.scalar(
            select(func.count(JobVacancy.id)).where(
                JobVacancy.company_id == company_id,
                JobVacancy.status == VacancyStatus.PUBLISHED.value,
            )
        )
        or 0
    )
    vac_draft = (
        db.session.scalar(
            select(func.count(JobVacancy.id)).where(
                JobVacancy.company_id == company_id,
                JobVacancy.status == VacancyStatus.DRAFT.value,
            )
        )
        or 0
    )
    rows = db.session.execute(
        select(JobApplication.status, func.count(JobApplication.id))
        .where(JobApplication.company_id == company_id)
        .group_by(JobApplication.status)
    ).all()
    by_status = {status: int(cnt) for status, cnt in rows}
    return {
        "vac_published": int(vac_published),
        "vac_draft": int(vac_draft),
        "app_total": sum(by_status.values()),
        "stage_counts": {
            "Received": by_status.get(RecruitmentApplicationStatus.RECEIVED.value, 0),
            "In review": by_status.get(RecruitmentApplicationStatus.IN_REVIEW.value, 0),
            "Shortlisted": by_status.get(RecruitmentApplicationStatus.SHORTLISTED.value, 0),
            "Offer sent": by_status.get(RecruitmentApplicationStatus.OFFER_SENT.value, 0),
            "Hired": by_status.get(RecruitmentApplicationStatus.HIRED.value, 0),
            "Not selected": by_status.get(RecruitmentApplicationStatus.NOT_SELECTED.value, 0),
            "Offer declined": by_status.get(RecruitmentApplicationStatus.OFFER_DECLINED.value, 0),
        },
    }
