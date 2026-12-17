"""Company Portal: one sign-in for Company Admins and Receptionists, then role-based pages."""
from flask import Blueprint, abort, g, redirect, render_template, request, url_for
from sqlalchemy import func, select

from app.extensions import db, limiter
from app.models.accounts import StaffRole, StaffUser
from app.models.company import CompanyStatus
from app.security.auth import (
    COOKIES,
    check_credentials,
    clear_auth_cookie,
    end_session,
    set_auth_cookie,
    start_session,
)
from app.security.permissions import get_staff_user, staff_required
from app.security.tenancy import resolve_company
from app.services import audit
from app.services.onboarding import status_summary

bp = Blueprint("company", __name__, url_prefix="/c/<slug>")

HOME = {
    StaffRole.COMPANY_ADMIN.value: "company.admin_home",
    StaffRole.RECEPTIONIST.value: "company.reception_home",
}


@bp.url_value_preprocessor
def load_company(endpoint, values):
    """The tenant comes from the URL and is looked up on the server on every request."""
    if values and "slug" in values:
        resolve_company(values.pop("slug"))


@bp.url_defaults
def add_slug(endpoint, values):
    if "slug" not in values and getattr(g, "company", None) is not None:
        values["slug"] = g.company.slug


@bp.get("/")
def public_page_redirect():
    if g.company.status != CompanyStatus.ACTIVE.value:
        abort(404)
    return redirect(url_for("public.company_page", slug=g.company.slug))


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute;40 per hour", methods=["POST"])
def login():
    company = g.company
    user = get_staff_user()
    if user is not None:
        return redirect(url_for(HOME[user.role]))
    status = status_summary(company)
    error = None
    email = ""
    code = 200
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")
        if company.status != CompanyStatus.ACTIVE.value:
            audit.record(
                "staff.login_blocked",
                actor_audience="staff",
                company_id=company.id,
                detail={"company_status": company.status},
            )
            db.session.commit()
            error = "Sign-in is not available for this company. See the status below."
            code = 403
        else:
            account = None
            if email and password:
                account = db.session.execute(
                    select(StaffUser).where(
                        StaffUser.company_id == company.id, func.lower(StaffUser.email) == email
                    )
                ).scalar_one_or_none()
            if check_credentials(account, password):
                token = start_session("staff", account.id, company.id)
                audit.record(
                    "staff.login_succeeded",
                    actor_audience="staff",
                    actor_id=account.id,
                    company_id=company.id,
                )
                db.session.commit()
                response = redirect(url_for(HOME[account.role]))
                set_auth_cookie(response, "staff", token)
                return response
            audit.record(
                "staff.login_failed",
                actor_audience="staff",
                actor_id=account.id if account else None,
                company_id=company.id,
                detail={"known_account": account is not None},
            )
            db.session.commit()
            error = "The email or password is not correct, or the account is temporarily locked."
            code = 401
    return render_template(
        "auth/login.html",
        heading=f"Sign in to {company.display_name}",
        intro="Company Admins and Receptionists sign in here.",
        action=url_for("company.login"),
        error=error,
        email=email,
        status=status,
    ), code


@bp.post("/logout")
@staff_required()
def logout():
    end_session("staff", request.cookies.get(COOKIES["staff"][0]))
    audit.record(
        "staff.logout", actor_audience="staff", actor_id=g.staff_user.id, company_id=g.company.id
    )
    db.session.commit()
    response = redirect(url_for("company.login"))
    clear_auth_cookie(response, "staff")
    return response


def workspace_context(active: str) -> dict:
    """Values every signed-in company page needs for the shared shell: menu, user, sign-out."""
    user = g.staff_user
    if user.role == StaffRole.COMPANY_ADMIN.value:
        nav = [
            {"key": "overview", "label": "Overview", "href": url_for("company.admin_home")},
            {"key": "departments", "label": "Departments", "href": url_for("directory.departments")},
            {"key": "employees", "label": "Employees", "href": url_for("directory.employees")},
        ]
    else:
        nav = [{"key": "today", "label": "Today", "href": url_for("company.reception_home")}]
    return {
        "nav_items": nav,
        "active": active,
        "user_name": user.full_name,
        "user_role": user.role_label,
        "logout_url": url_for("company.logout"),
        "company_name": g.company.display_name,
    }


def _home(page: str, title: str):
    return render_template("company/home.html", page_title=title, **workspace_context(page))


@bp.get("/app/overview")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def admin_home():
    return _home("overview", "Company overview")


@bp.get("/app/today")
@staff_required(StaffRole.RECEPTIONIST.value)
def reception_home():
    return _home("today", "Today")