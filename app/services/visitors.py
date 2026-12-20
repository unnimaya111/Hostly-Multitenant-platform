"""Global visitor accounts (D1): self-registration, authentication, profile updates, and entry points."""
from flask import url_for
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.accounts import AccountStatus, Visitor
from app.models.company import ApplicationStatus, Company, CompanyApplication, CompanyStatus
from app.models.directory import Department
from app.security.auth import check_credentials, hash_password, password_problem
from app.security.tenancy import tenant_context
from app.services import audit, onboarding, scheduling
from app.services.directory import CONTROL_CHARS, EMAIL_PATTERN, PHONE_PATTERN


def _clean_line(raw: str | None, maximum: int) -> str:
    return " ".join((raw or "").split())[:maximum]


def _validate_name_and_phone(
    full_name: str | None, phone: str | None
) -> tuple[str, str | None, dict[str, str]]:
    errors: dict[str, str] = {}
    raw_name = (full_name or "").replace("\t", " ").replace("\r", " ").replace("\n", " ")
    if CONTROL_CHARS.search(raw_name):
        errors["full_name"] = "Full name contains characters that are not allowed."
    name = _clean_line(full_name, 120)
    if not name and "full_name" not in errors:
        errors["full_name"] = "Full name is required."

    phone_text = _clean_line(phone, 30)
    if phone_text and not PHONE_PATTERN.match(phone_text):
        errors["phone"] = "Enter a valid phone number (7 to 30 digits and + - ( ) characters)."
    return name, (phone_text or None), errors


def register_visitor(
    *,
    full_name: str | None,
    email: str | None,
    phone: str | None,
    password: str,
    confirm_password: str,
) -> tuple[Visitor | None, dict[str, str]]:
    """Create a self-registered global Visitor account with scrypt password hashing."""
    name, phone_val, errors = _validate_name_and_phone(full_name, phone)
    mail = (email or "").strip().lower()[:254]
    if not mail or not EMAIL_PATTERN.match(mail):
        errors["email"] = "Enter a valid email address."

    problem = password_problem(password or "", mail)
    if problem:
        errors["password"] = problem
    if password != confirm_password:
        errors["confirm_password"] = "Passwords do not match."

    if "email" not in errors:
        existing = db.session.scalar(
            select(Visitor.id).where(func.lower(Visitor.email) == mail)
        )
        if existing is not None:
            errors["email"] = "An account with this email already exists."

    if errors:
        return None, errors

    visitor = Visitor(
        full_name=name,
        email=mail,
        phone=phone_val,
        password_hash=hash_password(password),
        status=AccountStatus.ACTIVE.value,
    )
    db.session.add(visitor)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        return None, {"email": "An account with this email already exists."}

    audit.record(
        "visitor.registered",
        actor_audience="visitor",
        actor_id=visitor.id,
        target_type="visitor",
        target_id=visitor.id,
        detail={"self_service": True},
    )
    db.session.commit()
    return visitor, {}


def authenticate_visitor(email: str | None, password: str) -> Visitor | None:
    """Authenticate a global visitor using constant-time verification and lockout."""
    mail = (email or "").strip().lower()[:254]
    visitor = None
    if mail and password:
        visitor = db.session.scalar(
            select(Visitor).where(func.lower(Visitor.email) == mail)
        )
    if check_credentials(visitor, password):
        audit.record(
            "visitor.login_succeeded",
            actor_audience="visitor",
            actor_id=visitor.id,
            target_type="visitor",
            target_id=visitor.id,
        )
        db.session.commit()
        return visitor

    audit.record(
        "visitor.login_failed",
        actor_audience="visitor",
        actor_id=visitor.id if visitor else None,
        detail={"known_account": visitor is not None},
    )
    db.session.commit()
    return None


def update_visitor_profile(
    visitor: Visitor, *, full_name: str | None, phone: str | None
) -> dict[str, str]:
    """Update only the signed-in visitor's own name and optional phone number."""
    name, phone_val, errors = _validate_name_and_phone(full_name, phone)
    if errors:
        return errors
    visitor.full_name = name
    visitor.phone = phone_val
    audit.record(
        "visitor.profile_updated",
        actor_audience="visitor",
        actor_id=visitor.id,
        target_type="visitor",
        target_id=visitor.id,
    )
    db.session.commit()
    return {}


def active_company_entry_context(slug: str) -> tuple[Company | None, dict | None]:
    """Return safe public metadata and operating hours for an active approved company, or (None, None)."""
    clean_slug = (slug or "").strip().lower()
    company = db.session.scalar(
        select(Company).where(
            Company.slug == clean_slug,
            Company.status == CompanyStatus.ACTIVE.value,
        )
    )
    if company is None:
        return None, None

    location = None
    industry = None
    departments: list[str] = []
    hours_grid: list[dict] = []
    with tenant_context(company.id):
        app_row = db.session.execute(
            select(
                CompanyApplication.status,
                CompanyApplication.city,
                CompanyApplication.country,
                CompanyApplication.industry,
            ).where(CompanyApplication.company_id == company.id)
        ).first()
        if app_row is not None:
            app_status, city, country, app_industry = app_row
            if app_status != ApplicationStatus.APPROVED.value:
                return None, None
            parts = [part.strip() for part in (city, country) if part and part.strip()]
            location = ", ".join(parts) if parts else None
            industry = (app_industry or "").strip() or None

        department_rows = list(
            db.session.scalars(
                select(Department)
                .where(Department.company_id == company.id, Department.is_active.is_(True))
                .order_by(func.lower(Department.name))
            ).all()
        )
        departments = [d.name for d in department_rows]
        hours_grid = scheduling.list_hours_grid(company)

    logo_url = None
    if (
        company.logo_stored_name
        and company.logo_content_type
        and onboarding.resolve_stored_file(company.logo_stored_name) is not None
    ):
        logo_url = url_for("public.company_logo", slug=company.slug)

    return company, {
        "initials": company.display_name[:2].upper(),
        "logo_url": logo_url,
        "location": location,
        "industry": industry,
        "departments": departments,
        "department_options": [(str(d.id), d.name) for d in department_rows],
        "hours_grid": hours_grid,
    }
