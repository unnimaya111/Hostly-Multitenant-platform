"""Company Portal: staff sign-in, receptionist management, D3 activation/resets, and password change."""
from datetime import UTC

from flask import (
    Blueprint,
    abort,
    flash,
    g,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import func, select

from app.extensions import db, limiter
from app.models.accounts import StaffRole, StaffToken, StaffUser, TokenPurpose
from app.models.company import CompanyStatus
from app.models.system import AuditLog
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
from app.services import audit, staff_accounts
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
            {"group": "Daily work", "key": "overview", "label": "Overview", "href": url_for("company.admin_home")},
            {"group": "Directory", "key": "departments", "label": "Departments", "href": url_for("directory.departments")},
            {"group": "Directory", "key": "employees", "label": "Employees", "href": url_for("directory.employees")},
            {"group": "Directory", "key": "receptionists", "label": "Receptionists", "href": url_for("company.receptionists")},
            {"group": "Setup", "key": "password", "label": "Password", "href": url_for("company.change_password")},
        ]
    else:
        nav = [
            {"group": "Daily work", "key": "today", "label": "Today", "href": url_for("company.reception_home")},
            {"group": "Setup", "key": "password", "label": "Password", "href": url_for("company.change_password")},
        ]
    return {
        "nav_items": nav,
        "active": active,
        "user_name": user.full_name,
        "user_role": user.role_label,
        "logout_url": url_for("company.logout"),
        "company_name": g.company.display_name,
    }


def _when(moment) -> str:
    return moment.astimezone(UTC).strftime("%d %b %Y, %H:%M UTC") if moment else "—"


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


def _render_receptionists(
    *,
    one_time_link: tuple[str, str] | None = None,
    form: dict | None = None,
    errors: dict | None = None,
    code: int = 200,
):
    rows = db.session.execute(
        select(StaffUser)
        .where(
            StaffUser.company_id == g.company.id,
            StaffUser.role == StaffRole.RECEPTIONIST.value,
        )
        .order_by(StaffUser.created_at.asc())
    ).scalars().all()
    open_invites = db.session.execute(
        select(StaffToken)
        .where(
            StaffToken.company_id == g.company.id,
            StaffToken.purpose == TokenPurpose.INVITE.value,
            StaffToken.used_at.is_(None),
            StaffToken.revoked_at.is_(None),
        )
        .order_by(StaffToken.created_at.desc())
    ).scalars().all()
    invite_by_user = {tok.staff_user_id: tok for tok in open_invites}
    admin_notices = db.session.execute(
        select(AuditLog)
        .where(
            AuditLog.company_id == g.company.id,
            AuditLog.action == "staff.admin_invited",
        )
        .order_by(AuditLog.created_at.desc())
        .limit(10)
    ).scalars().all()
    response = make_response(
        render_template(
            "company/receptionists.html",
            rows=rows,
            invite_by_user=invite_by_user,
            admin_notices=admin_notices,
            one_time_link=one_time_link,
            form=form or {},
            errors=errors or {},
            when=_when,
            **workspace_context("receptionists"),
        ),
        code,
    )
    if one_time_link is not None:
        staff_accounts.no_store(response)
    return response


@bp.get("/app/receptionists")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionists():
    return _render_receptionists()


@bp.post("/app/receptionists/invite")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionist_invite():
    user, raw_token, errors = staff_accounts.invite_staff_member(
        g.company,
        role=StaffRole.RECEPTIONIST,
        full_name=request.form.get("full_name"),
        email=request.form.get("email"),
        actor_audience="staff",
        actor_id=g.staff_user.id,
    )
    if errors or user is None:
        return _render_receptionists(
            form={"full_name": request.form.get("full_name", ""), "email": request.form.get("email", "")},
            errors=errors,
            code=422,
        )
    invite_url = url_for("company.accept_invite", slug=g.company.slug, token=raw_token, _external=True)
    flash(f"Invitation link created for {user.full_name}.", "success")
    return _render_receptionists(
        one_time_link=("Receptionist invitation link (72 hours, shown once)", invite_url)
    )


@bp.post("/app/receptionists/invitations/<uuid:token_id>/revoke")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionist_invite_revoke(token_id):
    tok = db.session.execute(
        select(StaffToken, StaffUser)
        .join(StaffUser, StaffToken.staff_user_id == StaffUser.id)
        .where(
            StaffToken.company_id == g.company.id,
            StaffToken.id == token_id,
            StaffUser.company_id == g.company.id,
            StaffUser.role == StaffRole.RECEPTIONIST.value,
        )
    ).first()
    if tok is None:
        abort(404)
    err = staff_accounts.revoke_staff_token(
        g.company, token_id, actor_audience="staff", actor_id=g.staff_user.id
    )
    flash(err or "Invitation revoked.", "error" if err else "success")
    return redirect(url_for("company.receptionists"))


def _receptionist_or_404(user_id) -> StaffUser:
    user = db.session.execute(
        select(StaffUser).where(
            StaffUser.company_id == g.company.id,
            StaffUser.id == user_id,
            StaffUser.role == StaffRole.RECEPTIONIST.value,
        )
    ).scalar_one_or_none()
    if user is None:
        abort(404)
    return user


@bp.post("/app/receptionists/<uuid:user_id>/disable")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionist_disable(user_id):
    user = _receptionist_or_404(user_id)
    err = staff_accounts.disable_staff_account(
        g.company, user, actor_audience="staff", actor_id=g.staff_user.id
    )
    flash(err or "Receptionist disabled and active sessions revoked.", "error" if err else "success")
    return redirect(url_for("company.receptionists"))


@bp.post("/app/receptionists/<uuid:user_id>/reset")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionist_reset(user_id):
    user = _receptionist_or_404(user_id)
    raw_token, err = staff_accounts.issue_staff_reset(
        g.company, user, actor_audience="staff", actor_id=g.staff_user.id
    )
    if err:
        flash(err, "error")
        return redirect(url_for("company.receptionists"))
    reset_url = url_for("company.reset_password", slug=g.company.slug, token=raw_token, _external=True)
    flash(f"One-hour password reset link created for {user.full_name}.", "success")
    return _render_receptionists(
        one_time_link=("Receptionist password reset link (1 hour, shown once)", reset_url)
    )


@bp.route("/invite/<token>", methods=["GET", "POST"])
@limiter.limit("20 per hour", methods=["POST"])
def accept_invite(token: str):
    """D3 single-use 72-hour staff invitation activation."""
    company = g.company
    if request.method == "GET":
        tok, staff_user = staff_accounts.lookup_valid_staff_token(
            company, token, TokenPurpose.INVITE
        )
        valid = tok is not None and staff_user is not None
        response = make_response(
            render_template(
                "company/token_form.html",
                heading="Accept your invitation",
                intro=(
                    f"Set your password to join {company.display_name} as {staff_user.role_label}."
                    if valid
                    else "This invitation link is invalid, expired, or has already been used."
                ),
                action=url_for("company.accept_invite", slug=company.slug, token=token),
                submit_label="Activate account",
                invalid_token=not valid,
                errors={},
            ),
            200 if valid else 404,
        )
        return staff_accounts.no_store(response)

    staff_user, session_token, errors = staff_accounts.activate_invitation(
        company,
        token,
        request.form.get("password", ""),
        request.form.get("confirm_password", ""),
    )
    if errors or staff_user is None or session_token is None:
        return staff_accounts.no_store(
            make_response(
                render_template(
                    "company/token_form.html",
                    heading="Accept your invitation",
                    intro=f"Set your password to join {company.display_name}.",
                    action=url_for("company.accept_invite", slug=company.slug, token=token),
                    submit_label="Activate account",
                    invalid_token="_form" in errors,
                    errors=errors,
                ),
                404 if "_form" in errors else 422,
            )
        )
    response = redirect(url_for(HOME[staff_user.role]))
    set_auth_cookie(response, "staff", session_token)
    return staff_accounts.no_store(response)


@bp.route("/reset/<token>", methods=["GET", "POST"])
@limiter.limit("20 per hour", methods=["POST"])
def reset_password(token: str):
    """Single-use 1-hour staff password reset."""
    company = g.company
    if request.method == "GET":
        tok, staff_user = staff_accounts.lookup_valid_staff_token(
            company, token, TokenPurpose.RESET
        )
        valid = tok is not None and staff_user is not None
        response = make_response(
            render_template(
                "company/token_form.html",
                heading="Reset your password",
                intro=(
                    f"Choose a new password for {staff_user.email} at {company.display_name}."
                    if valid
                    else "This reset link is invalid, expired, or has already been used."
                ),
                action=url_for("company.reset_password", slug=company.slug, token=token),
                submit_label="Set new password",
                invalid_token=not valid,
                errors={},
            ),
            200 if valid else 404,
        )
        return staff_accounts.no_store(response)

    staff_user, errors = staff_accounts.complete_reset(
        company,
        token,
        request.form.get("password", ""),
        request.form.get("confirm_password", ""),
    )
    if errors or staff_user is None:
        return staff_accounts.no_store(
            make_response(
                render_template(
                    "company/token_form.html",
                    heading="Reset your password",
                    intro=f"Choose a new password for {company.display_name}.",
                    action=url_for("company.reset_password", slug=company.slug, token=token),
                    submit_label="Set new password",
                    invalid_token="_form" in errors,
                    errors=errors,
                ),
                404 if "_form" in errors else 422,
            )
        )
    flash("Your password was reset. Please sign in with your new password.", "success")
    return staff_accounts.no_store(redirect(url_for("company.login")))


@bp.route("/app/account/password", methods=["GET", "POST"])
@staff_required()
def change_password():
    errors = {}
    if request.method == "POST":
        errors = staff_accounts.change_own_password(
            "staff",
            g.staff_user,
            g.auth_session.id,
            request.form.get("current_password", ""),
            request.form.get("new_password", ""),
            request.form.get("confirm_password", ""),
            company_id=g.company.id,
        )
        if not errors:
            flash("Password updated. Other active sessions were signed out.", "success")
            return redirect(url_for("company.change_password"))
    return render_template(
        "company/password.html",
        errors=errors,
        **workspace_context("password"),
    ), (422 if errors else 200)