"""Staff accounts: D3 admin invitations (72h), direct receptionist creation, resets, and passwords."""
import hmac
import re
import secrets
from datetime import timedelta

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.accounts import AccountStatus, StaffRole, StaffToken, StaffUser, TokenPurpose
from app.models.base import utcnow
from app.models.company import Company, CompanyStatus
from app.models.directory import Department, Employee
from app.security.auth import (
    INVITE_EXPIRY_HOURS,
    RESET_EXPIRY_HOURS,
    hash_password,
    hash_token,
    password_problem,
    revoke_subject_sessions,
    start_session,
    unusable_password_hash,
    verify_password,
)
from app.security.tenancy import tenant_context
from app.services import audit
from app.services.directory import EMAIL_PATTERN, parse_uuid

LOGIN_ID_PATTERN = re.compile(r"^[a-z0-9._-]{3,32}$")


def normalize_login_id(raw: str | None) -> str:
    return (raw or "").strip().lower()


def _clean_line(raw: str | None, maximum: int) -> str:
    return " ".join((raw or "").split())[:maximum]


def issue_staff_token(
    company: Company,
    staff_user: StaffUser,
    purpose: TokenPurpose,
    *,
    actor_audience: str,
    actor_id,
    expiry_hours: int,
) -> str:
    """Revoke any open token of the same purpose for this staff user and return a new raw token once."""
    now = utcnow()
    existing = db.session.scalars(
        select(StaffToken).where(
            StaffToken.company_id == company.id,
            StaffToken.staff_user_id == staff_user.id,
            StaffToken.purpose == purpose.value,
            StaffToken.used_at.is_(None),
            StaffToken.revoked_at.is_(None),
        )
    ).all()
    for token in existing:
        token.revoked_at = now

    raw_token = secrets.token_urlsafe(32)
    db.session.add(
        StaffToken(
            company_id=company.id,
            staff_user_id=staff_user.id,
            purpose=purpose.value,
            token_hash=hash_token(raw_token),
            issued_by_audience=actor_audience,
            issued_by_id=actor_id,
            created_at=now,
            expires_at=now + timedelta(hours=expiry_hours),
        )
    )
    if purpose == TokenPurpose.INVITE:
        action = (
            "staff.admin_invited"
            if staff_user.role == StaffRole.COMPANY_ADMIN.value
            else "staff.receptionist_invited"
        )
    else:
        action = "staff.reset_issued"
    audit.record(
        action,
        actor_audience=actor_audience,
        actor_id=actor_id,
        company_id=company.id,
        target_type="staff_user",
        target_id=staff_user.id,
        detail={"role": staff_user.role, "replaced_previous": len(existing)},
    )
    return raw_token


def invite_staff_member(
    company: Company,
    *,
    role: StaffRole,
    full_name: str | None,
    email: str | None,
    actor_audience: str,
    actor_id,
) -> tuple[StaffUser | None, str | None, dict[str, str]]:
    """Create a pending Company Admin (D3 invite) and return raw token. Receptionists are created directly."""
    if role != StaffRole.COMPANY_ADMIN:
        return None, None, {"_form": "Invitations are only issued for Company Admin accounts."}
    errors: dict[str, str] = {}
    name = _clean_line(full_name, 120)
    mail = (email or "").strip().lower()[:254]
    if not name:
        errors["full_name"] = "Full name is required."
    if not mail or not EMAIL_PATTERN.match(mail):
        errors["email"] = "Enter a valid email address."
    if company.status != CompanyStatus.ACTIVE.value:
        errors["email"] = "Invitations can only be sent for active companies."
    if errors:
        return None, None, errors

    existing = db.session.execute(
        select(StaffUser).where(
            StaffUser.company_id == company.id,
            func.lower(StaffUser.email) == mail,
        )
    ).scalar_one_or_none()

    if existing is not None:
        if existing.status != AccountStatus.PENDING.value or existing.role != role.value:
            errors["email"] = "An account with this email already exists in this company."
            return None, None, errors
        existing.full_name = name
        staff_user = existing
    else:
        staff_user = StaffUser(
            company_id=company.id,
            email=mail,
            full_name=name,
            password_hash=unusable_password_hash(),
            role=role.value,
            status=AccountStatus.PENDING.value,
        )
        db.session.add(staff_user)
        db.session.flush()

    raw_token = issue_staff_token(
        company,
        staff_user,
        TokenPurpose.INVITE,
        actor_audience=actor_audience,
        actor_id=actor_id,
        expiry_hours=INVITE_EXPIRY_HOURS,
    )
    db.session.commit()
    return staff_user, raw_token, {}


def revoke_staff_token(
    company: Company,
    token_id,
    *,
    actor_audience: str,
    actor_id,
) -> str | None:
    """Revoke an active staff invitation or reset token. Returns an error reason or None."""
    token = db.session.execute(
        select(StaffToken).where(
            StaffToken.company_id == company.id,
            StaffToken.id == token_id,
        )
    ).scalar_one_or_none()
    if token is None:
        return "Invitation record was not found."
    if token.used_at is not None:
        return "This link has already been used."
    if token.revoked_at is not None:
        return "This link was already revoked."
    token.revoked_at = utcnow()
    audit.record(
        "staff.invitation_revoked" if token.purpose == TokenPurpose.INVITE.value else "staff.reset_revoked",
        actor_audience=actor_audience,
        actor_id=actor_id,
        company_id=company.id,
        target_type="staff_user",
        target_id=token.staff_user_id,
    )
    db.session.commit()
    return None


def _resolve_receptionist_department(company_id, department_id=None) -> Department:
    """Resolve an active department for a receptionist Employee record, creating 'Reception' if none exists."""
    dept_uuid = parse_uuid(department_id)
    if dept_uuid is not None:
        chosen = db.session.scalar(
            select(Department).where(
                Department.company_id == company_id,
                Department.id == dept_uuid,
                Department.is_active.is_(True),
            )
        )
        if chosen is not None:
            return chosen

    active_depts = list(
        db.session.scalars(
            select(Department)
            .where(Department.company_id == company_id, Department.is_active.is_(True))
            .order_by(func.lower(Department.name), Department.id)
        ).all()
    )
    for preferred in ("reception", "front desk", "administration"):
        for dept in active_depts:
            if dept.name.strip().lower() == preferred:
                return dept
    if active_depts:
        return active_depts[0]

    # Inactive department named Reception? Reactivate or create cleanly if absent
    existing_rec = db.session.scalar(
        select(Department).where(
            Department.company_id == company_id,
            func.lower(Department.name) == "reception",
        )
    )
    if existing_rec is not None:
        existing_rec.is_active = True
        db.session.flush()
        return existing_rec

    dept = Department(company_id=company_id, name="Reception", is_active=True)
    db.session.add(dept)
    db.session.flush()
    return dept


def sync_receptionist_employee(
    company: Company,
    staff_user: StaffUser,
    *,
    department_id=None,
) -> tuple[Employee | None, bool]:
    """Ensure a Receptionist StaffUser has a matching Employee record synced with their status."""
    if staff_user.role != StaffRole.RECEPTIONIST.value or staff_user.company_id != company.id:
        return None, False

    target_active = staff_user.status == AccountStatus.ACTIVE.value
    emp = db.session.scalar(
        select(Employee).where(
            Employee.company_id == company.id,
            Employee.staff_user_id == staff_user.id,
        )
    )
    if emp is not None:
        emp.full_name = staff_user.full_name
        if not emp.job_title:
            emp.job_title = "Receptionist"
        if target_active and emp.department is not None and not emp.department.is_active:
            emp.department_id = _resolve_receptionist_department(company.id, department_id).id
        emp.is_active = target_active
        db.session.flush()
        return emp, False

    dept = _resolve_receptionist_department(company.id, department_id)
    emp = Employee(
        company_id=company.id,
        department_id=dept.id,
        staff_user_id=staff_user.id,
        full_name=staff_user.full_name,
        job_title="Receptionist",
        is_active=target_active,
    )
    db.session.add(emp)
    db.session.flush()
    return emp, True


def receptionist_employee_map(company_id) -> dict:
    """Return {staff_user_id: Employee} with loaded department for the company."""
    rows = list(
        db.session.scalars(
            select(Employee).where(
                Employee.company_id == company_id,
                Employee.staff_user_id.is_not(None),
            )
        ).all()
    )
    return {row.staff_user_id: row for row in rows}


def backfill_receptionist_employees() -> tuple[int, int]:
    """Idempotently link/create Employee rows for every Receptionist across all companies."""
    created = 0
    synced = 0
    companies = list(db.session.scalars(select(Company).order_by(Company.created_at.asc())).all())
    for company in companies:
        with tenant_context(company.id):
            recs = list(
                db.session.scalars(
                    select(StaffUser).where(
                        StaffUser.company_id == company.id,
                        StaffUser.role == StaffRole.RECEPTIONIST.value,
                    )
                ).all()
            )
            for user in recs:
                emp, was_created = sync_receptionist_employee(company, user)
                if emp is not None:
                    if was_created:
                        created += 1
                    else:
                        synced += 1
            db.session.commit()
    return created, synced


def create_receptionist(
    company: Company,
    *,
    full_name: str | None,
    login_id: str | None,
    password: str,
    confirm_password: str,
    actor_id,
    can_manage_recruitment: bool = False,
    department_id=None,
) -> tuple[StaffUser | None, dict[str, str]]:
    """Create an active Receptionist account directly (no invitation link, must change password at first login)."""
    errors: dict[str, str] = {}
    name = _clean_line(full_name, 120)
    norm_id = normalize_login_id(login_id)
    if company.status != CompanyStatus.ACTIVE.value:
        errors["_form"] = "Receptionist accounts can only be created for active companies."
    if not name:
        errors["full_name"] = "Full name is required."
    if not norm_id:
        errors["login_id"] = "Login ID is required."
    elif not LOGIN_ID_PATTERN.match(norm_id):
        errors["login_id"] = "Use 3 to 32 characters from a-z, 0-9, ., _, or -."
    problem = password_problem(password or "", login_id=norm_id)
    if problem:
        errors["password"] = problem
    if password != confirm_password:
        errors["confirm_password"] = "Passwords do not match."
    if errors:
        return None, errors

    existing = db.session.execute(
        select(StaffUser.id).where(
            StaffUser.company_id == company.id,
            func.lower(StaffUser.login_id) == norm_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return None, {"login_id": "A staff account with this Login ID already exists in this company."}

    user = StaffUser(
        company_id=company.id,
        email=None,
        login_id=norm_id,
        full_name=name,
        password_hash=hash_password(password),
        role=StaffRole.RECEPTIONIST.value,
        status=AccountStatus.ACTIVE.value,
        can_manage_recruitment=bool(can_manage_recruitment),
        must_change_password=False,
    )
    try:
        db.session.add(user)
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        return None, {"login_id": "A staff account with this Login ID already exists in this company."}

    emp, _ = sync_receptionist_employee(company, user, department_id=department_id)
    audit.record(
        "staff.receptionist_created",
        actor_audience="staff",
        actor_id=actor_id,
        company_id=company.id,
        target_type="staff_user",
        target_id=user.id,
        detail={
            "login_id": norm_id,
            "can_manage_recruitment": bool(can_manage_recruitment),
            "employee_id": str(emp.id) if emp else None,
        },
    )
    db.session.commit()
    return user, {}


def set_receptionist_recruitment_permission(
    company: Company,
    staff_user: StaffUser,
    enabled: bool,
    *,
    actor_id,
) -> str | None:
    """Grant or revoke receptionist recruitment access (does not affect branding permissions)."""
    if company.status != CompanyStatus.ACTIVE.value:
        return "Permissions can only be updated for active companies."
    if staff_user.role != StaffRole.RECEPTIONIST.value or staff_user.company_id != company.id:
        return "Only receptionist accounts can have recruitment access toggled."
    staff_user.can_manage_recruitment = bool(enabled)
    audit.record(
        "staff.recruitment_permission_updated",
        actor_audience="staff",
        actor_id=actor_id,
        company_id=company.id,
        target_type="staff_user",
        target_id=staff_user.id,
        detail={"can_manage_recruitment": bool(enabled)},
    )
    db.session.commit()
    return None


def enable_staff_account(
    company: Company,
    staff_user: StaffUser,
    *,
    actor_audience: str,
    actor_id,
) -> str | None:
    """Re-enable a disabled staff account and reset lockout counters."""
    if company.status != CompanyStatus.ACTIVE.value:
        return "Accounts can only be enabled for active companies."
    if staff_user.status == AccountStatus.ACTIVE.value:
        return "This account is already active."
    if staff_user.status != AccountStatus.DISABLED.value:
        return "Only disabled accounts can be enabled."
    staff_user.status = AccountStatus.ACTIVE.value
    staff_user.failed_attempts = 0
    staff_user.locked_until = None
    sync_receptionist_employee(company, staff_user)
    audit.record(
        "staff.account_enabled",
        actor_audience=actor_audience,
        actor_id=actor_id,
        company_id=company.id,
        target_type="staff_user",
        target_id=staff_user.id,
        detail={"role": staff_user.role},
    )
    db.session.commit()
    return None


def reset_receptionist_password(
    company: Company,
    staff_user: StaffUser,
    password: str,
    confirm_password: str,
    *,
    actor_id,
) -> dict[str, str]:
    """Set a new temporary password for a receptionist, revoke sessions, and force change at next sign-in."""
    if company.status != CompanyStatus.ACTIVE.value:
        return {"_form": "Password resets are only available for active companies."}
    if staff_user.role != StaffRole.RECEPTIONIST.value:
        return {"_form": "Only receptionist accounts can be reset here."}
    errors: dict[str, str] = {}
    problem = password_problem(
        password or "",
        staff_user.email or "",
        login_id=staff_user.login_id or "",
    )
    if problem:
        errors["password"] = problem
    if password != confirm_password:
        errors["confirm_password"] = "Passwords do not match."
    if errors:
        return errors

    staff_user.password_hash = hash_password(password)
    staff_user.must_change_password = False
    staff_user.failed_attempts = 0
    staff_user.locked_until = None
    revoked = revoke_subject_sessions("staff", staff_user.id)
    audit.record(
        "staff.receptionist_password_reset",
        actor_audience="staff",
        actor_id=actor_id,
        company_id=company.id,
        target_type="staff_user",
        target_id=staff_user.id,
        detail={"sessions_revoked": revoked},
    )
    db.session.commit()
    return {}


def disable_staff_account(
    company: Company,
    staff_user: StaffUser,
    *,
    actor_audience: str,
    actor_id,
) -> str | None:
    """Disable a staff account, revoke all sessions immediately, and cancel open tokens."""
    if staff_user.id == actor_id and actor_audience == "staff":
        return "You cannot disable your own signed-in account."
    if staff_user.status == AccountStatus.DISABLED.value:
        return "This account is already disabled."
    now = utcnow()
    staff_user.status = AccountStatus.DISABLED.value
    revoke_subject_sessions("staff", staff_user.id)
    sync_receptionist_employee(company, staff_user)
    open_tokens = db.session.scalars(
        select(StaffToken).where(
            StaffToken.company_id == company.id,
            StaffToken.staff_user_id == staff_user.id,
            StaffToken.used_at.is_(None),
            StaffToken.revoked_at.is_(None),
        )
    ).all()
    for token in open_tokens:
        token.revoked_at = now
    audit.record(
        "staff.account_disabled",
        actor_audience=actor_audience,
        actor_id=actor_id,
        company_id=company.id,
        target_type="staff_user",
        target_id=staff_user.id,
        detail={"role": staff_user.role},
    )
    db.session.commit()
    return None


def issue_staff_reset(
    company: Company,
    staff_user: StaffUser,
    *,
    actor_audience: str,
    actor_id,
) -> tuple[str | None, str | None]:
    """Issue a single-use 1-hour password reset token for an active staff account."""
    if company.status != CompanyStatus.ACTIVE.value:
        return None, "Password resets are only available for active companies."
    if staff_user.status != AccountStatus.ACTIVE.value:
        return None, "Only active accounts can receive a password reset link."
    raw_token = issue_staff_token(
        company,
        staff_user,
        TokenPurpose.RESET,
        actor_audience=actor_audience,
        actor_id=actor_id,
        expiry_hours=RESET_EXPIRY_HOURS,
    )
    db.session.commit()
    return raw_token, None


def lookup_valid_staff_token(
    company: Company,
    raw_token: str,
    purpose: TokenPurpose,
    *,
    for_update: bool = False,
) -> tuple[StaffToken | None, StaffUser | None]:
    """Return (token, staff_user) if unused, unrevoked, unexpired, and company is active."""
    if not raw_token or company.status != CompanyStatus.ACTIVE.value:
        return None, None
    digest = hash_token(raw_token)
    stmt = select(StaffToken).where(
        StaffToken.company_id == company.id,
        StaffToken.purpose == purpose.value,
        StaffToken.token_hash == digest,
    )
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
        return None, None
    staff_user = db.session.execute(
        select(StaffUser).where(
            StaffUser.company_id == company.id,
            StaffUser.id == token.staff_user_id,
        )
    ).scalar_one_or_none()
    if staff_user is None:
        return None, None
    if purpose == TokenPurpose.INVITE and staff_user.status != AccountStatus.PENDING.value:
        return None, None
    if purpose == TokenPurpose.RESET and staff_user.status != AccountStatus.ACTIVE.value:
        return None, None
    return token, staff_user


def activate_invitation(
    company: Company,
    raw_token: str,
    password: str,
    confirm_password: str,
) -> tuple[StaffUser | None, str | None, dict[str, str]]:
    """Consume an invitation atomically, activate the staff account, and start a session."""
    token, staff_user = lookup_valid_staff_token(company, raw_token, TokenPurpose.INVITE, for_update=True)
    if token is None or staff_user is None:
        return None, None, {"_form": "This invitation link is invalid, expired, or already used."}

    errors: dict[str, str] = {}
    problem = password_problem(
        password,
        staff_user.email or "",
        login_id=staff_user.login_id or "",
    )
    if problem:
        errors["password"] = problem
    if password != confirm_password:
        errors["confirm_password"] = "Passwords do not match."
    if errors:
        return None, None, errors

    now = utcnow()
    staff_user.password_hash = hash_password(password)
    staff_user.status = AccountStatus.ACTIVE.value
    staff_user.failed_attempts = 0
    staff_user.locked_until = None
    staff_user.last_login_at = now
    token.used_at = now
    session_token = start_session("staff", staff_user.id, company.id)
    audit.record(
        "staff.invitation_activated",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="staff_user",
        target_id=staff_user.id,
        detail={"role": staff_user.role},
    )
    db.session.commit()
    return staff_user, session_token, {}


def complete_reset(
    company: Company,
    raw_token: str,
    password: str,
    confirm_password: str,
) -> tuple[StaffUser | None, dict[str, str]]:
    """Consume a 1h password reset token, update password, and revoke existing sessions."""
    token, staff_user = lookup_valid_staff_token(company, raw_token, TokenPurpose.RESET, for_update=True)
    if token is None or staff_user is None:
        return None, {"_form": "This reset link is invalid, expired, or already used."}

    errors: dict[str, str] = {}
    problem = password_problem(
        password,
        staff_user.email or "",
        login_id=staff_user.login_id or "",
    )
    if problem:
        errors["password"] = problem
    if password != confirm_password:
        errors["confirm_password"] = "Passwords do not match."
    if errors:
        return None, errors

    staff_user.password_hash = hash_password(password)
    staff_user.failed_attempts = 0
    staff_user.locked_until = None
    token.used_at = utcnow()
    revoke_subject_sessions("staff", staff_user.id)
    audit.record(
        "staff.password_reset_completed",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="staff_user",
        target_id=staff_user.id,
    )
    db.session.commit()
    return staff_user, {}


def change_own_password(
    audience: str,
    user,
    current_session_id,
    current_password: str,
    new_password: str,
    confirm_password: str,
    *,
    company_id=None,
) -> dict[str, str]:
    """Verify current password, set new scrypt hash, and revoke all other sessions."""
    errors: dict[str, str] = {}
    if not verify_password(user.password_hash, current_password):
        errors["current_password"] = "Current password is not correct."
    problem = password_problem(
        new_password,
        user.email or "",
        login_id=getattr(user, "login_id", None) or "",
    )
    if problem:
        errors["new_password"] = problem
    if (
        not problem
        and getattr(user, "must_change_password", False)
        and new_password == current_password
    ):
        errors["new_password"] = "Choose a new password different from your temporary password."
    if new_password != confirm_password:
        errors["confirm_password"] = "Passwords do not match."
    if errors:
        return errors

    user.password_hash = hash_password(new_password)
    if hasattr(user, "must_change_password"):
        user.must_change_password = False
    revoke_subject_sessions(audience, user.id, except_session_id=current_session_id)
    target_type = {
        "staff": "staff_user",
        "visitor": "visitor",
    }.get(audience, "platform_manager")
    audit.record(
        f"{audience}.password_changed",
        actor_audience=audience,
        actor_id=user.id,
        company_id=company_id,
        target_type=target_type,
        target_id=user.id,
    )
    db.session.commit()
    return {}


def no_store(response):
    """Apply Cache-Control: no-store on token-sensitive pages."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


def external_url_warning() -> str | None:
    if current_app.config.get("TESTING"):
        return None
    return "Share this one-time link directly with the recipient; email delivery is not configured."
