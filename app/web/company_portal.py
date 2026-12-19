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
from app.models.accounts import AccountStatus, StaffRole, StaffToken, StaffUser, TokenPurpose
from app.models.company import ApplicationReview, CompanyStatus, ReviewAction
from app.models.directory import Department, Employee
from app.models.system import AuditLog
from app.security.auth import (
    COOKIES,
    check_credentials,
    clear_auth_cookie,
    end_session,
    set_auth_cookie,
    start_session,
)
from app.security.permissions import get_staff_user, onboarding_required, staff_required
from app.security.tenancy import resolve_company
from app.services import audit, onboarding, staff_accounts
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
    user = get_staff_user(allow_inactive=True)
    if user is not None:
        if company.status == CompanyStatus.ACTIVE.value:
            return redirect(url_for(HOME[user.role]))
        return redirect(url_for("company.onboarding_dashboard"))
    status = status_summary(company)
    error = None
    email = ""
    submitted_code = company.slug
    requested_role = request.args.get("role", "")
    active_role = (
        StaffRole.RECEPTIONIST.value
        if requested_role == StaffRole.RECEPTIONIST.value and company.status == CompanyStatus.ACTIVE.value
        else StaffRole.COMPANY_ADMIN.value
    )
    code = 200
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")
        has_code_field = "company_code" in request.form
        if has_code_field:
            submitted_code = (request.form.get("company_code") or "").strip().lower()[:63]
        has_role_field = "login_role" in request.form
        login_role = request.form.get("login_role", "") if has_role_field else None
        if login_role in (StaffRole.COMPANY_ADMIN.value, StaffRole.RECEPTIONIST.value):
            active_role = (
                login_role
                if company.status == CompanyStatus.ACTIVE.value
                else StaffRole.COMPANY_ADMIN.value
            )

        if company.status in (CompanyStatus.SUSPENDED.value, CompanyStatus.CANCELLED.value):
            audit.record(
                "staff.login_blocked",
                actor_audience="staff",
                company_id=company.id,
                detail={"company_status": company.status},
            )
            db.session.commit()
            error = "Sign-in is not available for this company. See the status below."
            code = 403
        elif has_code_field and submitted_code != company.slug:
            audit.record(
                "staff.login_failed",
                actor_audience="staff",
                company_id=company.id,
                detail={"known_account": False, "reason": "company_code_mismatch"},
            )
            db.session.commit()
            error = "The company code, email, or password is not correct, or the account is temporarily locked."
            code = 401
        elif has_role_field and login_role not in (
            StaffRole.COMPANY_ADMIN.value,
            StaffRole.RECEPTIONIST.value,
        ):
            audit.record(
                "staff.login_failed",
                actor_audience="staff",
                company_id=company.id,
                detail={"known_account": False, "reason": "invalid_login_role"},
            )
            db.session.commit()
            error = "Select Company Admin Login or Receptionist Login and try again."
            code = 401
        elif (
            company.status == CompanyStatus.INACTIVE.value
            and login_role == StaffRole.RECEPTIONIST.value
        ):
            audit.record(
                "staff.login_blocked",
                actor_audience="staff",
                company_id=company.id,
                detail={"company_status": company.status, "selected_role": StaffRole.RECEPTIONIST.value},
            )
            db.session.commit()
            error = "Receptionist sign-in is not available until this company is approved."
            code = 403
        else:
            account = None
            if email and password:
                account = db.session.execute(
                    select(StaffUser).where(
                        StaffUser.company_id == company.id, func.lower(StaffUser.email) == email
                    )
                ).scalar_one_or_none()
            if (
                company.status == CompanyStatus.INACTIVE.value
                and account is not None
                and account.role != StaffRole.COMPANY_ADMIN.value
            ):
                audit.record(
                    "staff.login_blocked",
                    actor_audience="staff",
                    company_id=company.id,
                    detail={"company_status": company.status},
                )
                db.session.commit()
                error = "Sign-in is not available until this company is approved."
                code = 403
            elif check_credentials(account, password):
                if login_role is not None and account.role != login_role:
                    audit.record(
                        "staff.login_failed",
                        actor_audience="staff",
                        actor_id=account.id,
                        company_id=company.id,
                        detail={
                            "known_account": True,
                            "reason": "role_mismatch",
                            "selected_role": login_role,
                        },
                    )
                    db.session.commit()
                    error = "The company code, email, password, or selected login role is not correct, or the account is temporarily locked."
                    code = 401
                else:
                    token = start_session("staff", account.id, company.id)
                    audit.record(
                        "staff.login_succeeded",
                        actor_audience="staff",
                        actor_id=account.id,
                        company_id=company.id,
                    )
                    db.session.commit()
                    dest = (
                        url_for(HOME[account.role])
                        if company.status == CompanyStatus.ACTIVE.value
                        else url_for("company.onboarding_dashboard")
                    )
                    response = redirect(dest)
                    set_auth_cookie(response, "staff", token)
                    return response
            else:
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
        "company/login.html",
        company=company,
        heading=f"Sign in to {company.display_name}",
        intro=(
            "Choose Company Admin Login or Receptionist Login below."
            if company.status == CompanyStatus.ACTIVE.value
            else "Company Admins sign in here to manage onboarding."
        ),
        action=url_for("company.login"),
        error=error,
        email=email,
        submitted_code=submitted_code,
        active_role=active_role,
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


@bp.post("/onboarding/logout")
@onboarding_required
def onboarding_logout():
    end_session("staff", request.cookies.get(COOKIES["staff"][0]))
    audit.record(
        "staff.logout", actor_audience="staff", actor_id=g.staff_user.id, company_id=g.company.id
    )
    db.session.commit()
    response = redirect(url_for("company.login"))
    clear_auth_cookie(response, "staff")
    return response


def _onboarding_context() -> dict:
    return {
        "nav_items": [
            {
                "group": "Onboarding",
                "key": "onboarding",
                "label": "Registration",
                "href": url_for("company.onboarding_dashboard"),
            }
        ],
        "active": "onboarding",
        "user_name": g.staff_user.full_name,
        "user_role": g.staff_user.role_label,
        "logout_url": url_for("company.onboarding_logout"),
        "company_name": g.company.display_name,
    }


@bp.get("/onboarding")
@onboarding_required
def onboarding_dashboard():
    company = g.company
    application = company.application
    documents = application.documents if application else []
    status = status_summary(company)
    rejection_date = None
    if application and application.status == "rejected":
        rej_review = db.session.execute(
            select(ApplicationReview)
            .where(
                ApplicationReview.application_id == application.id,
                ApplicationReview.action == ReviewAction.REJECTED.value,
            )
            .order_by(ApplicationReview.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        rejection_date = application.decided_at or (rej_review.created_at if rej_review else None)

    sub_state = "Pending"
    sub_done = False
    if application is not None:
        if application.status == "rejected":
            sub_state = "Rejected"
        elif application.status == "cancelled":
            sub_state = "Cancelled"
        elif application.status == "information_requested":
            sub_state = "Information requested"
        elif application.status == "under_review":
            sub_state = "Under review"
            sub_done = True
        else:
            sub_state = "Submitted"
            sub_done = True

    progress_steps = [
        {"label": "Initial registration completed", "done": True, "state": "Done"},
        {"label": "Detailed company information", "done": application is not None, "state": "Done" if application else "Pending"},
        {
            "label": "Department selection",
            "done": bool(application and application.proposed_departments),
            "state": "Done" if (application and application.proposed_departments) else "Pending",
        },
        {"label": "Supporting documents", "done": bool(documents), "state": "Done" if documents else "Pending"},
        {"label": "Submission for approval", "done": sub_done, "state": sub_state},
    ]

    return render_template(
        "company/onboarding.html",
        company=company,
        application=application,
        status=status,
        documents=documents,
        rejection_date=rejection_date,
        progress_steps=progress_steps,
        staff_user=g.staff_user,
        when=_when,
        **_onboarding_context(),
    )


@bp.route("/onboarding/complete", methods=["GET", "POST"])
@onboarding_required
def onboarding_complete():
    company = g.company
    if company.application is not None:
        return redirect(url_for("company.onboarding_dashboard"))
    errors = {}
    selected_departments = []
    if request.method == "POST":
        form = dict(request.form)
        selected_departments = request.form.getlist("departments")
        result, errors = onboarding.submit_detailed_application(
            company,
            g.staff_user,
            request.form,
            request.files.get("document"),
            logo_file=request.files.get("logo"),
            cover_file=request.files.get("cover"),
        )
        if not errors and result is not None:
            flash(
                f"Registration submitted for review (Reference: {result['reference']}).",
                "success",
            )
            return redirect(url_for("company.onboarding_dashboard"))
    else:
        form = {
            "legal_name": company.legal_name,
            "display_name": company.display_name,
            "rep_email": g.staff_user.email,
        }
    return render_template(
        "company/onboarding_complete.html",
        company=company,
        form=form,
        selected_departments=selected_departments,
        departments_list=onboarding.PREDEFINED_DEPARTMENTS,
        type_options=onboarding.COMPANY_TYPE_OPTIONS,
        industry_options=onboarding.INDUSTRY_OPTIONS,
        errors=errors,
        **_onboarding_context(),
    ), (422 if errors else 200)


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


@bp.get("/app/overview")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def admin_home():
    cid = g.company.id
    dept_total = db.session.execute(
        select(func.count(Department.id)).where(Department.company_id == cid)
    ).scalar_one()
    dept_active = db.session.execute(
        select(func.count(Department.id)).where(Department.company_id == cid, Department.is_active.is_(True))
    ).scalar_one()
    emp_total = db.session.execute(
        select(func.count(Employee.id)).where(Employee.company_id == cid)
    ).scalar_one()
    emp_active = db.session.execute(
        select(func.count(Employee.id)).where(Employee.company_id == cid, Employee.is_active.is_(True))
    ).scalar_one()
    rec_total = db.session.execute(
        select(func.count(StaffUser.id)).where(
            StaffUser.company_id == cid, StaffUser.role == StaffRole.RECEPTIONIST.value
        )
    ).scalar_one()
    rec_active = db.session.execute(
        select(func.count(StaffUser.id)).where(
            StaffUser.company_id == cid,
            StaffUser.role == StaffRole.RECEPTIONIST.value,
            StaffUser.status == AccountStatus.ACTIVE.value,
        )
    ).scalar_one()
    rec_pending = db.session.execute(
        select(func.count(StaffUser.id)).where(
            StaffUser.company_id == cid,
            StaffUser.role == StaffRole.RECEPTIONIST.value,
            StaffUser.status == AccountStatus.PENDING.value,
        )
    ).scalar_one()
    return render_template(
        "company/home.html",
        page_title=f"{g.company.display_name} overview",
        company=g.company,
        application=g.company.application,
        is_admin=True,
        counts={
            "dept_total": dept_total,
            "dept_active": dept_active,
            "emp_total": emp_total,
            "emp_active": emp_active,
            "rec_total": rec_total,
            "rec_active": rec_active,
            "rec_pending": rec_pending,
        },
        when=_when,
        **workspace_context("overview"),
    )


@bp.get("/app/today")
@staff_required(StaffRole.RECEPTIONIST.value)
def reception_home():
    return render_template(
        "company/home.html",
        page_title="Today",
        company=g.company,
        application=None,
        is_admin=False,
        counts=None,
        when=_when,
        **workspace_context("today"),
    )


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