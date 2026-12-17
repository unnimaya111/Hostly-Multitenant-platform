"""Platform Manager sign-in and workspace."""
from flask import Blueprint, g, redirect, render_template, request, url_for
from sqlalchemy import func, select

from app.extensions import db, limiter
from app.models.accounts import PlatformManager
from app.models.company import ApplicationStatus, Company, CompanyApplication, CompanyStatus
from app.security.auth import (
    COOKIES,
    check_credentials,
    clear_auth_cookie,
    end_session,
    set_auth_cookie,
    start_session,
)
from app.security.permissions import get_platform_manager, platform_required
from app.services import audit

bp = Blueprint("platform", __name__, url_prefix="/platform")

NAV = [{"key": "overview", "label": "Overview", "href": "/platform/"}]


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute;40 per hour", methods=["POST"])
def login():
    if get_platform_manager() is not None:
        return redirect(url_for("platform.overview"))
    error = None
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")
        manager = None
        if email and password:
            manager = db.session.execute(
                select(PlatformManager).where(func.lower(PlatformManager.email) == email)
            ).scalar_one_or_none()
        if check_credentials(manager, password):
            token = start_session("platform", manager.id)
            audit.record("platform.login_succeeded", actor_audience="platform", actor_id=manager.id)
            db.session.commit()
            response = redirect(url_for("platform.overview"))
            set_auth_cookie(response, "platform", token)
            return response
        audit.record(
            "platform.login_failed",
            actor_audience="platform",
            actor_id=manager.id if manager else None,
            detail={"known_account": manager is not None},
        )
        db.session.commit()
        error = "The email or password is not correct, or the account is temporarily locked."
    return render_template(
        "auth/login.html",
        heading="Platform Manager sign in",
        intro="For the Hostly platform team only.",
        action=url_for("platform.login"),
        error=error,
        email=email,
        status=None,
    ), (401 if error else 200)


@bp.post("/logout")
@platform_required
def logout():
    end_session("platform", request.cookies.get(COOKIES["platform"][0]))
    audit.record("platform.logout", actor_audience="platform", actor_id=g.platform_manager.id)
    db.session.commit()
    response = redirect(url_for("platform.login"))
    clear_auth_cookie(response, "platform")
    return response


@bp.get("/")
@platform_required
def overview():
    companies = dict(
        db.session.execute(select(Company.status, func.count()).group_by(Company.status)).all()
    )
    applications = dict(
        db.session.execute(
            select(CompanyApplication.status, func.count()).group_by(CompanyApplication.status)
        ).all()
    )
    waiting = applications.get(ApplicationStatus.PENDING.value, 0) + applications.get(
        ApplicationStatus.UNDER_REVIEW.value, 0
    )
    return render_template(
        "platform/overview.html",
        shell_class="platform",
        nav_items=NAV,
        active="overview",
        user_name=g.platform_manager.full_name,
        user_role=g.platform_manager.role_label,
        logout_url=url_for("platform.logout"),
        total_companies=sum(companies.values()),
        active_companies=companies.get(CompanyStatus.ACTIVE.value, 0),
        waiting=waiting,
    )