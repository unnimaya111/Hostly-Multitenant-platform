"""Stage 7A recruitment service: vacancies, applications, private CV validation/storage, messages, and retention."""
import hashlib
import io
import secrets
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from flask import current_app
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models.accounts import AccountStatus, StaffUser, Visitor
from app.models.appointments import VisitorNotification
from app.models.base import utcnow
from app.models.company import ApplicationStatus, Company, CompanyApplication, CompanyStatus
from app.models.directory import Department
from app.models.recruitment import (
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
ACTIVE_APPLICATION_STATUS_SET = {
    RecruitmentApplicationStatus.RECEIVED.value,
    RecruitmentApplicationStatus.IN_REVIEW.value,
    RecruitmentApplicationStatus.SHORTLISTED.value,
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


def cv_upload_root() -> Path:
    """Private directory `<upload_root>/cvs` kept strictly outside `static/`."""
    base = onboarding.upload_root()
    static_root = Path(current_app.static_folder).resolve()
    cvs_root = (base / "cvs").resolve()
    if cvs_root == static_root or static_root in cvs_root.parents:
        raise RuntimeError("CV upload directory must never reside inside static/.")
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
    dest = cv_upload_root() / stored_name
    dest.write_bytes(data)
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
        root = cv_upload_root()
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
    root = cv_upload_root()
    candidate = (root / name).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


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
            for v in rows:
                items.append(
                    {
                        "id": v.id,
                        "title": v.title,
                        "company_name": company.display_name,
                        "company_slug": company.slug,
                        "department_name": v.department.name if v.department else None,
                        "location": v.location,
                        "employment_type": v.employment_type,
                        "published_at": v.published_at or v.created_at,
                    }
                )
                if len(items) >= limit:
                    return items
    return items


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


def visitor_has_active_vacancy_application(company_id, vacancy_id, visitor_id) -> JobApplication | None:
    with tenant_context(company_id), visitor_context(visitor_id):
        return db.session.scalar(
            select(JobApplication).where(
                JobApplication.company_id == company_id,
                JobApplication.vacancy_id == vacancy_id,
                JobApplication.visitor_id == visitor_id,
                JobApplication.status != RecruitmentApplicationStatus.NOT_SELECTED.value,
            )
        )


def visitor_has_active_general_submission(company_id, visitor_id) -> JobApplication | None:
    with tenant_context(company_id), visitor_context(visitor_id):
        return db.session.scalar(
            select(JobApplication).where(
                JobApplication.company_id == company_id,
                JobApplication.visitor_id == visitor_id,
                JobApplication.is_general_interest.is_(True),
                JobApplication.status != RecruitmentApplicationStatus.NOT_SELECTED.value,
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

    if visitor_has_active_vacancy_application(company.id, vacancy.id, visitor.id) is not None:
        errors["_form"] = (
            "You already have an active application for this vacancy. "
            "You can submit a new application only if a previous one is closed as Not selected."
        )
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
            "_form": "You already have an active application for this vacancy."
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
            "You can submit another only after the current one is closed as Not selected."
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
        return list(
            db.session.scalars(
                select(JobApplication)
                .options(
                    joinedload(JobApplication.company),
                    joinedload(JobApplication.vacancy),
                    joinedload(JobApplication.cv_file),
                )
                .where(JobApplication.visitor_id == visitor_id)
                .order_by(JobApplication.created_at.desc())
            ).all()
        )


def get_visitor_application(visitor_id, application_id) -> JobApplication | None:
    with visitor_context(visitor_id):
        return db.session.scalars(
            select(JobApplication)
            .options(
                joinedload(JobApplication.company),
                joinedload(JobApplication.vacancy),
                joinedload(JobApplication.cv_file),
                joinedload(JobApplication.updates),
            )
            .where(
                JobApplication.id == application_id,
                JobApplication.visitor_id == visitor_id,
            )
        ).unique().one_or_none()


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

    old_status = vacancy.status
    now_utc = utcnow()
    vacancy.department_id = cleaned["department_id"]
    vacancy.title = cleaned["title"]
    vacancy.location = cleaned["location"]
    vacancy.employment_type = cleaned["employment_type"]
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
            joinedload(JobApplication.vacancy),
            joinedload(JobApplication.cv_file),
            joinedload(JobApplication.updates),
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
    """Update recruitment status and/or send an applicant message with visitor notification."""
    _require_recruitment_staff(staff_user, company)
    if application.company_id != company.id:
        raise PermissionError("Cross-company recruitment update denied.")

    target_status = (new_status or application.status).strip()
    msg = _clean_text(message_text, 2000) or None
    errors: dict[str, str] = {}

    if target_status not in APPLICATION_STATUS_VALUES:
        errors["status"] = "Choose a valid application status."
    elif (
        application.status == RecruitmentApplicationStatus.NOT_SELECTED.value
        and target_status != RecruitmentApplicationStatus.NOT_SELECTED.value
    ):
        errors["status"] = "Closed applications ('Not selected') cannot be reopened."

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
        notif_title = f"Application update: {application.target_title}"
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
                "closed": target_status == RecruitmentApplicationStatus.NOT_SELECTED.value,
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
                    JobApplication.status == RecruitmentApplicationStatus.NOT_SELECTED.value,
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
                    root = cv_upload_root().resolve()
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
