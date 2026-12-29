"""Platform Manager sign-in, application review, company governance, and account password management."""
import uuid
from datetime import UTC, date, datetime, time, timedelta

from flask import (
    Blueprint,
    abort,
    flash,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload

from app.ai.context import resolve_assistant_context
from app.ai.service import handle_assistant_request
from app.extensions import db, limiter
from app.ml.inference import get_all_task_reports, inspect_task_model
from app.ml.registry import TASK_NAMES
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
from app.services import audit, communication, onboarding, scheduling, staff_accounts
from app.services.directory import like_pattern, parse_uuid
from app.services.timefmt import (
    DEFAULT_DISPLAY_TIMEZONE,
    format_datetime_12h,
    format_friendly_datetime,
)

bp = Blueprint("platform", __name__, url_prefix="/platform")

PAGE_SIZE = 25
NAV = [
    {"group": "", "key": "overview", "label": "Dashboard", "href": "/platform/"},
    {"group": "", "key": "models", "label": "Assistant models", "href": "/platform/models"},
    {"group": "", "key": "audit", "label": "Audit log", "href": "/platform/audit"},
    {"group": "", "key": "chats", "label": "Chat history", "href": "/platform/chats"},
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
    return format_friendly_datetime(moment, DEFAULT_DISPLAY_TIMEZONE, include_tz=True)


def _when_exact(moment) -> str:
    return format_datetime_12h(moment, DEFAULT_DISPLAY_TIMEZONE, include_tz=True)


def _platform_context(active: str) -> dict:
    unread_items: list[dict] = []
    try:
        feed = communication.build_conversations_feed(
            "platform_manager",
            platform_manager=g.platform_manager,
            seen_map=session.get("seen_threads"),
        )
        unread_items = [
            {
                "id": t["id"],
                "thread_id": t["id"],
                "title": f"New message · {t.get('title') or t.get('subject') or 'Conversation'}",
                "message": t.get("preview") or "Unread message in Conversations.",
                "created_label": t.get("last_message_at") or "",
                "is_read": False,
                "href": url_for(
                    "platform.overview",
                    open_conversations="1",
                    thread=t["id"],
                    channel="company_platform",
                ),
                "mark_read_url": None,
            }
            for t in feed.get("threads", [])
            if t.get("unread")
        ]
    except (SQLAlchemyError, RuntimeError, ValueError, LookupError):
        unread_items = []
    return {
        "shell_class": "platform",
        "nav_items": NAV,
        "active": active,
        "user_name": g.platform_manager.full_name,
        "account_url": url_for("platform.change_password"),
        "user_role": g.platform_manager.role_label,
        "logout_url": url_for("platform.logout"),
        "bell_ctx": {
            "unread_count": len(unread_items),
            "items": unread_items[:10],
            "can_mark_read": False,
            "mark_all_url": None,
            "next_url": None,
        },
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


def _platform_status_summary() -> dict[str, int]:
    """Single source of truth for Platform company & application counts shared across Overview and Companies."""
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
    return {
        "total_companies": int(sum(companies.values())),
        "active_companies": int(companies.get(CompanyStatus.ACTIVE.value, 0)),
        "inactive_companies": int(companies.get(CompanyStatus.INACTIVE.value, 0)),
        "suspended_companies": int(companies.get(CompanyStatus.SUSPENDED.value, 0)),
        "cancelled_companies": int(companies.get(CompanyStatus.CANCELLED.value, 0)),
        "pending_applications": int(applications.get(ApplicationStatus.PENDING.value, 0)),
        "approved_applications": int(applications.get(ApplicationStatus.APPROVED.value, 0)),
        "waiting": int(waiting),
    }


@bp.get("/")
@platform_required
def overview():
    summary = _platform_status_summary()
    recent_applications = db.session.execute(
        select(CompanyApplication)
        .options(joinedload(CompanyApplication.company))
        .order_by(CompanyApplication.created_at.desc())
        .limit(5)
    ).scalars().all()
    recent_companies = db.session.execute(
        select(Company)
        .options(joinedload(Company.application))
        .order_by(Company.created_at.desc())
        .limit(5)
    ).scalars().all()
    return render_template(
        "platform/overview.html",
        **summary,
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
    q = " ".join((request.args.get("q") or "").split())[:100]
    status = request.args.get("status", "all")
    valid = {s.value for s in CompanyStatus}
    if status != "all" and status not in valid:
        status = "all"
    approval = request.args.get("approval", "all")
    valid_approvals = {s.value for s in ApplicationStatus}
    if approval != "all" and approval not in valid_approvals:
        approval = "all"
    page = max(1, request.args.get("page", type=int) or 1)

    stmt = (
        select(Company)
        .outerjoin(CompanyApplication, CompanyApplication.company_id == Company.id)
        .options(joinedload(Company.application))
    )
    count_stmt = (
        select(func.count(Company.id))
        .outerjoin(CompanyApplication, CompanyApplication.company_id == Company.id)
    )
    if q:
        pat = like_pattern(q)
        search_cond = or_(
            Company.display_name.ilike(pat, escape="\\"),
            Company.legal_name.ilike(pat, escape="\\"),
            Company.slug.ilike(pat, escape="\\"),
        )
        stmt = stmt.where(search_cond)
        count_stmt = count_stmt.where(search_cond)
    if status != "all":
        stmt = stmt.where(Company.status == status)
        count_stmt = count_stmt.where(Company.status == status)
    if approval != "all":
        stmt = stmt.where(CompanyApplication.status == approval)
        count_stmt = count_stmt.where(CompanyApplication.status == approval)

    total = db.session.execute(count_stmt).scalar_one()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    rows = (
        db.session.execute(
            stmt.order_by(Company.created_at.desc())
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE)
        )
        .scalars()
        .all()
    )
    summary = _platform_status_summary()
    return render_template(
        "platform/companies.html",
        rows=rows,
        summary=summary,
        q=q,
        status=status,
        approval=approval,
        filtered=bool(q or status != "all" or approval != "all"),
        status_options=[("all", "All company statuses")] + [(s.value, s.value.title()) for s in CompanyStatus],
        approval_options=[("all", "All approval states")] + [(s.value, APP_STATUS_LABELS[s.value]) for s in ApplicationStatus],
        status_labels=APP_STATUS_LABELS,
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
    schedule_summary = scheduling.company_schedule_summary(company)
    response = make_response(
        render_template(
            "platform/company_detail.html",
            company=company,
            company_app=company.application,
            status_labels=APP_STATUS_LABELS,
            admins=admins,
            invite_by_user=invite_by_user,
            schedule=schedule_summary,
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


AUDIT_CATEGORY_META = {
    "platform": ("Platform", "pill-platform"),
    "application": ("Onboarding", "pill-brass"),
    "company": ("Company", "pill"),
    "assistant": ("Assistant", "pill-assistant"),
    "ml": ("ML Models", "pill-assistant"),
    "visitor": ("Visitor", "pill-visitor"),
    "staff": ("Staff", "pill"),
    "auth": ("Security", "pill-platform"),
}
AUDIT_AUDIENCES = ("platform", "staff", "visitor", "system")
AUDIT_SENSITIVE_KEY_PARTS = ("token", "secret", "password", "hash", "api_key", "apikey")


def _audit_action_badge(action: str | None) -> tuple[str, str]:
    prefix = (action or "").split(".", 1)[0].strip().lower()
    return AUDIT_CATEGORY_META.get(prefix, ("System", "pill"))


def _safe_audit_detail(detail) -> list[tuple[str, str]]:
    if not isinstance(detail, dict):
        return []
    safe_items: list[tuple[str, str]] = []
    for k, v in detail.items():
        key_str = str(k)
        lower_k = key_str.lower()
        if any(part in lower_k for part in AUDIT_SENSITIVE_KEY_PARTS):
            safe_items.append((key_str, "[redacted]"))
        elif isinstance(v, (dict, list)):
            safe_items.append((key_str, str(v)))
        elif v is None or v == "":
            continue
        else:
            safe_items.append((key_str, str(v)))
    return safe_items


@bp.get("/audit")
@platform_required
def audit_log():
    page = max(1, request.args.get("page", type=int) or 1)
    q = (request.args.get("q") or "").strip()[:100]
    action_filter = (request.args.get("action") or "").strip()[:80]
    category_filter = (request.args.get("category") or "").strip().lower()
    audience_filter = (request.args.get("audience") or "").strip().lower()
    company_filter = (request.args.get("company_id") or "").strip()
    date_from_raw = (request.args.get("date_from") or "").strip()
    date_to_raw = (request.args.get("date_to") or "").strip()

    conditions = []
    filter_errors: list[str] = []

    if q:
        like_term = f"%{q}%"
        conditions.append(
            or_(
                AuditLog.action.ilike(like_term),
                AuditLog.target_type.ilike(like_term),
                AuditLog.target_id.ilike(like_term),
                AuditLog.ip_address.ilike(like_term),
            )
        )

    if action_filter:
        conditions.append(AuditLog.action == action_filter)

    if category_filter:
        if category_filter in AUDIT_CATEGORY_META:
            conditions.append(AuditLog.action.ilike(f"{category_filter}.%"))
        else:
            filter_errors.append("Unknown audit category filter ignored.")
            category_filter = ""

    if audience_filter:
        if audience_filter == "system":
            conditions.append(AuditLog.actor_audience.is_(None))
        elif audience_filter in AUDIT_AUDIENCES:
            conditions.append(AuditLog.actor_audience == audience_filter)
        else:
            filter_errors.append("Unknown actor audience filter ignored.")
            audience_filter = ""

    if company_filter:
        if company_filter == "none":
            conditions.append(AuditLog.company_id.is_(None))
        else:
            try:
                parsed_company_id = uuid.UUID(company_filter)
                conditions.append(AuditLog.company_id == parsed_company_id)
                company_filter = str(parsed_company_id)
            except ValueError:
                filter_errors.append("Invalid company filter ignored.")
                company_filter = ""

    if date_from_raw:
        try:
            start_day = date.fromisoformat(date_from_raw)
            conditions.append(AuditLog.created_at >= datetime.combine(start_day, time.min, tzinfo=UTC))
        except ValueError:
            filter_errors.append("Start date must use YYYY-MM-DD format.")
            date_from_raw = ""

    if date_to_raw:
        try:
            end_day = date.fromisoformat(date_to_raw)
            conditions.append(AuditLog.created_at < datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=UTC))
        except ValueError:
            filter_errors.append("End date must use YYYY-MM-DD format.")
            date_to_raw = ""

    total = db.session.execute(select(func.count(AuditLog.id)).where(*conditions)).scalar_one()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    rows = db.session.execute(
        select(AuditLog)
        .where(*conditions)
        .order_by(AuditLog.created_at.desc())
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    ).scalars().all()

    action_options = db.session.scalars(
        select(AuditLog.action).distinct().order_by(AuditLog.action.asc())
    ).all()
    company_rows = db.session.execute(
        select(Company.id, Company.display_name, Company.slug).order_by(Company.display_name.asc())
    ).all()
    company_names = {row.id: row.display_name for row in company_rows}
    company_slugs = {row.id: row.slug for row in company_rows}

    pm_ids = {row.actor_id for row in rows if row.actor_audience == "platform" and row.actor_id}
    platform_actor_names: dict[uuid.UUID, str] = {}
    if pm_ids:
        for pm_id, pm_name in db.session.execute(
            select(PlatformManager.id, PlatformManager.full_name).where(PlatformManager.id.in_(pm_ids))
        ).all():
            platform_actor_names[pm_id] = pm_name

    enriched_rows = []
    for entry in rows:
        cat_label, cat_tone = _audit_action_badge(entry.action)
        company_name = company_names.get(entry.company_id) if entry.company_id else None
        actor_name = platform_actor_names.get(entry.actor_id) if entry.actor_id else None
        enriched_rows.append(
            {
                "entry": entry,
                "action_label": audit.humanize_audit_action(entry.action),
                "category_label": cat_label,
                "category_tone": cat_tone,
                "company_name": company_name,
                "company_slug": company_slugs.get(entry.company_id) if entry.company_id else None,
                "actor_name": actor_name,
                "detail_items": _safe_audit_detail(entry.detail),
            }
        )

    active_filters = {
        "q": q,
        "action": action_filter,
        "category": category_filter,
        "audience": audience_filter,
        "company_id": company_filter,
        "date_from": date_from_raw,
        "date_to": date_to_raw,
    }
    pagination_query = {k: v for k, v in active_filters.items() if v}

    return render_template(
        "platform/audit.html",
        rows=rows,
        enriched_rows=enriched_rows,
        page=page,
        pages=pages,
        total=total,
        when=_when,
        when_exact=_when_exact,
        filters=active_filters,
        pagination_query=pagination_query,
        filter_errors=filter_errors,
        action_options=action_options,
        category_options=[(k, meta[0]) for k, meta in AUDIT_CATEGORY_META.items()],
        audience_options=AUDIT_AUDIENCES,
        company_options=company_rows,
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


@bp.get("/models")
@platform_required
def assistant_models():
    """Platform Manager inspection of verified Stage 8.5 ML models, metrics, and integrity."""
    reports = get_all_task_reports()
    return render_template(
        "platform/models.html",
        reports=reports,
        when=_when,
        **_platform_context("models"),
    )


@bp.get("/models/<task>/confusion-matrix.csv")
@platform_required
def assistant_model_confusion_csv(task: str):
    """Download the verified saved confusion matrix CSV for one trained ML task."""
    if task not in TASK_NAMES:
        abort(404)
    state = inspect_task_model(task, load_pipeline=False)
    if state.status != "ready" or state.confusion_matrix_csv_path is None:
        abort(404)
    response = make_response(
        send_file(
            state.confusion_matrix_csv_path,
            mimetype="text/csv; charset=utf-8",
            as_attachment=True,
            download_name=f"{task}-confusion-matrix.csv",
        )
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return staff_accounts.no_store(response)


@bp.post("/assistant/message")
@platform_required
def assistant_message():
    """Platform Manager assistant endpoint."""
    ctx = resolve_assistant_context(AssistantScope.PLATFORM.value)
    return handle_assistant_request(ctx)


@bp.get("/messages")
@platform_required
def messages():
    """Legacy Platform Messages URL redirects cleanly to Assistant -> Conversations."""
    return redirect(
        url_for(
            "platform.overview",
            open_conversations="1",
            thread=(request.args.get("thread") or None),
            channel="company_platform",
        )
    )


@bp.get("/chats")
@platform_required
def chats():
    """Read-only Chat history for Platform Admin."""
    threads = communication.list_platform_threads(g.platform_manager)
    selected_id = parse_uuid(request.args.get("thread"))
    selected_thread = (
        next((t for t in threads if t.id == selected_id), None)
        if selected_id
        else None
    )
    target_companies = communication.list_platform_target_companies()
    company_options = [(c["slug"], f"{c['name']} ({c['status']})") for c in target_companies]
    selected_slug = (request.args.get("company") or "").strip().lower()
    if not any(s == selected_slug for s, _lbl in company_options):
        selected_slug = company_options[0][0] if company_options else ""
    return render_template(
        "platform/messages.html",
        threads=threads,
        selected_thread=selected_thread,
        company_options=company_options,
        selected_slug=selected_slug,
        when=_when,
        **_platform_context("chats"),
    )


@bp.get("/messages/feed")
@platform_required
def messages_feed():
    feed = communication.build_conversations_feed(
        "platform_manager",
        platform_manager=g.platform_manager,
        seen_map=session.get("seen_threads"),
    )
    return jsonify(feed), 200


@bp.get("/messages/unread")
@platform_required
def messages_unread():
    unread = communication.count_unread_for_actor(
        "platform_manager",
        platform_manager=g.platform_manager,
        seen_map=session.get("seen_threads"),
    )
    return staff_accounts.no_store(make_response(jsonify(unread=unread), 200))


@bp.get("/messages/<uuid:thread_id>")
@platform_required
def messages_thread(thread_id):
    thread = communication.get_platform_thread(g.platform_manager, thread_id)
    if thread is None:
        return jsonify(error="Conversation not found."), 404
    session["seen_threads"] = communication.mark_thread_seen_in_map(
        session.get("seen_threads"), thread, viewer_role="platform_manager"
    )
    tz = (thread.company.timezone if thread.company else None) or "UTC"
    data = communication._serialize_feed_thread(
        thread,
        viewer_role="platform_manager",
        tz_name=tz,
        seen_map=session.get("seen_threads"),
        detail_url=url_for("platform.messages_thread", thread_id=thread.id),
        reply_url=url_for("platform.messages_reply", thread_id=thread.id),
        close_url=None,
        history_url=url_for("platform.chats", thread=thread.id),
    )
    return jsonify(thread=data), 200


@bp.post("/messages/start")
@platform_required
def messages_start():
    is_json = request.is_json or "application/json" in (request.headers.get("Accept") or "").lower()
    src = (request.get_json(silent=True) or {}) if request.is_json else request.form
    slug = (src.get("company_slug") or "").strip().lower()
    comp = db.session.scalar(select(Company).where(Company.slug == slug)) if slug else None
    thread, err = communication.start_platform_thread(
        g.platform_manager,
        comp,
        message_text=src.get("message"),
        subject=src.get("subject"),
    )
    if err or thread is None:
        if is_json:
            return jsonify(error=err or "Unable to start conversation."), 422
        flash(err or "Unable to start conversation.", "error")
        return redirect(url_for("platform.chats", company=slug))
    session["seen_threads"] = communication.mark_thread_seen_in_map(
        session.get("seen_threads"), thread, viewer_role="platform_manager"
    )
    if is_json:
        tz = (comp.timezone if comp else None) or "UTC"
        data = communication._serialize_feed_thread(
            thread,
            viewer_role="platform_manager",
            tz_name=tz,
            seen_map=session.get("seen_threads"),
            detail_url=url_for("platform.messages_thread", thread_id=thread.id),
            reply_url=url_for("platform.messages_reply", thread_id=thread.id),
            close_url=None,
            history_url=url_for("platform.chats", thread=thread.id),
        )
        return jsonify(thread=data), 201
    flash("Message sent to Company Admin.", "success")
    return redirect(url_for("platform.chats", thread=thread.id))


@bp.post("/messages/<uuid:thread_id>/reply")
@platform_required
def messages_reply(thread_id):
    is_json = request.is_json or "application/json" in (request.headers.get("Accept") or "").lower()
    src = (request.get_json(silent=True) or {}) if request.is_json else request.form
    updated, err = communication.reply_as_platform(
        g.platform_manager, thread_id, src.get("message")
    )
    if err or updated is None:
        if is_json:
            return jsonify(error=err or "Unable to send reply."), 422
        flash(err or "Unable to send reply.", "error")
        return redirect(url_for("platform.chats", thread=thread_id))
    session["seen_threads"] = communication.mark_thread_seen_in_map(
        session.get("seen_threads"), updated, viewer_role="platform_manager"
    )
    if is_json:
        tz = (updated.company.timezone if updated.company else None) or "UTC"
        data = communication._serialize_feed_thread(
            updated,
            viewer_role="platform_manager",
            tz_name=tz,
            seen_map=session.get("seen_threads"),
            detail_url=url_for("platform.messages_thread", thread_id=updated.id),
            reply_url=url_for("platform.messages_reply", thread_id=updated.id),
            close_url=None,
            history_url=url_for("platform.chats", thread=updated.id),
        )
        return jsonify(thread=data), 200
    flash("Reply sent.", "success")
    return redirect(url_for("platform.chats", thread=updated.id))
