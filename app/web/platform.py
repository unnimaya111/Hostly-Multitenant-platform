"""Platform Manager sign-in, application review, company governance, and account password management."""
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
    send_file,
    url_for,
)
from sqlalchemy import func, select

from app.ai.context import resolve_assistant_context
from app.ai.service import handle_assistant_request
from app.extensions import db, limiter
from app.models.accounts import (
    PlatformManager,
    StaffRole,
    StaffToken,
    StaffUser,
    TokenPurpose,
)
from app.models.assistant import AssistantScope
from app.models.company import (
    ApplicationDocument,
    ApplicationStatus,
    Company,
    CompanyApplication,
    CompanyStatus,
)
from app.models.system import AuditLog
from app.security.auth import (
    COOKIES,
    check_credentials,
    clear_auth_cookie,
    end_session,
    set_auth_cookie,
    start_session,
)
from app.security.permissions import get_platform_manager, platform_required
from app.services import audit, onboarding, staff_accounts

bp = Blueprint("platform", __name__, url_prefix="/platform")

PAGE_SIZE = 25
NAV = [
    {"key": "overview", "label": "Overview", "href": "/platform/"},
    {"key": "applications", "label": "Applications", "href": "/platform/applications"},
    {"key": "companies", "label": "Companies", "href": "/platform/companies"},
    {"key": "audit", "label": "Audit", "href": "/platform/audit"},
    {"key": "password", "label": "Password", "href": "/platform/account/password"},
]

APP_STATUS_LABELS = {
    ApplicationStatus.PENDING.value: "Pending",
    ApplicationStatus.UNDER_REVIEW.value: "Under Review",
    ApplicationStatus.INFORMATION_REQUESTED.value: "Information Requested",
    ApplicationStatus.APPROVED.value: "Approved",
    ApplicationStatus.REJECTED.value: "Rejected",
    ApplicationStatus.CANCELLED.value: "Cancelled",
}


def _when(moment) -> str:
    return moment.astimezone(UTC).strftime("%d %b %Y, %H:%M UTC") if moment else "—"


def _platform_context(active: str) -> dict:
    return {
        "shell_class": "platform",
        "nav_items": NAV,
        "active": active,
        "user_name": g.platform_manager.full_name,
        "user_role": g.platform_manager.role_label,
        "logout_url": url_for("platform.logout"),
    }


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
    waiting = (
        applications.get(ApplicationStatus.PENDING.value, 0)
        + applications.get(ApplicationStatus.UNDER_REVIEW.value, 0)
        + applications.get(ApplicationStatus.INFORMATION_REQUESTED.value, 0)
    )
    recent_applications = db.session.execute(
        select(CompanyApplication)
        .order_by(CompanyApplication.created_at.desc())
        .limit(5)
    ).scalars().all()
    recent_companies = db.session.execute(
        select(Company)
        .order_by(Company.created_at.desc())
        .limit(5)
    ).scalars().all()
    return render_template(
        "platform/overview.html",
        total_companies=sum(companies.values()),
        active_companies=companies.get(CompanyStatus.ACTIVE.value, 0),
        suspended_companies=companies.get(CompanyStatus.SUSPENDED.value, 0),
        pending_applications=applications.get(ApplicationStatus.PENDING.value, 0),
        waiting=waiting,
        recent_applications=recent_applications,
        recent_companies=recent_companies,
        status_labels=APP_STATUS_LABELS,
        when=_when,
        **_platform_context("overview"),
    )


@bp.get("/applications")
@platform_required
def applications():
    status = request.args.get("status", "all")
    valid_statuses = {s.value for s in ApplicationStatus}
    if status != "all" and status not in valid_statuses:
        status = "all"
    page = max(1, request.args.get("page", type=int) or 1)

    stmt = select(CompanyApplication).order_by(CompanyApplication.created_at.desc())
    count_stmt = select(func.count(CompanyApplication.id))
    if status != "all":
        stmt = stmt.where(CompanyApplication.status == status)
        count_stmt = count_stmt.where(CompanyApplication.status == status)

    total = db.session.execute(count_stmt).scalar_one()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    rows = db.session.execute(stmt.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)).scalars().all()
    logo_app_ids = set()
    if rows:
        logo_app_ids = set(
            db.session.scalars(
                select(ApplicationDocument.application_id).where(
                    ApplicationDocument.application_id.in_([row.id for row in rows]),
                    ApplicationDocument.doc_type == "company_logo",
                )
            ).all()
        )
    return render_template(
        "platform/applications.html",
        rows=rows,
        logo_app_ids=logo_app_ids,
        status=status,
        status_options=[("all", "All")] + [(s.value, APP_STATUS_LABELS[s.value]) for s in ApplicationStatus],
        status_labels=APP_STATUS_LABELS,
        page=page,
        pages=pages,
        total=total,
        when=_when,
        **_platform_context("applications"),
    )


def _application_or_404(application_id) -> CompanyApplication:
    app_row = db.session.get(CompanyApplication, application_id)
    if app_row is None:
        abort(404)
    return app_row


def _render_application_detail(
    application: CompanyApplication,
    *,
    one_time_link: tuple[str, str] | None = None,
    error: str | None = None,
    reject_step: bool = False,
    reject_reason: str = "",
    code: int = 200,
):
    admin_email = db.session.execute(
        select(StaffUser.email)
        .where(
            StaffUser.company_id == application.company_id,
            StaffUser.role == StaffRole.COMPANY_ADMIN.value,
        )
        .order_by(StaffUser.created_at.asc())
        .limit(1)
    ).scalar_one_or_none()
    response = make_response(
        render_template(
            "platform/application_detail.html",
            application=application,
            company=application.company,
            admin_email=admin_email,
            documents=application.supporting_documents,
            logo_doc=application.logo_document,
            cover_doc=application.cover_document,
            reviews=application.reviews,
            status_labels=APP_STATUS_LABELS,
            can_decide=application.status in onboarding.ACTIVE_APPLICATION_STATES,
            can_start_review=application.status == ApplicationStatus.PENDING.value,
            one_time_link=one_time_link,
            error=error,
            reject_step=reject_step,
            reject_reason=reject_reason,
            when=_when,
            **_platform_context("applications"),
        ),
        code,
    )
    if one_time_link is not None:
        staff_accounts.no_store(response)
    return response


@bp.get("/applications/<uuid:application_id>")
@platform_required
def application_detail(application_id):
    return _render_application_detail(_application_or_404(application_id))


@bp.post("/applications/<uuid:application_id>/review")
@platform_required
def application_start_review(application_id):
    application = _application_or_404(application_id)
    err = onboarding.start_review(application, g.platform_manager)
    flash(err or "Application moved to Under Review.", "error" if err else "success")
    return redirect(url_for("platform.application_detail", application_id=application.id))


@bp.post("/applications/<uuid:application_id>/approve")
@platform_required
def application_approve(application_id):
    application = _application_or_404(application_id)
    raw_invite, err = onboarding.approve_application(application, g.platform_manager)
    if err:
        flash(err, "error")
        return redirect(url_for("platform.application_detail", application_id=application.id))
    flash("Application approved and company workspace activated.", "success")
    if raw_invite is None:
        return redirect(url_for("platform.application_detail", application_id=application.id))
    invite_url = url_for(
        "company.accept_invite",
        slug=application.company.slug,
        token=raw_invite,
        _external=True,
    )
    return _render_application_detail(
        application,
        one_time_link=("First Company Admin invitation link (72 hours, shown once)", invite_url),
    )


@bp.post("/applications/<uuid:application_id>/request-info")
@platform_required
def application_request_info(application_id):
    application = _application_or_404(application_id)
    raw_token, err = onboarding.request_information(
        application, g.platform_manager, request.form.get("message")
    )
    if err:
        return _render_application_detail(application, error=err, code=422)
    response_url = url_for("public.respond_info_request", token=raw_token, _external=True)
    flash("Additional information requested.", "success")
    return _render_application_detail(
        application,
        one_time_link=("Private one-time response link (7 days, shown once)", response_url),
    )


@bp.get("/applications/<uuid:application_id>/reject")
@platform_required
def application_reject_confirm(application_id):
    application = _application_or_404(application_id)
    if application.status not in onboarding.ACTIVE_APPLICATION_STATES:
        flash("This application can no longer be rejected.", "error")
        return redirect(url_for("platform.application_detail", application_id=application.id))
    return _render_application_detail(application, reject_step=True)


@bp.post("/applications/<uuid:application_id>/reject")
@platform_required
def application_reject(application_id):
    application = _application_or_404(application_id)
    reason = request.form.get("reason", "")
    err = onboarding.reject_application(application, g.platform_manager, reason)
    if err:
        return _render_application_detail(
            application, error=err, reject_step=True, reject_reason=reason, code=422
        )
    flash("Application was rejected.", "success")
    return redirect(url_for("platform.application_detail", application_id=application.id))


@bp.post("/applications/<uuid:application_id>/cancel")
@platform_required
def application_cancel(application_id):
    application = _application_or_404(application_id)
    err = onboarding.cancel_application(application, g.platform_manager, request.form.get("reason"))
    flash(err or "Application was cancelled.", "error" if err else "success")
    return redirect(url_for("platform.application_detail", application_id=application.id))


@bp.get("/applications/<uuid:application_id>/documents/<uuid:document_id>")
@platform_required
def application_document_download(application_id, document_id):
    application = _application_or_404(application_id)
    doc = db.session.execute(
        select(ApplicationDocument).where(
            ApplicationDocument.id == document_id,
            ApplicationDocument.application_id == application.id,
            ApplicationDocument.company_id == application.company_id,
        )
    ).scalar_one_or_none()
    if doc is None:
        abort(404)
    path = onboarding.resolve_document_file(doc)
    if path is None:
        abort(404)
    audit.record(
        "application.document_downloaded",
        actor_audience="platform",
        actor_id=g.platform_manager.id,
        company_id=application.company_id,
        target_type="application_document",
        target_id=doc.id,
        detail={"doc_type": doc.doc_type, "reference": application.reference},
    )
    db.session.commit()
    response = make_response(
        send_file(
            path,
            mimetype=doc.content_type,
            as_attachment=True,
            download_name=doc.original_filename,
        )
    )
    return staff_accounts.no_store(response)


PREVIEW_CONTENT_TYPES = {"application/pdf", "image/png", "image/jpeg", "image/webp"}
PREVIEW_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


@bp.get("/applications/<uuid:application_id>/documents/<uuid:document_id>/preview")
@platform_required
def application_document_preview(application_id, document_id):
    application = _application_or_404(application_id)
    doc = db.session.execute(
        select(ApplicationDocument).where(
            ApplicationDocument.id == document_id,
            ApplicationDocument.application_id == application.id,
            ApplicationDocument.company_id == application.company_id,
        )
    ).scalar_one_or_none()
    if doc is None:
        abort(404)
    if doc.content_type not in PREVIEW_CONTENT_TYPES:
        abort(415)
    path = onboarding.resolve_document_file(doc)
    if path is None:
        abort(404)
    audit.record(
        "application.document_previewed",
        actor_audience="platform",
        actor_id=g.platform_manager.id,
        company_id=application.company_id,
        target_type="application_document",
        target_id=doc.id,
        detail={"doc_type": doc.doc_type, "reference": application.reference},
    )
    db.session.commit()
    response = make_response(
        send_file(
            path,
            mimetype=doc.content_type,
            as_attachment=False,
            download_name=doc.original_filename,
        )
    )
    response.headers["Content-Security-Policy"] = PREVIEW_CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    return staff_accounts.no_store(response)


@bp.get("/applications/<uuid:application_id>/branding/<any(logo, cover):kind>")
@platform_required
def application_branding_asset(application_id, kind: str):
    application = _application_or_404(application_id)
    doc_type = "company_logo" if kind == "logo" else "company_cover"
    doc = db.session.execute(
        select(ApplicationDocument).where(
            ApplicationDocument.application_id == application.id,
            ApplicationDocument.company_id == application.company_id,
            ApplicationDocument.doc_type == doc_type,
        )
    ).scalar_one_or_none()
    if doc is None or doc.content_type not in {"image/png", "image/jpeg", "image/webp"}:
        abort(404)
    path = onboarding.resolve_document_file(doc)
    if path is None:
        abort(404)
    response = make_response(
        send_file(
            path,
            mimetype=doc.content_type,
            as_attachment=False,
            download_name=doc.original_filename,
        )
    )
    response.headers["Content-Security-Policy"] = PREVIEW_CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    return staff_accounts.no_store(response)


@bp.get("/companies")
@platform_required
def companies():
    status = request.args.get("status", "all")
    valid = {s.value for s in CompanyStatus}
    if status != "all" and status not in valid:
        status = "all"
    page = max(1, request.args.get("page", type=int) or 1)
    stmt = select(Company).order_by(Company.created_at.desc())
    count_stmt = select(func.count(Company.id))
    if status != "all":
        stmt = stmt.where(Company.status == status)
        count_stmt = count_stmt.where(Company.status == status)
    total = db.session.execute(count_stmt).scalar_one()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    rows = db.session.execute(stmt.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)).scalars().all()
    return render_template(
        "platform/companies.html",
        rows=rows,
        status=status,
        status_options=[("all", "All")] + [(s.value, s.value.title()) for s in CompanyStatus],
        page=page,
        pages=pages,
        total=total,
        when=_when,
        **_platform_context("companies"),
    )


def _company_or_404(company_id) -> Company:
    company = db.session.get(Company, company_id)
    if company is None:
        abort(404)
    return company


def _render_company_detail(
    company: Company,
    *,
    one_time_link: tuple[str, str] | None = None,
    form: dict | None = None,
    errors: dict | None = None,
    code: int = 200,
):
    # D2 RLS allows Platform Manager to read only company_admin rows and tokens.
    admins = db.session.execute(
        select(StaffUser)
        .where(
            StaffUser.company_id == company.id,
            StaffUser.role == StaffRole.COMPANY_ADMIN.value,
        )
        .order_by(StaffUser.created_at.asc())
    ).scalars().all()
    open_invites = db.session.execute(
        select(StaffToken)
        .where(
            StaffToken.company_id == company.id,
            StaffToken.purpose == TokenPurpose.INVITE.value,
            StaffToken.used_at.is_(None),
            StaffToken.revoked_at.is_(None),
        )
        .order_by(StaffToken.created_at.desc())
    ).scalars().all()
    invite_by_user = {tok.staff_user_id: tok for tok in open_invites}
    response = make_response(
        render_template(
            "platform/company_detail.html",
            company=company,
            admins=admins,
            invite_by_user=invite_by_user,
            one_time_link=one_time_link,
            form=form or {},
            errors=errors or {},
            when=_when,
            **_platform_context("companies"),
        ),
        code,
    )
    if one_time_link is not None:
        staff_accounts.no_store(response)
    return response


@bp.get("/companies/<uuid:company_id>")
@platform_required
def company_detail(company_id):
    return _render_company_detail(_company_or_404(company_id))


@bp.post("/companies/<uuid:company_id>/suspend")
@platform_required
def company_suspend(company_id):
    company = _company_or_404(company_id)
    err = onboarding.suspend_company(company, g.platform_manager, request.form.get("reason"))
    flash(err or "Company suspended and active staff sessions revoked.", "error" if err else "success")
    return redirect(url_for("platform.company_detail", company_id=company.id))


@bp.post("/companies/<uuid:company_id>/reactivate")
@platform_required
def company_reactivate(company_id):
    company = _company_or_404(company_id)
    err = onboarding.reactivate_company(company, g.platform_manager)
    flash(err or "Company reactivated. Staff must sign in again.", "error" if err else "success")
    return redirect(url_for("platform.company_detail", company_id=company.id))


@bp.post("/companies/<uuid:company_id>/admins/invite")
@platform_required
def company_admin_invite(company_id):
    company = _company_or_404(company_id)
    admin_user, raw_token, errors = staff_accounts.invite_staff_member(
        company,
        role=StaffRole.COMPANY_ADMIN,
        full_name=request.form.get("full_name"),
        email=request.form.get("email"),
        actor_audience="platform",
        actor_id=g.platform_manager.id,
    )
    if errors or admin_user is None:
        return _render_company_detail(
            company,
            form={"full_name": request.form.get("full_name", ""), "email": request.form.get("email", "")},
            errors=errors,
            code=422,
        )
    invite_url = url_for("company.accept_invite", slug=company.slug, token=raw_token, _external=True)
    flash(f"Invitation created for {admin_user.full_name}.", "success")
    return _render_company_detail(
        company,
        one_time_link=("Company Admin invitation link (72 hours, shown once)", invite_url),
    )


@bp.post("/companies/<uuid:company_id>/admins/<uuid:user_id>/disable")
@platform_required
def company_admin_disable(company_id, user_id):
    company = _company_or_404(company_id)
    admin_user = db.session.execute(
        select(StaffUser).where(
            StaffUser.company_id == company.id,
            StaffUser.id == user_id,
            StaffUser.role == StaffRole.COMPANY_ADMIN.value,
        )
    ).scalar_one_or_none()
    if admin_user is None:
        abort(404)
    err = staff_accounts.disable_staff_account(
        company, admin_user, actor_audience="platform", actor_id=g.platform_manager.id
    )
    flash(err or "Company Admin account disabled and sessions revoked.", "error" if err else "success")
    return redirect(url_for("platform.company_detail", company_id=company.id))


@bp.post("/companies/<uuid:company_id>/admins/<uuid:user_id>/reset")
@platform_required
def company_admin_reset(company_id, user_id):
    company = _company_or_404(company_id)
    admin_user = db.session.execute(
        select(StaffUser).where(
            StaffUser.company_id == company.id,
            StaffUser.id == user_id,
            StaffUser.role == StaffRole.COMPANY_ADMIN.value,
        )
    ).scalar_one_or_none()
    if admin_user is None:
        abort(404)
    raw_token, err = staff_accounts.issue_staff_reset(
        company, admin_user, actor_audience="platform", actor_id=g.platform_manager.id
    )
    if err:
        flash(err, "error")
        return redirect(url_for("platform.company_detail", company_id=company.id))
    reset_url = url_for("company.reset_password", slug=company.slug, token=raw_token, _external=True)
    flash(f"One-hour password reset link created for {admin_user.full_name}.", "success")
    return _render_company_detail(
        company,
        one_time_link=("Company Admin password reset link (1 hour, shown once)", reset_url),
    )


@bp.post("/companies/<uuid:company_id>/invitations/<uuid:token_id>/revoke")
@platform_required
def company_admin_invite_revoke(company_id, token_id):
    company = _company_or_404(company_id)
    err = staff_accounts.revoke_staff_token(
        company, token_id, actor_audience="platform", actor_id=g.platform_manager.id
    )
    flash(err or "Invitation link revoked.", "error" if err else "success")
    return redirect(url_for("platform.company_detail", company_id=company.id))


@bp.get("/audit")
@platform_required
def audit_log():
    page = max(1, request.args.get("page", type=int) or 1)
    total = db.session.execute(select(func.count(AuditLog.id))).scalar_one()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    rows = db.session.execute(
        select(AuditLog).order_by(AuditLog.created_at.desc()).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    ).scalars().all()
    return render_template(
        "platform/audit.html",
        rows=rows,
        page=page,
        pages=pages,
        total=total,
        when=_when,
        **_platform_context("audit"),
    )


@bp.route("/account/password", methods=["GET", "POST"])
@platform_required
def change_password():
    errors = {}
    if request.method == "POST":
        errors = staff_accounts.change_own_password(
            "platform",
            g.platform_manager,
            g.auth_session.id,
            request.form.get("current_password", ""),
            request.form.get("new_password", ""),
            request.form.get("confirm_password", ""),
        )
        if not errors:
            flash("Password updated. Other active sessions were signed out.", "success")
            return redirect(url_for("platform.change_password"))
    return render_template(
        "platform/password.html",
        errors=errors,
        **_platform_context("password"),
    ), (422 if errors else 200)


@bp.post("/assistant/message")
@platform_required
def assistant_message():
    """Platform Manager assistant endpoint."""
    ctx = resolve_assistant_context(AssistantScope.PLATFORM.value)
    return handle_assistant_request(ctx)
