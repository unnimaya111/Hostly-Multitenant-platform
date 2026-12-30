"""Company onboarding, document uploads, platform review, and one-time information responses."""
import errno
import hashlib
import hmac
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path

from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.accounts import AccountStatus, StaffRole, StaffUser, TokenPurpose
from app.models.base import utcnow
from app.models.company import (
    ApplicationDocument,
    ApplicationResponseToken,
    ApplicationReview,
    ApplicationStatus,
    Company,
    CompanyApplication,
    CompanyStatus,
    ReviewAction,
)
from app.security.auth import (
    INFO_RESPONSE_EXPIRY_HOURS,
    INVITE_EXPIRY_HOURS,
    hash_password,
    hash_token,
    password_problem,
    revoke_company_staff_sessions,
    unusable_password_hash,
)
from app.security.tenancy import platform_context, tenant_context
from app.services import audit, locations, scheduling
from app.services.directory import (
    CONTROL_CHARS,
    EMAIL_PATTERN,
    PHONE_PATTERN,
    PREDEFINED_DEPARTMENTS,
    clean_onboarding_departments,
)
from app.services.staff_accounts import issue_staff_token

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
COMPANY_TYPE_OPTIONS = (
    ("", "Choose…"),
    ("Private limited", "Private limited"),
    ("Public limited", "Public limited"),
    ("LLP", "LLP"),
    ("Partnership", "Partnership"),
    ("Sole proprietorship", "Sole proprietorship"),
    ("Non-profit", "Non-profit"),
    ("Government / Public sector", "Government / Public sector"),
    ("Other", "Other"),
)
INDUSTRY_OPTIONS = (
    ("", "Choose…"),
    ("Software & Technology", "Software & Technology"),
    ("Healthcare", "Healthcare"),
    ("Education", "Education"),
    ("Financial services", "Financial services"),
    ("Manufacturing", "Manufacturing"),
    ("Retail & Hospitality", "Retail & Hospitality"),
    ("Professional services", "Professional services"),
    ("Other", "Other"),
)
ACTIVE_APPLICATION_STATES = {
    ApplicationStatus.PENDING.value,
    ApplicationStatus.UNDER_REVIEW.value,
    ApplicationStatus.INFORMATION_REQUESTED.value,
}

# Permitted registration uploads verified by magic bytes only.
def _has_prefix(prefix: bytes):
    return lambda data: data.startswith(prefix)


def _is_webp(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


ALLOWED_DOCUMENT_FORMATS = {
    ".pdf": ("application/pdf", _has_prefix(b"%PDF-")),
    ".jpg": ("image/jpeg", _has_prefix(b"\xff\xd8\xff")),
    ".jpeg": ("image/jpeg", _has_prefix(b"\xff\xd8\xff")),
    ".png": ("image/png", _has_prefix(b"\x89PNG\r\n\x1a\n")),
}
ALLOWED_IMAGE_FORMATS = {
    ".png": ("image/png", _has_prefix(b"\x89PNG\r\n\x1a\n")),
    ".jpg": ("image/jpeg", _has_prefix(b"\xff\xd8\xff")),
    ".jpeg": ("image/jpeg", _has_prefix(b"\xff\xd8\xff")),
    ".webp": ("image/webp", _is_webp),
}
ALLOWED_UPLOAD_FORMATS = ALLOWED_DOCUMENT_FORMATS


def _is_vercel_readonly_target(root: Path, resolved: Path) -> bool:
    """Return True when targeting Vercel's read-only deployment bundle or unconfigured instance path."""
    if os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"):
        configured = (current_app.config.get("UPLOAD_FOLDER") or "").strip()
        if not configured:
            return True
    for candidate in (root, resolved):
        posix = candidate.as_posix()
        if posix == "/var/task" or posix.startswith("/var/task/") or "/var/task/" in posix:
            return True
    return False


def upload_root(*, create: bool = False) -> Path:
    configured = current_app.config.get("UPLOAD_FOLDER")
    root = Path(configured) if configured else Path(current_app.instance_path) / "uploads"
    static_root = Path(current_app.static_folder).resolve()
    resolved = root.resolve()
    if resolved == static_root or static_root in resolved.parents:
        raise RuntimeError("Upload directory must never reside inside static/.")
    if create:
        if _is_vercel_readonly_target(root, resolved):
            raise OSError(
                errno.EROFS,
                "Upload storage directory cannot be created inside Vercel's read-only filesystem.",
                str(resolved),
            )
        resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def validate_and_store_upload(
    file_storage,
    *,
    kind: str = "document",
    required: bool = True,
    field_label: str = "Supporting document",
) -> tuple[dict | None, str | None]:
    """Validate extension + magic bytes + per-file size, then store with a random name outside static/."""
    has_file = file_storage is not None and bool((file_storage.filename or "").strip())
    if not has_file:
        if required:
            return None, f"{field_label} is required."
        return None, None

    if kind == "image":
        formats = ALLOWED_IMAGE_FORMATS
        max_bytes = int(current_app.config.get("MAX_IMAGE_BYTES") or (2 * 1024 * 1024))
        format_label = "PNG, JPEG, or WebP"
        limit_label = "2 MB"
    else:
        formats = ALLOWED_DOCUMENT_FORMATS
        max_bytes = int(current_app.config.get("MAX_DOCUMENT_BYTES") or (10 * 1024 * 1024))
        format_label = "PDF, JPEG, or PNG"
        limit_label = "10 MB"

    original = Path(file_storage.filename).name.strip()[:255]
    ext = Path(original).suffix.lower()
    spec = formats.get(ext)
    if spec is None:
        return None, f"Only {format_label} files are permitted."

    stream = file_storage.stream
    stream.seek(0)
    data = stream.read(max_bytes + 1)
    if not data:
        return None, "Uploaded file is empty."
    if len(data) > max_bytes:
        return None, f"File exceeds the {limit_label} upload limit."

    canonical_mime, signature_ok = spec
    if not signature_ok(data):
        return None, f"File contents do not match the selected {format_label} format."

    stored_name = f"{secrets.token_hex(24)}{ext}"
    digest = hashlib.sha256(data).hexdigest()
    try:
        dest = upload_root(create=True) / stored_name
        dest.write_bytes(data)
    except OSError:
        return None, "File uploads are unavailable because storage is read-only or not writable."
    return {
        "original_filename": original,
        "stored_name": stored_name,
        "content_type": canonical_mime,
        "size_bytes": len(data),
        "sha256": digest,
    }, None


def remove_upload_file(stored_name: str | None) -> None:
    if not stored_name or "/" in stored_name or "\\" in stored_name or ".." in stored_name:
        return
    try:
        root = upload_root(create=False)
        if not root.is_dir():
            return
        path = (root / stored_name).resolve()
        if path.is_relative_to(root) and path.is_file():
            path.unlink()
    except OSError:
        pass


def resolve_stored_file(stored_name: str | None) -> Path | None:
    if not stored_name or "/" in stored_name or "\\" in stored_name or ".." in stored_name:
        return None
    try:
        root = upload_root(create=False)
        if not root.is_dir():
            return None
        candidate = (root / stored_name).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
        return candidate
    except OSError:
        return None


def resolve_document_file(doc: ApplicationDocument) -> Path | None:
    return resolve_stored_file(doc.stored_name)


def _latest_message(application: CompanyApplication, action: ReviewAction) -> str | None:
    review = db.session.execute(
        select(ApplicationReview)
        .where(
            ApplicationReview.application_id == application.id,
            ApplicationReview.action == action.value,
        )
        .order_by(ApplicationReview.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    return review.message if review else None


def status_summary(company: Company) -> dict | None:
    """What the company's login page should tell a visitor. None means sign-in is open."""
    if company.status == CompanyStatus.ACTIVE.value:
        return None
    if company.status == CompanyStatus.SUSPENDED.value:
        return {
            "tone": "error",
            "title": "This company is suspended",
            "message": "Sign-in is paused. Contact the Hostly platform team for details.",
        }
    if company.status == CompanyStatus.CANCELLED.value:
        return {
            "tone": "error",
            "title": "This company account is closed",
            "message": "Sign-in is no longer available.",
        }
    application = company.application
    if application is None:
        return {"tone": "info", "title": "Not active yet", "message": "This company has not been approved."}
    status = application.status
    reference = application.reference
    if status == ApplicationStatus.REJECTED.value:
        return {
            "tone": "error",
            "title": "This application was not approved",
            "message": (
                f"Application {reference}. Operational workspace access is blocked; "
                "the initial Company Admin may sign in above to view rejection details. "
                "The reason from the reviewer:"
            ),
            "reason": _latest_message(application, ReviewAction.REJECTED),
        }
    if status == ApplicationStatus.INFORMATION_REQUESTED.value:
        return {
            "tone": "info",
            "title": "More information is needed",
            "message": f"Application {reference}. The reviewer asked for:",
            "reason": _latest_message(application, ReviewAction.INFORMATION_REQUESTED),
        }
    if status == ApplicationStatus.CANCELLED.value:
        return {"tone": "error", "title": "This application was cancelled", "message": f"Application {reference}."}
    label = "is being reviewed" if status == ApplicationStatus.UNDER_REVIEW.value else "is waiting for review"
    return {
        "tone": "info",
        "title": "Your application " + label,
        "message": f"Application {reference}. Sign-in opens once the platform team approves it.",
    }


def _clean_single(form, name: str, label: str, maximum: int, errors: dict, *, required: bool = False) -> str | None:
    raw = form.get(name, "") or ""
    if CONTROL_CHARS.search(raw.replace("\t", " ").replace("\r", " ").replace("\n", " ")):
        errors[name] = f"{label} contains characters that are not allowed."
        return None
    value = " ".join(raw.split())
    if not value:
        if required:
            errors[name] = f"{label} is required."
        return None
    if len(value) > maximum:
        errors[name] = f"{label} must be at most {maximum} characters."
        return None
    return value


def _clean_multi(form, name: str, label: str, maximum: int, errors: dict, *, required: bool = False) -> str | None:
    raw = (form.get(name, "") or "").strip()
    if CONTROL_CHARS.search(raw.replace("\t", " ").replace("\r", " ").replace("\n", " ")):
        errors[name] = f"{label} contains characters that are not allowed."
        return None
    if not raw:
        if required:
            errors[name] = f"{label} is required."
        return None
    if len(raw) > maximum:
        errors[name] = f"{label} must be at most {maximum} characters."
        return None
    return raw


def _unique_reference() -> str:
    return f"HST-{secrets.token_hex(4).upper()}"


def register_initial_company(form) -> tuple[dict | None, dict[str, str]]:
    """Step 1 initial registration: company name, company code, admin email, password only."""
    errors: dict[str, str] = {}
    company_name = _clean_single(form, "company_name", "Company name", 200, errors, required=True)
    company_code = (form.get("company_code", "") or "").strip().lower()
    if not company_code:
        errors["company_code"] = "Company code is required."
    elif not SLUG_PATTERN.match(company_code):
        errors["company_code"] = (
            "Use 3 to 63 lowercase letters, numbers, or hyphens (cannot start or end with a hyphen)."
        )

    admin_email = (
        _clean_single(form, "admin_email", "Company Admin Email Address", 254, errors, required=True)
        or ""
    ).lower()
    if admin_email and not EMAIL_PATTERN.match(admin_email):
        errors["admin_email"] = "Enter a valid email address."

    password = form.get("password", "") or ""
    confirm_password = form.get("confirm_password", "") or ""
    pw_problem = password_problem(password, admin_email)
    if pw_problem:
        errors["password"] = pw_problem
    if not confirm_password:
        errors["confirm_password"] = "Please confirm your password."
    elif password != confirm_password:
        errors["confirm_password"] = "Passwords do not match."

    if company_code and "company_code" not in errors:
        existing_slug = db.session.execute(
            select(Company.id).where(Company.slug == company_code)
        ).scalar_one_or_none()
        if existing_slug is not None:
            errors["company_code"] = "This company code is already taken."

    if errors:
        return None, errors

    browser_tz = (form.get("browser_timezone") or "").strip()
    initial_tz = (
        browser_tz
        if browser_tz and scheduling.is_valid_selectable_timezone(browser_tz)
        else "UTC"
    )

    try:
        company = Company(
            slug=company_code,
            legal_name=company_name,
            display_name=company_name,
            status=CompanyStatus.INACTIVE.value,
            timezone=initial_tz,
        )
        db.session.add(company)
        db.session.flush()

        with tenant_context(company.id):
            admin = StaffUser(
                company_id=company.id,
                email=admin_email,
                full_name=company_name[:120],
                password_hash=hash_password(password),
                role=StaffRole.COMPANY_ADMIN.value,
                status=AccountStatus.ACTIVE.value,
            )
            db.session.add(admin)
            db.session.flush()
            audit.record(
                "company.initial_registered",
                actor_audience="public",
                company_id=company.id,
                target_type="company",
                target_id=company.id,
                detail={"slug": company.slug},
            )
            result = {
                "company_id": company.id,
                "slug": company.slug,
                "display_name": company.display_name,
                "admin_email": admin.email,
            }
            db.session.commit()
            return result, {}
    except IntegrityError:
        db.session.rollback()
        return None, {"company_code": "This company code is already taken."}


def submit_detailed_application(
    company: Company,
    admin_user: StaffUser,
    form,
    file_storage,
    logo_file=None,
    cover_file=None,
) -> tuple[dict | None, dict[str, str]]:
    """Step 3 complete registration for an existing inactive company -> Submit for Approval."""
    if company.status != CompanyStatus.INACTIVE.value:
        return None, {"_form": "Registration is only available while the company is awaiting approval."}
    existing_app = db.session.execute(
        select(CompanyApplication).where(CompanyApplication.company_id == company.id)
    ).scalar_one_or_none()
    if existing_app is not None:
        return None, {"_form": "An application has already been submitted for this company."}

    errors: dict[str, str] = {}
    legal_name = _clean_single(form, "legal_name", "Legal name", 200, errors, required=True)
    display_name = _clean_single(form, "display_name", "Display name", 200, errors, required=True)
    company_type = _clean_single(form, "company_type", "Company type", 60, errors, required=True)
    industry = _clean_single(form, "industry", "Industry", 80, errors, required=True)
    description = _clean_multi(form, "description", "Description", 1000, errors)
    website = _clean_single(form, "website", "Website", 255, errors)
    if website and not website.startswith(("https://", "http://")):
        errors["website"] = "Website must start with https:// or http://."

    business_phone = _clean_single(form, "business_phone", "Business phone", 30, errors)
    if business_phone and not PHONE_PATTERN.match(business_phone):
        errors["business_phone"] = "Enter a valid phone number."

    loc_tuple, loc_errors = locations.validate_location(
        form.get("country"),
        form.get("state_region"),
        form.get("city"),
    )
    errors.update(loc_errors)
    country = loc_tuple[0] if loc_tuple else ""
    state_region = loc_tuple[1] if loc_tuple else None
    city = loc_tuple[2] if loc_tuple else ""
    address = _clean_multi(form, "address", "Street address", 500, errors, required=True)

    # First-stage Company Admin email serves as the representative and primary business contact email.
    admin_email = (admin_user.email or "").strip().lower()
    if not admin_email or not EMAIL_PATTERN.match(admin_email):
        errors["_form"] = "Valid administrator email from the first registration stage is required."
    business_email = admin_email
    rep_email = admin_email
    rep_name = (admin_user.full_name or company.display_name or "Company Admin")[:120]
    rep_designation = "Company Admin"
    rep_phone = None

    has_dynamic_staffing = bool(
        hasattr(form, "getlist")
        and (
            form.getlist("staff_dept")
            or form.getlist("custom_departments")
            or (form.get("custom_dept_input") or "").strip()
        )
    )
    department_staffing_json: str | None = None
    if has_dynamic_staffing:
        combined_depts, _, _, _, dept_errors = clean_onboarding_departments(form)
        if dept_errors:
            errors.update(dept_errors)
            proposed_departments = ""
        else:
            proposed_departments = ", ".join(combined_depts)
        staffing_needs = _clean_multi(form, "staffing_needs", "Vacancies or staffing needs", 1000, errors)
    else:
        selected_depts = form.getlist("departments") if hasattr(form, "getlist") else []
        allowed_set = set(PREDEFINED_DEPARTMENTS)
        if not selected_depts:
            errors["departments"] = "Select at least one planned department."
        elif any(d not in allowed_set for d in selected_depts):
            errors["departments"] = "Only predefined department options are allowed."
        ordered_depts = [d for d in PREDEFINED_DEPARTMENTS if d in set(selected_depts)]
        proposed_departments = ", ".join(ordered_depts)
        staffing_needs = _clean_multi(
            form, "staffing_needs", "Vacancies or staffing needs", 1000, errors
        )

    raw_count = (form.get("employee_count", "") or "").strip()
    employee_count = None
    if not raw_count:
        errors["employee_count"] = "Employee count is required."
    else:
        try:
            employee_count = int(raw_count)
            if employee_count < 1 or employee_count > 1000000:
                errors["employee_count"] = "Enter a whole number of at least 1."
        except ValueError:
            errors["employee_count"] = "Enter a valid whole number."

    if errors:
        return None, errors

    stored_files: list[str] = []

    def _cleanup_stored():
        for stored_name in stored_files:
            remove_upload_file(stored_name)

    upload_meta, upload_err = validate_and_store_upload(
        file_storage, kind="document", required=True, field_label="Supporting document"
    )
    if upload_err or upload_meta is None:
        errors["document"] = upload_err or "Supporting document is invalid."
        return None, errors
    stored_files.append(upload_meta["stored_name"])

    logo_meta, logo_err = validate_and_store_upload(
        logo_file, kind="image", required=False, field_label="Company logo"
    )
    if logo_err:
        _cleanup_stored()
        errors["logo"] = logo_err
        return None, errors
    if logo_meta is not None:
        stored_files.append(logo_meta["stored_name"])

    cover_meta, cover_err = validate_and_store_upload(
        cover_file, kind="image", required=False, field_label="Company cover image"
    )
    if cover_err:
        _cleanup_stored()
        errors["cover"] = cover_err
        return None, errors
    if cover_meta is not None:
        stored_files.append(cover_meta["stored_name"])

    now = utcnow()
    try:
        company.legal_name = legal_name
        company.display_name = display_name
        country_tz = locations.default_timezone_for_country(country)
        browser_tz = (form.get("browser_timezone") or "").strip()
        if country_tz:
            company.timezone = country_tz
        elif (
            (company.timezone or "UTC") == "UTC"
            and browser_tz
            and scheduling.is_valid_selectable_timezone(browser_tz)
        ):
            company.timezone = browser_tz

        application = CompanyApplication(
            company_id=company.id,
            reference=_unique_reference(),
            status=ApplicationStatus.PENDING.value,
            company_type=company_type,
            industry=industry,
            description=description,
            website=website,
            business_email=business_email,
            business_phone=business_phone,
            country=country,
            state_region=state_region,
            city=city,
            address=address,
            rep_name=rep_name,
            rep_designation=rep_designation,
            rep_email=rep_email,
            rep_phone=rep_phone,
            proposed_departments=proposed_departments,
            staffing_needs=staffing_needs,
            department_staffing=department_staffing_json,
            employee_count=employee_count,
            submitted_at=now,
        )
        db.session.add(application)
        db.session.flush()

        db.session.add(
            ApplicationDocument(
                company_id=company.id,
                application_id=application.id,
                doc_type="registration_proof",
                **upload_meta,
            )
        )
        if logo_meta is not None:
            db.session.add(
                ApplicationDocument(
                    company_id=company.id,
                    application_id=application.id,
                    doc_type="company_logo",
                    **logo_meta,
                )
            )
        if cover_meta is not None:
            db.session.add(
                ApplicationDocument(
                    company_id=company.id,
                    application_id=application.id,
                    doc_type="company_cover",
                    **cover_meta,
                )
            )
        db.session.add(
            ApplicationReview(
                company_id=company.id,
                application_id=application.id,
                action=ReviewAction.SUBMITTED.value,
                created_at=now,
            )
        )
        audit.record(
            "application.submitted",
            actor_audience="staff",
            actor_id=admin_user.id,
            company_id=company.id,
            target_type="company_application",
            target_id=application.id,
            detail={
                "reference": application.reference,
                "has_logo": logo_meta is not None,
                "has_cover": cover_meta is not None,
            },
        )
        result = {
            "id": application.id,
            "reference": application.reference,
            "slug": company.slug,
            "display_name": company.display_name,
        }
        db.session.commit()
        return result, {}
    except IntegrityError:
        db.session.rollback()
        _cleanup_stored()
        return None, {"_form": "An application has already been submitted for this company."}
    except Exception:
        db.session.rollback()
        _cleanup_stored()
        raise


def _revoke_open_response_tokens(application: CompanyApplication, now) -> None:
    tokens = db.session.scalars(
        select(ApplicationResponseToken).where(
            ApplicationResponseToken.company_id == application.company_id,
            ApplicationResponseToken.application_id == application.id,
            ApplicationResponseToken.used_at.is_(None),
            ApplicationResponseToken.revoked_at.is_(None),
        )
    ).all()
    for token in tokens:
        token.revoked_at = now


def start_review(application: CompanyApplication, manager) -> str | None:
    if application.status != ApplicationStatus.PENDING.value:
        return "Only pending applications can be moved into review."
    now = utcnow()
    application.status = ApplicationStatus.UNDER_REVIEW.value
    db.session.add(
        ApplicationReview(
            company_id=application.company_id,
            application_id=application.id,
            action=ReviewAction.REVIEW_STARTED.value,
            reviewer_id=manager.id,
            created_at=now,
        )
    )
    audit.record(
        "application.review_started",
        actor_audience="platform",
        actor_id=manager.id,
        company_id=application.company_id,
        target_type="company_application",
        target_id=application.id,
        detail={"reference": application.reference},
    )
    db.session.commit()
    return None


def approve_application(application: CompanyApplication, manager) -> tuple[str | None, str | None]:
    """Approve application and activate company.

    If the initial Company Admin already registered with a password, keep their active account
    and hashed password (returning raw_invite=None). Otherwise create a pending admin + 72h D3 invite.
    """
    if application.status not in ACTIVE_APPLICATION_STATES:
        return None, "This application can no longer be approved."
    now = utcnow()
    company = application.company
    company.status = CompanyStatus.ACTIVE.value
    company.activated_at = company.activated_at or now
    branding_docs = db.session.scalars(
        select(ApplicationDocument).where(
            ApplicationDocument.company_id == application.company_id,
            ApplicationDocument.application_id == application.id,
            ApplicationDocument.doc_type.in_(("company_logo", "company_cover")),
        )
    ).all()
    for doc in branding_docs:
        if doc.doc_type == "company_logo":
            company.logo_stored_name = doc.stored_name
            company.logo_content_type = doc.content_type
        elif doc.doc_type == "company_cover":
            company.cover_stored_name = doc.stored_name
            company.cover_content_type = doc.content_type
    application.status = ApplicationStatus.APPROVED.value
    application.decided_at = now
    _revoke_open_response_tokens(application, now)

    admin = db.session.execute(
        select(StaffUser).where(
            StaffUser.company_id == company.id,
            StaffUser.role == StaffRole.COMPANY_ADMIN.value,
        )
    ).scalar_one_or_none()

    raw_invite = None
    if admin is None:
        admin = StaffUser(
            company_id=company.id,
            email=application.rep_email.lower(),
            full_name=application.rep_name,
            password_hash=unusable_password_hash(),
            role=StaffRole.COMPANY_ADMIN.value,
            status=AccountStatus.PENDING.value,
        )
        db.session.add(admin)
        db.session.flush()
        raw_invite = issue_staff_token(
            company,
            admin,
            TokenPurpose.INVITE,
            actor_audience="platform",
            actor_id=manager.id,
            expiry_hours=INVITE_EXPIRY_HOURS,
        )
    elif admin.status == AccountStatus.PENDING.value and not admin.password_hash.startswith("scrypt:"):
        raw_invite = issue_staff_token(
            company,
            admin,
            TokenPurpose.INVITE,
            actor_audience="platform",
            actor_id=manager.id,
            expiry_hours=INVITE_EXPIRY_HOURS,
        )

    db.session.add(
        ApplicationReview(
            company_id=application.company_id,
            application_id=application.id,
            action=ReviewAction.APPROVED.value,
            reviewer_id=manager.id,
            created_at=now,
        )
    )
    audit.record(
        "application.approved",
        actor_audience="platform",
        actor_id=manager.id,
        company_id=company.id,
        target_type="company_application",
        target_id=application.id,
        detail={"reference": application.reference},
    )
    db.session.commit()
    return raw_invite, None


def reject_application(application: CompanyApplication, manager, reason: str | None) -> str | None:
    if application.status not in ACTIVE_APPLICATION_STATES:
        return "This application can no longer be rejected."
    clean_reason = (reason or "").strip()
    if not clean_reason:
        return "A rejection reason is required."
    if len(clean_reason) > 2000:
        return "Rejection reason must be at most 2000 characters."
    now = utcnow()
    application.status = ApplicationStatus.REJECTED.value
    application.decided_at = now
    _revoke_open_response_tokens(application, now)
    db.session.add(
        ApplicationReview(
            company_id=application.company_id,
            application_id=application.id,
            action=ReviewAction.REJECTED.value,
            message=clean_reason,
            reviewer_id=manager.id,
            created_at=now,
        )
    )
    audit.record(
        "application.rejected",
        actor_audience="platform",
        actor_id=manager.id,
        company_id=application.company_id,
        target_type="company_application",
        target_id=application.id,
        detail={"reference": application.reference},
    )
    db.session.commit()
    return None


def request_information(
    application: CompanyApplication, manager, message: str | None
) -> tuple[str | None, str | None]:
    """Request additional info and issue a single-use 168-hour (7-day) response token."""
    if application.status not in ACTIVE_APPLICATION_STATES:
        return None, "Cannot request additional information in the current application status."
    clean_msg = (message or "").strip()
    if not clean_msg:
        return None, "Please describe the information requested from the applicant."
    if len(clean_msg) > 2000:
        return None, "Request message must be at most 2000 characters."

    now = utcnow()
    _revoke_open_response_tokens(application, now)
    application.status = ApplicationStatus.INFORMATION_REQUESTED.value
    raw_token = secrets.token_urlsafe(32)
    db.session.add(
        ApplicationResponseToken(
            company_id=application.company_id,
            application_id=application.id,
            token_hash=hash_token(raw_token),
            issued_by_id=manager.id,
            created_at=now,
            expires_at=now + timedelta(hours=INFO_RESPONSE_EXPIRY_HOURS),
        )
    )
    db.session.add(
        ApplicationReview(
            company_id=application.company_id,
            application_id=application.id,
            action=ReviewAction.INFORMATION_REQUESTED.value,
            message=clean_msg,
            reviewer_id=manager.id,
            created_at=now,
        )
    )
    audit.record(
        "application.information_requested",
        actor_audience="platform",
        actor_id=manager.id,
        company_id=application.company_id,
        target_type="company_application",
        target_id=application.id,
        detail={"reference": application.reference},
    )
    db.session.commit()
    return raw_token, None


def cancel_application(application: CompanyApplication, manager, reason: str | None = None) -> str | None:
    if application.status not in ACTIVE_APPLICATION_STATES:
        return "This application can no longer be cancelled."
    now = utcnow()
    clean_reason = (reason or "").strip()[:2000] or None
    application.status = ApplicationStatus.CANCELLED.value
    application.decided_at = now
    application.company.status = CompanyStatus.CANCELLED.value
    _revoke_open_response_tokens(application, now)
    db.session.add(
        ApplicationReview(
            company_id=application.company_id,
            application_id=application.id,
            action=ReviewAction.CANCELLED.value,
            message=clean_reason,
            reviewer_id=manager.id,
            created_at=now,
        )
    )
    audit.record(
        "application.cancelled",
        actor_audience="platform",
        actor_id=manager.id,
        company_id=application.company_id,
        target_type="company_application",
        target_id=application.id,
        detail={"reference": application.reference},
    )
    db.session.commit()
    return None


def suspend_company(company: Company, manager, reason: str | None = None) -> str | None:
    if company.status != CompanyStatus.ACTIVE.value:
        return "Only active companies can be suspended."
    raw_reason = (reason or "").strip()
    clean_reason = " ".join(raw_reason.split())[:500] if raw_reason and not CONTROL_CHARS.search(raw_reason.replace("\t", " ").replace("\r", " ").replace("\n", " ")) else ""
    company.status = CompanyStatus.SUSPENDED.value
    revoked = revoke_company_staff_sessions(company.id)
    detail = {"sessions_revoked": revoked, "has_reason": bool(clean_reason)}
    if clean_reason:
        detail["reason"] = clean_reason
    audit.record(
        "company.suspended",
        actor_audience="platform",
        actor_id=manager.id,
        company_id=company.id,
        target_type="company",
        target_id=company.id,
        detail=detail,
    )
    db.session.commit()
    return None


def reactivate_company(company: Company, manager) -> str | None:
    if company.status != CompanyStatus.SUSPENDED.value:
        return "Only suspended companies can be reactivated."
    company.status = CompanyStatus.ACTIVE.value
    audit.record(
        "company.reactivated",
        actor_audience="platform",
        actor_id=manager.id,
        company_id=company.id,
        target_type="company",
        target_id=company.id,
    )
    db.session.commit()
    return None


def lookup_response_token(raw_token: str, *, for_update: bool = False) -> ApplicationResponseToken | None:
    """Validate an unauthenticated application response token inside platform context."""
    if not raw_token:
        return None
    digest = hash_token(raw_token)
    with platform_context():
        stmt = select(ApplicationResponseToken).where(ApplicationResponseToken.token_hash == digest)
        if for_update:
            stmt = stmt.with_for_update()
        token = db.session.execute(stmt).scalar_one_or_none()
        now = utcnow()
        if (
            token is None
            or not hmac.compare_digest(token.token_hash, digest)
            or token.used_at is not None
            or token.revoked_at is not None
            or token.expires_at <= now
        ):
            return None
        if token.application.status != ApplicationStatus.INFORMATION_REQUESTED.value:
            return None
        return token


def submit_information_response(
    raw_token: str,
    reference: str | None,
    rep_email: str | None,
    message: str | None,
    file_storage=None,
) -> tuple[bool, dict[str, str]]:
    """Consume a 168h one-time response token after verifying applicant reference and email."""
    errors: dict[str, str] = {}
    ref = (reference or "").strip().upper()
    mail = (rep_email or "").strip().lower()
    clean_msg = (message or "").strip()

    if not ref:
        errors["reference"] = "Application reference is required."
    if not mail or not EMAIL_PATTERN.match(mail):
        errors["rep_email"] = "Enter the representative email from your application."
    if not clean_msg:
        errors["message"] = "Response details are required."
    elif len(clean_msg) > 2000:
        errors["message"] = "Response must be at most 2000 characters."
    if errors:
        return False, errors

    upload_meta = None
    if file_storage is not None and (file_storage.filename or "").strip():
        upload_meta, upload_err = validate_and_store_upload(file_storage)
        if upload_err:
            return False, {"document": upload_err}

    with platform_context():
        token = lookup_response_token(raw_token, for_update=True)
        if token is None:
            if upload_meta:
                remove_upload_file(upload_meta["stored_name"])
            return False, {"_form": "This response link is invalid, expired, or has already been used."}

        application = token.application
        if application.reference != ref or application.rep_email.lower() != mail:
            if upload_meta:
                remove_upload_file(upload_meta["stored_name"])
            return False, {"_form": "The reference number and representative email do not match this request."}

        now = utcnow()
        try:
            if upload_meta is not None:
                db.session.add(
                    ApplicationDocument(
                        company_id=application.company_id,
                        application_id=application.id,
                        doc_type="additional_info",
                        **upload_meta,
                    )
                )
            token.used_at = now
            application.status = ApplicationStatus.UNDER_REVIEW.value
            db.session.add(
                ApplicationReview(
                    company_id=application.company_id,
                    application_id=application.id,
                    action=ReviewAction.INFORMATION_PROVIDED.value,
                    message=clean_msg,
                    created_at=now,
                )
            )
            audit.record(
                "application.information_provided",
                actor_audience="public",
                company_id=application.company_id,
                target_type="company_application",
                target_id=application.id,
                detail={"reference": application.reference, "uploaded_document": upload_meta is not None},
            )
            db.session.commit()
            return True, {}
        except Exception:
            db.session.rollback()
            if upload_meta:
                remove_upload_file(upload_meta["stored_name"])
            raise
