"""Who may open which route. Every check happens on the server, not in the menu."""
from functools import wraps

from flask import abort, flash, g, redirect, request, url_for

from app.extensions import db
from app.models.accounts import AccountStatus, PlatformManager, StaffRole, StaffUser
from app.models.company import CompanyStatus
from app.security.auth import COOKIES, end_session, load_session
from app.security.tenancy import grant_platform_access
from app.services import audit


def _session(audience: str):
    return load_session(audience, request.cookies.get(COOKIES[audience][0]))


def get_platform_manager() -> PlatformManager | None:
    session = _session("platform")
    manager = db.session.get(PlatformManager, session.subject_id) if session else None
    if manager is None or manager.status != AccountStatus.ACTIVE.value:
        return None
    g.auth_session = session
    return manager


def platform_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        had_cookie = bool(request.cookies.get(COOKIES["platform"][0]))
        manager = get_platform_manager()
        if manager is None:
            if had_cookie:
                flash("Your session ended or expired. Please sign in again.", "error")
            return redirect(url_for("platform.login"))
        g.platform_manager = manager
        grant_platform_access()
        return view(*args, **kwargs)

    return wrapped


def get_staff_user(*, allow_inactive: bool = False) -> StaffUser | None:
    """The signed-in staff member for the company in the URL, or None."""
    session = _session("staff")
    if session is None or session.company_id != g.company.id:
        return None
    user = db.session.get(StaffUser, session.subject_id)
    if user is None or user.status != AccountStatus.ACTIVE.value:
        return None
    if g.company.status == CompanyStatus.ACTIVE.value:
        g.auth_session = session
        return user
    if allow_inactive and g.company.status == CompanyStatus.INACTIVE.value and user.role == StaffRole.COMPANY_ADMIN.value:
        g.auth_session = session
        return user
    return None


def onboarding_required(view):
    """Allow only the company_admin of an inactive company into its registration dashboard."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        company = g.company
        if company.status == CompanyStatus.ACTIVE.value:
            user = get_staff_user()
            if user is not None:
                return redirect(url_for("company.admin_home" if user.role == StaffRole.COMPANY_ADMIN.value else "company.reception_home"))
            return redirect(url_for("company.login", slug=company.slug))

        had_cookie = bool(request.cookies.get(COOKIES["staff"][0]))
        session = _session("staff")
        if session is None:
            if had_cookie:
                flash("Your session ended or expired. Please sign in again.", "error")
            return redirect(url_for("company.login", slug=company.slug))
        if session.company_id != company.id:
            audit.record(
                "auth.cross_tenant_denied",
                actor_audience="staff",
                actor_id=session.subject_id,
                company_id=session.company_id,
                detail={"requested_company": str(company.id)},
            )
            db.session.commit()
            abort(403)
        user = get_staff_user(allow_inactive=True)
        if user is None:
            end_session("staff", request.cookies.get(COOKIES["staff"][0]))
            db.session.commit()
            if had_cookie:
                flash("Your session ended or expired. Please sign in again.", "error")
            return redirect(url_for("company.login", slug=company.slug))
        g.staff_user = user
        return view(*args, **kwargs)

    return wrapped


def staff_required(*roles: str):
    """Require a signed-in staff member of an ACTIVE URL company, optionally with one of the roles."""

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            company = g.company
            had_cookie = bool(request.cookies.get(COOKIES["staff"][0]))
            session = _session("staff")
            if session is None:
                if had_cookie:
                    flash("Your session ended or expired. Please sign in again.", "error")
                return redirect(url_for("company.login", slug=company.slug))
            if session.company_id != company.id:
                audit.record(
                    "auth.cross_tenant_denied",
                    actor_audience="staff",
                    actor_id=session.subject_id,
                    company_id=session.company_id,
                    detail={"requested_company": str(company.id)},
                )
                db.session.commit()
                abort(403)
            # Inactive company admins stay restricted to onboarding; block operational routes with 403.
            if company.status == CompanyStatus.INACTIVE.value:
                onboarding_user = get_staff_user(allow_inactive=True)
                if onboarding_user is not None:
                    audit.record(
                        "auth.forbidden",
                        actor_audience="staff",
                        actor_id=onboarding_user.id,
                        company_id=company.id,
                        detail={"role": onboarding_user.role, "path": request.path, "reason": "company_inactive"},
                    )
                    db.session.commit()
                    abort(403)
            user = get_staff_user()
            if user is None:
                end_session("staff", request.cookies.get(COOKIES["staff"][0]))
                db.session.commit()
                if had_cookie:
                    flash("Your session ended or expired. Please sign in again.", "error")
                return redirect(url_for("company.login", slug=company.slug))
            if roles and user.role not in roles:
                audit.record(
                    "auth.forbidden",
                    actor_audience="staff",
                    actor_id=user.id,
                    company_id=company.id,
                    detail={"role": user.role, "path": request.path},
                )
                db.session.commit()
                abort(403)
            g.staff_user = user
            if (
                getattr(user, "must_change_password", False)
                and request.endpoint not in ("company.change_password", "company.logout")
            ):
                flash("Please set a new password before continuing.", "info")
                return redirect(url_for("company.change_password"))
            return view(*args, **kwargs)

        return wrapped

    return decorator