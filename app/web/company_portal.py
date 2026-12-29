"""Company Portal: staff sign-in, receptionist management, D3 activation/resets, and password change."""
from datetime import UTC, date, datetime, timedelta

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
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload

from app.ai.context import resolve_assistant_context
from app.ai.service import (
    VISIBILITY_OPTIONS,
    create_knowledge_item,
    get_company_knowledge_item,
    handle_assistant_request,
    list_company_knowledge,
    toggle_knowledge_item,
    update_knowledge_item,
)
from app.extensions import db, limiter
from app.ml.inference import predict_sentiment
from app.models.accounts import AccountStatus, StaffRole, StaffUser, TokenPurpose
from app.models.appointments import Appointment, AppointmentStatus
from app.models.assistant import AssistantScope, KnowledgeVisibility
from app.models.communication import CommunicationChannel
from app.models.company import ApplicationReview, CompanyStatus, ReviewAction
from app.models.directory import Department, Employee
from app.models.recruitment import RecruitmentApplicationStatus, VacancyStatus
from app.models.system import AuditLog
from app.models.visits import Visit, VisitStatus, VisitType
from app.security.auth import (
    COOKIES,
    check_credentials,
    clear_auth_cookie,
    end_session,
    set_auth_cookie,
    start_session,
)
from app.security.permissions import (
    get_staff_user,
    onboarding_required,
    recruitment_required,
    staff_required,
)
from app.security.tenancy import resolve_company
from app.services import (
    appointments,
    audit,
    communication,
    directory,
    locations,
    onboarding,
    recruitment,
    scheduling,
    staff_accounts,
    visits,
)
from app.services.directory import parse_uuid
from app.services.onboarding import status_summary
from app.services.timefmt import (
    DEFAULT_DISPLAY_TIMEZONE,
    _resolve_tz,
    format_date_readable,
    format_date_short,
    format_datetime_12h,
    format_friendly_datetime,
)

GENERIC_LOGIN_ERROR = (
    "The company code, credentials, or sign-in option is not correct, "
    "or the account is temporarily locked."
)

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
        if company.status != CompanyStatus.ACTIVE.value:
            return redirect(url_for("company.onboarding_dashboard"))
        if user.role == StaffRole.COMPANY_ADMIN.value and getattr(user, "must_change_password", False):
            return redirect(url_for("company.change_password"))
        return redirect(url_for(HOME[user.role]))
    status = status_summary(company)
    error = None
    email = ""
    login_id = ""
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
        login_id = request.form.get("login_id", "").strip().lower()[:64]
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
            error = GENERIC_LOGIN_ERROR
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
            error = GENERIC_LOGIN_ERROR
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
            use_login_id = login_role == StaffRole.RECEPTIONIST.value or (
                login_role is None and "login_id" in request.form
            )
            if use_login_id:
                if login_id and password:
                    account = db.session.execute(
                        select(StaffUser).where(
                            StaffUser.company_id == company.id,
                            func.lower(StaffUser.login_id) == login_id,
                        )
                    ).scalar_one_or_none()
            elif email and password:
                account = db.session.execute(
                    select(StaffUser).where(
                        StaffUser.company_id == company.id,
                        func.lower(StaffUser.email) == email,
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
                    error = GENERIC_LOGIN_ERROR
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
                    if company.status != CompanyStatus.ACTIVE.value:
                        dest = url_for("company.onboarding_dashboard")
                    elif (
                        account.role == StaffRole.COMPANY_ADMIN.value
                        and getattr(account, "must_change_password", False)
                    ):
                        dest = url_for("company.change_password")
                    else:
                        dest = url_for(HOME[account.role])
                    response = redirect(dest)
                    set_auth_cookie(response, "staff", token)
                    return response
            else:
                audit.record(
                    "staff.login_failed",
                    actor_audience="staff",
                    actor_id=account.id if account else None,
                    company_id=company.id,
                    detail={
                        "known_account": account is not None,
                        "login_mode": "login_id" if use_login_id else "email",
                    },
                )
                db.session.commit()
                error = GENERIC_LOGIN_ERROR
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
        login_id=login_id,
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


def _empty_bell_ctx() -> dict:
    return {
        "unread_count": 0,
        "items": [],
        "can_mark_read": False,
        "mark_all_url": None,
        "next_url": None,
    }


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
        "bell_ctx": _empty_bell_ctx(),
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
    staffing_rows = [{"department": "", "employees_needed": 0}]
    custom_departments: list[str] = []
    custom_dept_input = ""
    custom_dept_error = ""
    if request.method == "POST":
        form = dict(request.form)
        staff_action = request.form.get("staff_action", "").strip()
        selected_country = (form.get("country") or "").strip()
        selected_state = (form.get("state_region") or "").strip()
        if staff_action:
            staffing_rows = directory.extract_raw_staffing_rows(request.form)
            if staff_action == "add_custom" or staff_action.startswith("remove_custom:"):
                custom_departments, custom_dept_input, custom_dept_error = directory.apply_custom_department_action(
                    request.form, staffing_rows, staff_action
                )
            else:
                staffing_rows = directory.apply_staffing_row_action(staffing_rows, staff_action)
                custom_departments = directory.extract_custom_departments(request.form)
                custom_dept_input = (form.get("custom_dept_input") or "").strip()
            return render_template(
                "company/onboarding_complete.html",
                company=company,
                admin_email=g.staff_user.email,
                form=form,
                staffing_rows=staffing_rows,
                custom_departments=custom_departments,
                custom_dept_input=custom_dept_input,
                custom_dept_error=custom_dept_error,
                departments_list=onboarding.PREDEFINED_DEPARTMENTS,
                type_options=onboarding.COMPANY_TYPE_OPTIONS,
                industry_options=onboarding.INDUSTRY_OPTIONS,
                country_options=locations.country_options(),
                state_options=locations.state_options(selected_country),
                city_options=locations.city_options(selected_country, selected_state),
                locations_url=url_for("public.location_options"),
                errors={},
                **_onboarding_context(),
            )
        if request.form.getlist("staff_dept"):
            staffing_rows = directory.extract_raw_staffing_rows(request.form)
        custom_departments = directory.extract_custom_departments(request.form)
        custom_dept_input = (form.get("custom_dept_input") or "").strip()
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
        custom_dept_error = errors.get("custom_dept", "")
    else:
        form = {
            "legal_name": company.legal_name,
            "display_name": company.display_name,
        }
    selected_country = (form.get("country") or "").strip()
    selected_state = (form.get("state_region") or "").strip()
    return render_template(
        "company/onboarding_complete.html",
        company=company,
        admin_email=g.staff_user.email,
        form=form,
        staffing_rows=staffing_rows,
        custom_departments=custom_departments,
        custom_dept_input=custom_dept_input,
        custom_dept_error=custom_dept_error,
        departments_list=onboarding.PREDEFINED_DEPARTMENTS,
        type_options=onboarding.COMPANY_TYPE_OPTIONS,
        industry_options=onboarding.INDUSTRY_OPTIONS,
        country_options=locations.country_options(),
        state_options=locations.state_options(selected_country),
        city_options=locations.city_options(selected_country, selected_state),
        locations_url=url_for("public.location_options"),
        errors=errors,
        **_onboarding_context(),
    ), (422 if errors else 200)


def workspace_context(active: str) -> dict:
    """Values every signed-in company page needs for the shared shell: menu, user, sign-out."""
    user = g.staff_user
    if user.role == StaffRole.COMPANY_ADMIN.value:
        nav = [
            {"group": "", "key": "overview", "label": "Dashboard", "href": url_for("company.admin_home")},
            {"group": "", "key": "recruitment", "label": "Recruitment", "href": url_for("company.recruitment_home")},
            {"group": "", "key": "departments", "label": "Employees & Departments", "href": url_for("directory.departments")},
            {"group": "", "key": "hours", "label": "Hours & holidays", "href": url_for("company.hours")},
            {"group": "", "key": "admin_chats", "label": "Chat history", "href": url_for("company.admin_chats")},
        ]
    else:
        nav = [
            {"group": "", "key": "desk", "label": "Reception desk", "href": url_for("company.desk")},
            {"group": "", "key": "appointments", "label": "Appointments", "href": url_for("company.appointments_list")},
            {"group": "", "key": "reception_chats", "label": "Chat history", "href": url_for("company.reception_chats")},
        ]
    bell = _empty_bell_ctx()
    try:
        feed = communication.build_conversations_feed(
            user.role,
            staff_user=user,
            company=g.company,
            seen_map=session.get("seen_threads"),
        )
        home_ep = "company.admin_home" if user.role == StaffRole.COMPANY_ADMIN.value else "company.desk"
        unread_items = [
            {
                "id": t["id"],
                "thread_id": t["id"],
                "title": f"New message · {t.get('title') or t.get('subject') or 'Conversation'}",
                "message": t.get("preview") or "Unread message in Conversations.",
                "created_label": t.get("last_message_at") or "",
                "is_read": False,
                "href": url_for(
                    home_ep,
                    slug=g.company.slug,
                    open_conversations="1",
                    thread=t["id"],
                    channel=t.get("channel_type") or "",
                ),
                "mark_read_url": None,
            }
            for t in feed.get("threads", [])
            if t.get("unread")
        ]
        offer_bell_items: list[dict] = []
        if user.role == StaffRole.COMPANY_ADMIN.value or user.has_recruitment_access:
            for n in recruitment.list_offer_decision_notices(g.company.id, limit=5):
                app_id_val = n.get("application_id")
                offer_bell_items.append(
                    {
                        "id": f"offer-{n.get('reference')}",
                        "thread_id": None,
                        "title": f"Offer {str(n.get('decision_label') or '').lower()}",
                        "message": f"{n.get('applicant_name')} · {n.get('vacancy_title')} ({n.get('department_name')})",
                        "created_label": _when(n.get("created_at")),
                        "is_read": False,
                        "href": (
                            url_for("company.recruitment_application_detail", application_id=app_id_val)
                            if app_id_val
                            else url_for("company.recruitment_home", tab="applications", q=n.get("reference"))
                        ),
                        "mark_read_url": None,
                    }
                )
        all_bell = unread_items + offer_bell_items
        bell = {
            "unread_count": len(all_bell),
            "items": all_bell[:10],
            "can_mark_read": False,
            "mark_all_url": None,
            "next_url": None,
        }
    except (SQLAlchemyError, RuntimeError, ValueError, LookupError):
        bell = _empty_bell_ctx()
    return {
        "nav_items": nav,
        "active": active,
        "user_name": user.full_name,
        "user_role": user.role_label,
        "account_url": url_for("company.change_password") if user.role == StaffRole.COMPANY_ADMIN.value else "",
        "logout_url": url_for("company.logout"),
        "company_name": g.company.display_name,
        "bell_ctx": bell,
    }


def _when(moment) -> str:
    company = getattr(g, "company", None)
    tz = (
        company.timezone
        if (company is not None and company.status == CompanyStatus.ACTIVE.value)
        else DEFAULT_DISPLAY_TIMEZONE
    )
    return format_friendly_datetime(moment, tz, include_tz=True)


def _when_exact(moment) -> str:
    company = getattr(g, "company", None)
    tz = (
        company.timezone
        if (company is not None and company.status == CompanyStatus.ACTIVE.value)
        else DEFAULT_DISPLAY_TIMEZONE
    )
    return format_datetime_12h(moment, tz, include_tz=True)


@bp.get("/app/overview")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def admin_home():
    cid = g.company.id
    directory.ensure_onboarding_staffing(g.company)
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
    manual_headcount = (
        db.session.scalar(
            select(func.coalesce(func.sum(Department.manual_employee_count), 0)).where(
                Department.company_id == cid
            )
        )
        or 0
    )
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
    appt_total = (
        db.session.scalar(select(func.count(Appointment.id)).where(Appointment.company_id == cid))
        or 0
    )
    appt_pending = (
        db.session.scalar(
            select(func.count(Appointment.id)).where(
                Appointment.company_id == cid,
                Appointment.status == AppointmentStatus.PENDING.value,
            )
        )
        or 0
    )
    today_local = datetime.now(UTC).astimezone(_resolve_tz(g.company.timezone)).date()
    upcoming_appts = list(
        db.session.scalars(
            select(Appointment)
            .options(joinedload(Appointment.department), joinedload(Appointment.visitor))
            .where(
                Appointment.company_id == cid,
                Appointment.scheduled_date >= today_local,
                Appointment.status.in_(
                    (AppointmentStatus.PENDING.value, AppointmentStatus.APPROVED.value)
                ),
            )
            .order_by(Appointment.starts_at.asc())
            .limit(5)
        ).all()
    )
    recent_audit_rows = list(
        db.session.scalars(
            select(AuditLog)
            .where(AuditLog.company_id == cid)
            .order_by(AuditLog.created_at.desc())
            .limit(5)
        ).all()
    )
    recent_activity = [
        {
            "label": audit.humanize_audit_action(row.action),
            "reference": (row.detail or {}).get("reference"),
            "when": _when(row.created_at),
            "when_exact": _when_exact(row.created_at),
        }
        for row in recent_audit_rows
    ]
    rec_overview = recruitment.company_overview_counts(cid)
    staffing_rows = directory.list_staffing_rows(g.company)
    if len(staffing_rows) == 1 and not staffing_rows[0]["department"]:
        staffing_rows = []
    schedule_summary = scheduling.company_schedule_summary(g.company)
    offer_notices = recruitment.list_offer_decision_notices(cid)
    return render_template(
        "company/home.html",
        page_title=f"{g.company.display_name} overview",
        company=g.company,
        application=g.company.application,
        is_admin=True,
        counts={
            "dept_total": dept_total,
            "dept_active": dept_active,
            "manual_headcount": int(manual_headcount),
            "emp_total": emp_total,
            "emp_active": emp_active,
            "rec_total": rec_total,
            "rec_active": rec_active,
            "rec_pending": 0,
            "appt_total": int(appt_total),
            "appt_pending": int(appt_pending),
            "vac_published": rec_overview["vac_published"],
            "vac_draft": rec_overview["vac_draft"],
            "app_total": rec_overview["app_total"],
        },
        pipeline_counts=rec_overview["stage_counts"],
        upcoming_appts=upcoming_appts,
        recent_activity=recent_activity,
        staffing_rows=staffing_rows,
        schedule=schedule_summary,
        offer_notices=offer_notices,
        when=_when,
        **workspace_context("overview"),
    )


@bp.get("/app/today")
@staff_required(StaffRole.RECEPTIONIST.value)
def reception_home():
    cid = g.company.id
    dept_active = db.session.execute(
        select(func.count(Department.id)).where(
            Department.company_id == cid, Department.is_active.is_(True)
        )
    ).scalar_one()
    schedule_summary = scheduling.company_schedule_summary(g.company)
    open_days = schedule_summary["open_days"]
    holiday_count = schedule_summary["holiday_count"]
    today_local = schedule_summary["today_local"]
    pending_count = (
        db.session.scalar(
            select(func.count(Appointment.id)).where(
                Appointment.company_id == cid,
                Appointment.status == AppointmentStatus.PENDING.value,
            )
        )
        or 0
    )
    pending_appointments = list(
        db.session.scalars(
            select(Appointment)
            .options(joinedload(Appointment.department), joinedload(Appointment.visitor))
            .where(
                Appointment.company_id == cid,
                Appointment.status == AppointmentStatus.PENDING.value,
            )
            .order_by(Appointment.starts_at.asc())
            .limit(5)
        ).all()
    )
    today_approved = list(
        db.session.scalars(
            select(Appointment)
            .options(joinedload(Appointment.department), joinedload(Appointment.visitor))
            .where(
                Appointment.company_id == cid,
                Appointment.scheduled_date == today_local,
                Appointment.status == AppointmentStatus.APPROVED.value,
            )
            .order_by(Appointment.start_time.asc())
            .limit(8)
        ).all()
    )
    appointments.attach_visit_progress(cid, today_approved)
    desk_data = visits.desk_operational_data(g.company)
    can_manage_recruitment = bool(g.staff_user.has_recruitment_access)
    rec_attention = None
    offer_notices = []
    if can_manage_recruitment:
        rec_overview = recruitment.company_overview_counts(cid)
        stages = rec_overview["stage_counts"]
        rec_attention = int(stages.get(RecruitmentApplicationStatus.RECEIVED.value, 0)) + int(
            stages.get(RecruitmentApplicationStatus.IN_REVIEW.value, 0)
        )
        offer_notices = recruitment.list_offer_decision_notices(cid, limit=6)
    today_hours_row = schedule_summary["hours_grid"][today_local.weekday()]
    return render_template(
        "company/home.html",
        page_title="Today",
        company=g.company,
        application=None,
        is_admin=False,
        can_manage_recruitment=can_manage_recruitment,
        counts={
            "dept_active": dept_active,
            "open_days": open_days,
            "holiday_count": holiday_count,
            "pending_appts": int(pending_count),
            "today_approved": len(today_approved),
            "today_appointments": desk_data["scheduled_today_total"],
            "ongoing_visits": len(desk_data["inside"]),
            "completed_today": desk_data["completed_today"],
            "walkins_today": desk_data["walkins_today"],
            "rec_attention": rec_attention,
        },
        pending_appointments=pending_appointments,
        today_approved=today_approved,
        desk_inside=desk_data["inside"],
        recent_completed=desk_data["recent_history"][:5],
        hours_grid=schedule_summary["hours_grid"],
        today_hours_row=today_hours_row,
        today_local=today_local,
        upcoming_holidays=schedule_summary["upcoming_holidays"],
        sunday_closed=schedule_summary["sunday_closed"],
        close_second_saturdays=schedule_summary["close_second_saturdays"],
        schedule=schedule_summary,
        offer_notices=offer_notices,
        staffing_rows=[],
        when=_when,
        when_local=_when_local,
        **workspace_context("today"),
    )


@bp.get("/app/reception/departments")
@staff_required(StaffRole.RECEPTIONIST.value)
def reception_departments():
    rows = directory.list_department_staffing(g.company)
    return render_template(
        "company/reception_departments.html",
        rows=rows,
        **workspace_context("reception_departments"),
    )


@bp.get("/app/reception/schedule")
@staff_required(StaffRole.RECEPTIONIST.value)
def reception_schedule():
    schedule_summary = scheduling.company_schedule_summary(g.company)
    today_local = schedule_summary["today_local"]
    return render_template(
        "company/reception_schedule.html",
        company=g.company,
        schedule=schedule_summary,
        hours_grid=schedule_summary["hours_grid"],
        today_hours_row=schedule_summary["today_hours_row"],
        today_local=today_local,
        today_is_closed=schedule_summary["today_is_closed"],
        **workspace_context("reception_schedule"),
    )


@bp.get("/app/reception/chats")
@staff_required(StaffRole.RECEPTIONIST.value)
def reception_chats():
    channel = (request.args.get("channel") or CommunicationChannel.VISITOR_RECEPTION.value).strip()
    if channel not in (
        CommunicationChannel.VISITOR_RECEPTION.value,
        CommunicationChannel.RECEPTION_ADMIN.value,
    ):
        channel = CommunicationChannel.VISITOR_RECEPTION.value
    visitor_threads = communication.list_staff_threads(
        g.company, g.staff_user, channel_type=CommunicationChannel.VISITOR_RECEPTION.value
    )
    admin_threads = communication.list_staff_threads(
        g.company, g.staff_user, channel_type=CommunicationChannel.RECEPTION_ADMIN.value
    )
    pool = admin_threads if channel == CommunicationChannel.RECEPTION_ADMIN.value else visitor_threads
    selected_id = parse_uuid(request.args.get("thread"))
    selected_thread = (
        next((t for t in pool if t.id == selected_id), None)
        if selected_id
        else None
    )
    return render_template(
        "company/reception_chats.html",
        company=g.company,
        channel=channel,
        visitor_threads=visitor_threads,
        admin_threads=admin_threads,
        selected_thread=selected_thread,
        when=_when,
        **workspace_context("reception_chats"),
    )


@bp.get("/app/messages")
@staff_required()
def admin_messages():
    """Legacy Messages URL redirects cleanly to Assistant -> Conversations."""
    home_ep = (
        "company.admin_home"
        if g.staff_user.role == StaffRole.COMPANY_ADMIN.value
        else "company.reception_home"
    )
    return redirect(
        url_for(
            home_ep,
            open_conversations="1",
            thread=(request.args.get("thread") or None),
            channel=(request.args.get("channel") or None),
        )
    )


@bp.get("/app/chats")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def admin_chats():
    """Read-only Chat history for Company Admin."""
    channel = (request.args.get("channel") or CommunicationChannel.RECEPTION_ADMIN.value).strip()
    if channel not in (
        CommunicationChannel.RECEPTION_ADMIN.value,
        CommunicationChannel.COMPANY_PLATFORM.value,
    ):
        channel = CommunicationChannel.RECEPTION_ADMIN.value
    reception_threads = communication.list_staff_threads(
        g.company, g.staff_user, channel_type=CommunicationChannel.RECEPTION_ADMIN.value
    )
    platform_threads = communication.list_staff_threads(
        g.company, g.staff_user, channel_type=CommunicationChannel.COMPANY_PLATFORM.value
    )
    pool = (
        platform_threads
        if channel == CommunicationChannel.COMPANY_PLATFORM.value
        else reception_threads
    )
    selected_id = parse_uuid(request.args.get("thread"))
    selected_thread = (
        next((t for t in pool if t.id == selected_id), None)
        if selected_id
        else None
    )
    return render_template(
        "company/admin_messages.html",
        company=g.company,
        channel=channel,
        reception_threads=reception_threads,
        platform_threads=platform_threads,
        selected_thread=selected_thread,
        when=_when,
        **workspace_context("admin_chats"),
    )


@bp.get("/app/messages/feed")
@staff_required()
def messages_feed():
    feed = communication.build_conversations_feed(
        g.staff_user.role,
        staff_user=g.staff_user,
        company=g.company,
        seen_map=session.get("seen_threads"),
    )
    return staff_accounts.no_store(make_response(jsonify(feed), 200))


@bp.get("/app/messages/unread")
@staff_required()
def messages_unread():
    unread = communication.count_unread_for_actor(
        g.staff_user.role,
        staff_user=g.staff_user,
        company=g.company,
        seen_map=session.get("seen_threads"),
    )
    return staff_accounts.no_store(make_response(jsonify(unread=unread), 200))


@bp.get("/app/messages/<uuid:thread_id>")
@staff_required()
def messages_thread(thread_id):
    thread = communication.get_staff_thread(g.company, g.staff_user, thread_id)
    if thread is None:
        return staff_accounts.no_store(make_response(jsonify(error="Conversation not found."), 404))
    session["seen_threads"] = communication.mark_thread_seen_in_map(
        session.get("seen_threads"), thread, viewer_role=g.staff_user.role
    )
    hist = (
        url_for("company.reception_chats", channel=thread.channel_type, thread=thread.id)
        if g.staff_user.role == StaffRole.RECEPTIONIST.value
        else url_for("company.admin_chats", channel=thread.channel_type, thread=thread.id)
    )
    data = communication._serialize_feed_thread(
        thread,
        viewer_role=g.staff_user.role,
        tz_name=g.company.timezone or DEFAULT_DISPLAY_TIMEZONE,
        seen_map=session.get("seen_threads"),
        detail_url=url_for("company.messages_thread", thread_id=thread.id),
        reply_url=url_for("company.messages_reply", thread_id=thread.id),
        close_url=url_for("company.messages_close", thread_id=thread.id),
        history_url=hist,
    )
    return staff_accounts.no_store(make_response(jsonify(thread=data), 200))


@bp.post("/app/messages/start")
@staff_required()
def messages_start():
    is_json = request.is_json or "application/json" in (request.headers.get("Accept") or "").lower()
    src = (request.get_json(silent=True) or {}) if request.is_json else request.form
    channel_type = (src.get("channel_type") or "").strip()
    if not channel_type and g.staff_user.role == StaffRole.RECEPTIONIST.value:
        channel_type = CommunicationChannel.RECEPTION_ADMIN.value
    thread, err = communication.start_staff_thread(
        g.company,
        g.staff_user,
        channel_type=channel_type,
        message_text=src.get("message"),
        subject=src.get("subject"),
    )
    dest = (
        url_for("company.admin_chats", channel=channel_type)
        if g.staff_user.role == StaffRole.COMPANY_ADMIN.value
        else url_for("company.reception_chats", channel=channel_type)
    )
    if err or thread is None:
        code = 403 if "authorised" in (err or "").lower() else (422 if is_json else 302)
        if is_json:
            return staff_accounts.no_store(make_response(jsonify(error=err or "Unable to send message."), code))
        flash(err or "Unable to send message.", "error")
        return redirect(dest), code
    session["seen_threads"] = communication.mark_thread_seen_in_map(
        session.get("seen_threads"), thread, viewer_role=g.staff_user.role
    )
    if is_json:
        hist = (
            url_for("company.reception_chats", channel=thread.channel_type, thread=thread.id)
            if g.staff_user.role == StaffRole.RECEPTIONIST.value
            else url_for("company.admin_chats", channel=thread.channel_type, thread=thread.id)
        )
        data = communication._serialize_feed_thread(
            thread,
            viewer_role=g.staff_user.role,
            tz_name=g.company.timezone or DEFAULT_DISPLAY_TIMEZONE,
            seen_map=session.get("seen_threads"),
            detail_url=url_for("company.messages_thread", thread_id=thread.id),
            reply_url=url_for("company.messages_reply", thread_id=thread.id),
            close_url=url_for("company.messages_close", thread_id=thread.id),
            history_url=hist,
        )
        return staff_accounts.no_store(make_response(jsonify(thread=data), 201))
    flash("Message sent.", "success")
    if g.staff_user.role == StaffRole.COMPANY_ADMIN.value:
        return redirect(url_for("company.admin_chats", channel=channel_type, thread=thread.id))
    return redirect(url_for("company.reception_chats", channel=channel_type, thread=thread.id))


@bp.post("/app/messages/<uuid:thread_id>/reply")
@staff_required()
def messages_reply(thread_id):
    is_json = request.is_json or "application/json" in (request.headers.get("Accept") or "").lower()
    src = (request.get_json(silent=True) or {}) if request.is_json else request.form
    existing = communication.get_staff_thread(g.company, g.staff_user, thread_id)
    if existing is None:
        if is_json:
            return staff_accounts.no_store(make_response(jsonify(error="Conversation not found."), 404))
        abort(404)
    updated, err = communication.reply_as_staff(
        g.company, g.staff_user, thread_id, src.get("message")
    )
    next_ch = (src.get("next_channel") if hasattr(src, "get") else None) or existing.channel_type
    if err or updated is None:
        if is_json:
            return staff_accounts.no_store(make_response(jsonify(error=err or "Unable to send reply."), 422))
        flash(err or "Unable to send reply.", "error")
    else:
        session["seen_threads"] = communication.mark_thread_seen_in_map(
            session.get("seen_threads"), updated, viewer_role=g.staff_user.role
        )
        if is_json:
            hist = (
                url_for("company.reception_chats", channel=updated.channel_type, thread=updated.id)
                if g.staff_user.role == StaffRole.RECEPTIONIST.value
                else url_for("company.admin_chats", channel=updated.channel_type, thread=updated.id)
            )
            data = communication._serialize_feed_thread(
                updated,
                viewer_role=g.staff_user.role,
                tz_name=g.company.timezone or DEFAULT_DISPLAY_TIMEZONE,
                seen_map=session.get("seen_threads"),
                detail_url=url_for("company.messages_thread", thread_id=updated.id),
                reply_url=url_for("company.messages_reply", thread_id=updated.id),
                close_url=url_for("company.messages_close", thread_id=updated.id),
                history_url=hist,
            )
            return staff_accounts.no_store(make_response(jsonify(thread=data), 200))
        flash("Reply sent.", "success")
    if g.staff_user.role == StaffRole.COMPANY_ADMIN.value:
        return redirect(url_for("company.admin_chats", channel=next_ch, thread=thread_id))
    return redirect(url_for("company.reception_chats", channel=next_ch, thread=thread_id))


@bp.post("/app/messages/<uuid:thread_id>/close")
@staff_required()
def messages_close(thread_id):
    is_json = request.is_json or "application/json" in (request.headers.get("Accept") or "").lower()
    existing = communication.get_staff_thread(g.company, g.staff_user, thread_id)
    if existing is None:
        if is_json:
            return staff_accounts.no_store(make_response(jsonify(error="Conversation not found."), 404))
        abort(404)
    next_ch = request.form.get("next_channel") or existing.channel_type
    ok, err = communication.close_staff_thread(g.company, g.staff_user, thread_id)
    if is_json:
        if not ok:
            return staff_accounts.no_store(make_response(jsonify(error=err or "Unable to close."), 422))
        closed_thread = communication.get_staff_thread(g.company, g.staff_user, thread_id)
        data = (
            communication._serialize_feed_thread(
                closed_thread,
                viewer_role=g.staff_user.role,
                tz_name=g.company.timezone or DEFAULT_DISPLAY_TIMEZONE,
                seen_map=session.get("seen_threads"),
                detail_url=url_for("company.messages_thread", thread_id=thread_id),
                reply_url=url_for("company.messages_reply", thread_id=thread_id),
                close_url=url_for("company.messages_close", thread_id=thread_id),
                history_url="",
            )
            if closed_thread
            else {}
        )
        return staff_accounts.no_store(make_response(jsonify(ok=True, thread=data), 200))
    flash(err or "Conversation closed.", "error" if not ok else "success")
    if g.staff_user.role == StaffRole.COMPANY_ADMIN.value:
        return redirect(url_for("company.admin_chats", channel=next_ch, thread=thread_id))
    return redirect(url_for("company.reception_chats", channel=next_ch, thread=thread_id))


def _holiday_presets(company, schedule: dict) -> list[dict]:
    today_local = datetime.now(UTC).astimezone(_resolve_tz(company.timezone)).date()
    tomorrow = today_local + timedelta(days=1)
    # Find next 2nd Saturday on or after today_local
    cand = today_local
    for _ in range(45):
        if cand.weekday() == 5 and 8 <= cand.day <= 14:
            break
        cand += timedelta(days=1)

    presets = [
        {"date_iso": today_local.isoformat(), "label": f"Today ({format_date_short(today_local)})", "name": "Company Holiday"},
        {"date_iso": tomorrow.isoformat(), "label": f"Tomorrow ({format_date_short(tomorrow)})", "name": "Company Holiday"},
        {"date_iso": cand.isoformat(), "label": f"Next 2nd Saturday ({format_date_short(cand)})", "name": "Second Saturday Closure"},
    ]
    seen = {p["date_iso"] for p in presets}
    for ph in (schedule.get("upcoming_public_holidays") or [])[:4]:
        iso = ph["date"].isoformat()
        if iso not in seen:
            seen.add(iso)
            presets.append(
                {
                    "date_iso": iso,
                    "label": f"{ph['name']} ({format_date_short(ph['date'])})",
                    "name": ph["name"],
                }
            )
    return presets[:6]


def _render_hours(
    *,
    form=None,
    hours_grid=None,
    cap_values=None,
    errors=None,
    holiday_form=None,
    holiday_errors=None,
    code=200,
):
    depts = [d for d in directory.all_departments(g.company.id) if d.is_active]
    sched = scheduling.company_schedule_summary(g.company)
    return (
        render_template(
            "company/hours.html",
            company=g.company,
            form=form or {},
            hours_grid=hours_grid or scheduling.list_hours_grid(g.company),
            schedule=sched,
            departments=depts,
            cap_values=cap_values or {},
            errors=errors or {},
            holidays=scheduling.list_holidays(g.company.id),
            holiday_form=holiday_form or {},
            holiday_errors=holiday_errors or {},
            holiday_presets=_holiday_presets(g.company, sched),
            timezone_options=scheduling.timezone_options(g.company.timezone),
            tz_mismatch_notice=locations.timezone_country_mismatch_notice(g.company),
            duration_options=[(str(m), f"{m} minutes") for m in scheduling.SLOT_DURATIONS],
            **workspace_context("hours"),
        ),
        code,
    )


@bp.get("/app/calendar")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def calendar_view():
    month_str = request.args.get("month")
    cal = scheduling.build_month_calendar(g.company, month_str=month_str)
    return render_template(
        "company/calendar.html",
        company=g.company,
        cal=cal,
        holiday_form={},
        holiday_errors={},
        **workspace_context("calendar"),
    )


@bp.route("/app/hours", methods=["GET", "POST"])
@staff_required(StaffRole.COMPANY_ADMIN.value)
def hours():
    if request.method == "POST":
        form_vals, grid, caps, errors = scheduling.update_hours_and_capacity(
            g.staff_user, g.company, request.form
        )
        if not errors:
            flash("Operating hours, settings, and department slot capacity saved.", "success")
            return redirect(url_for("company.hours"))
        return _render_hours(
            form=form_vals, hours_grid=grid, cap_values=caps, errors=errors, code=422
        )
    return _render_hours()


@bp.post("/app/hours/holidays")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def holiday_add():
    return_to = (request.form.get("return_to") or "").strip()
    month_str = (request.form.get("month") or "").strip()
    holiday, errors = scheduling.add_holiday(g.staff_user, g.company, request.form)
    if errors or holiday is None:
        if return_to == "calendar":
            cal = scheduling.build_month_calendar(g.company, month_str=month_str or None)
            return render_template(
                "company/calendar.html",
                company=g.company,
                cal=cal,
                holiday_form={
                    "holiday_date": request.form.get("holiday_date", ""),
                    "holiday_name": request.form.get("holiday_name", ""),
                },
                holiday_errors=errors,
                **workspace_context("calendar"),
            ), 422
        return _render_hours(
            holiday_form={
                "holiday_date": request.form.get("holiday_date", ""),
                "holiday_name": request.form.get("holiday_name", ""),
            },
            holiday_errors=errors,
            code=422,
        )
    flash(f"Added holiday {holiday.name} ({format_date_readable(holiday.holiday_date)}).", "success")
    if return_to == "calendar":
        target_month = holiday.holiday_date.strftime("%Y-%m")
        return redirect(url_for("company.calendar_view", month=month_str or target_month))
    return redirect(url_for("company.hours"))


@bp.post("/app/hours/holidays/<uuid:holiday_id>/delete")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def holiday_delete(holiday_id):
    return_to = (request.form.get("return_to") or "").strip()
    month_str = (request.form.get("month") or "").strip()
    if not scheduling.delete_holiday(g.staff_user, g.company, holiday_id):
        abort(404)
    flash("Holiday removed.", "success")
    if return_to == "calendar":
        return redirect(url_for("company.calendar_view", month=month_str or None))
    return redirect(url_for("company.hours"))


def _company_appointment_or_404(appt_id) -> Appointment:
    appt = db.session.scalar(
        select(Appointment)
        .options(
            joinedload(Appointment.department),
            joinedload(Appointment.visitor),
            joinedload(Appointment.history),
        )
        .where(Appointment.company_id == g.company.id, Appointment.id == appt_id)
    )
    if appt is None:
        abort(404)
    return appt


def _parse_iso_date(raw: str | None) -> tuple[date | None, str]:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None, ""
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError:
        return None, ""
    return parsed, parsed.isoformat()


@bp.get("/app/appointments")
@staff_required()
def appointments_list():
    view_mode = request.args.get("view", "list")
    if view_mode not in ("list", "week"):
        view_mode = "list"
    status_filter = request.args.get("status", "")
    dept_id = parse_uuid(request.args.get("department"))
    q = directory.clean_filter(request.args.get("q"))
    parsed_date, appt_date_str = _parse_iso_date(request.args.get("appt_date"))
    scope = request.args.get("scope", "")
    if scope not in ("today", "upcoming"):
        scope = ""
    today_local = datetime.now(UTC).astimezone(_resolve_tz(g.company.timezone)).date()
    page = request.args.get("page", type=int) or 1
    rows, total, page, pages = appointments.list_company_appointments(
        g.company.id,
        status=status_filter,
        department_id=dept_id,
        q=q,
        scheduled_date=parsed_date,
        scope=scope,
        today_local=today_local,
        page=page,
    )

    selected_id = parse_uuid(request.args.get("selected"))
    selected_appt = None
    if selected_id:
        selected_appt = next((r for r in rows if r.id == selected_id), None)
        if selected_appt is None:
            selected_appt = db.session.scalar(
                select(Appointment)
                .options(joinedload(Appointment.department), joinedload(Appointment.visitor))
                .where(Appointment.company_id == g.company.id, Appointment.id == selected_id)
            )
            if selected_appt is not None:
                appointments.attach_visit_progress(g.company.id, [selected_appt])
    if selected_appt is None and rows:
        selected_appt = rows[0]

    selected_visit = (
        visits.latest_visit_for_appointment(g.company.id, selected_appt.id)
        if selected_appt is not None
        else None
    )

    schedule = appointments.week_schedule(g.company, request.args.get("week"))
    return render_template(
        "company/appointments.html",
        company=g.company,
        view_mode=view_mode,
        rows=rows,
        total=total,
        page=page,
        pages=pages,
        selected_appt=selected_appt,
        selected_visit=selected_visit,
        is_explicit_selection=bool(selected_id and selected_appt and selected_appt.id == selected_id),
        schedule=schedule,
        scope=scope,
        today_local=today_local,
        q=q,
        status=status_filter,
        department=str(dept_id) if dept_id else "",
        appt_date=appt_date_str,
        status_options=[
            ("", "All statuses"),
            (AppointmentStatus.PENDING.value, "Pending"),
            (AppointmentStatus.APPROVED.value, "Approved"),
            ("Checked in", "Checked in"),
            ("Meeting started", "Meeting started"),
            (AppointmentStatus.COMPLETED.value, "Completed"),
            (AppointmentStatus.RESCHEDULE_REQUESTED.value, "Reschedule Requested"),
            (AppointmentStatus.REJECTED.value, "Rejected"),
            (AppointmentStatus.CANCELLED.value, "Cancelled"),
            (AppointmentStatus.NOT_ATTENDED.value, "Not Attended"),
        ],
        department_options=[("", "All departments")]
        + [(str(d.id), d.name) for d in directory.all_departments(g.company.id)],
        filtered=bool(q or status_filter or dept_id or appt_date_str or scope),
        is_receptionist=(g.staff_user.role == StaffRole.RECEPTIONIST.value),
        when_local=_when_local,
        when=_when,
        **workspace_context("appointments"),
    )


def _when_local(moment) -> str:
    company = getattr(g, "company", None)
    tz = (company.timezone if company is not None else None) or DEFAULT_DISPLAY_TIMEZONE
    return format_datetime_12h(moment, tz)


def _render_desk(
    *,
    lookup_result: dict | None = None,
    lookup_input: str = "",
    walkin_form: dict | None = None,
    walkin_errors: dict | None = None,
    code: int = 200,
):
    desk_data = visits.desk_operational_data(g.company)
    depts = [d for d in directory.all_departments(g.company.id) if d.is_active]
    response = make_response(
        render_template(
            "company/desk.html",
            company=g.company,
            desk=desk_data,
            lookup_result=lookup_result,
            lookup_input=lookup_input,
            walkin_form=walkin_form or {},
            walkin_errors=walkin_errors or {},
            department_options=[("", "Choose department…"), *[(str(d.id), d.name) for d in depts]],
            has_departments=bool(depts),
            when_local=_when_local,
            when=_when,
            **workspace_context("desk"),
        ),
        code,
    )
    return staff_accounts.no_store(response)


@bp.get("/app/desk")
@staff_required(StaffRole.RECEPTIONIST.value)
def desk():
    return _render_desk()


@bp.post("/app/desk/lookup")
@staff_required(StaffRole.RECEPTIONIST.value)
def desk_lookup():
    raw_ref = request.form.get("reference", "")
    result = visits.lookup_appointment_for_desk(g.company, raw_ref)
    if result["valid"]:
        return _render_desk(lookup_result=result, lookup_input=raw_ref.strip().upper(), code=200)
    return _render_desk(lookup_result=result, lookup_input=raw_ref, code=422)


@bp.post("/app/desk/check-in")
@staff_required(StaffRole.RECEPTIONIST.value)
def desk_check_in():
    raw_ref = request.form.get("reference", "")
    visit, err_state, msg = visits.check_in_appointment(g.staff_user, g.company, raw_ref)
    if visit is not None and err_state is None:
        flash(msg, "success")
        return staff_accounts.no_store(redirect(url_for("company.desk")))
    lookup_result = {
        "valid": False,
        "state": err_state or "not_found",
        "message": msg,
        "appointment": None,
    }
    return _render_desk(
        lookup_result=lookup_result,
        lookup_input=raw_ref,
        code=409 if err_state == "already_checked_in" else 422,
    )


@bp.post("/app/desk/walk-in")
@staff_required(StaffRole.RECEPTIONIST.value)
def desk_walk_in():
    visit, errors = visits.register_walk_in(g.staff_user, g.company, request.form)
    if visit is not None and not errors:
        flash(f"Walk-in visitor {visit.visitor_name} checked in.", "success")
        return staff_accounts.no_store(redirect(url_for("company.desk")))
    return _render_desk(walkin_form=dict(request.form), walkin_errors=errors, code=422)


def _company_visit_or_404(visit_id) -> Visit:
    visit = db.session.scalar(
        select(Visit).where(Visit.company_id == g.company.id, Visit.id == visit_id)
    )
    if visit is None:
        abort(404)
    return visit


@bp.post("/app/desk/visits/<uuid:visit_id>/start-meeting")
@staff_required(StaffRole.RECEPTIONIST.value)
def desk_visit_start_meeting(visit_id):
    _company_visit_or_404(visit_id)
    err = visits.start_meeting(g.staff_user, g.company, visit_id)
    if err:
        flash(err, "error")
        return _render_desk(code=422)
    flash("Meeting started.", "success")
    return staff_accounts.no_store(redirect(url_for("company.desk")))


@bp.post("/app/desk/visits/<uuid:visit_id>/check-out")
@staff_required(StaffRole.RECEPTIONIST.value)
def desk_visit_check_out(visit_id):
    _company_visit_or_404(visit_id)
    err = visits.check_out_visit(g.staff_user, g.company, visit_id)
    if err:
        flash(err, "error")
        return _render_desk(code=422)
    flash("Visit completed and visitor checked out.", "success")
    return staff_accounts.no_store(redirect(url_for("company.desk")))


@bp.get("/app/visits")
@staff_required(StaffRole.RECEPTIONIST.value)
def visits_history():
    visit_type = request.args.get("visit_type", "")
    status = request.args.get("status", "")
    dept_id = parse_uuid(request.args.get("department"))
    q = directory.clean_filter(request.args.get("q"))
    parsed_date, visit_date_str = _parse_iso_date(request.args.get("visit_date"))
    page = request.args.get("page", type=int) or 1
    rows, total, page, pages = visits.list_visit_history(
        g.company.id,
        visit_type=visit_type,
        status=status,
        department_id=dept_id,
        q=q,
        visit_date=parsed_date,
        timezone_name=g.company.timezone,
        page=page,
    )
    return render_template(
        "company/visits.html",
        company=g.company,
        rows=rows,
        total=total,
        page=page,
        pages=pages,
        q=q,
        visit_type=visit_type,
        status=status,
        department=str(dept_id) if dept_id else "",
        visit_date=visit_date_str,
        type_options=[
            ("", "All types"),
            (VisitType.APPOINTMENT.value, "Appointment"),
            (VisitType.WALK_IN.value, "Walk-in"),
        ],
        status_options=[
            ("", "All statuses"),
            (VisitStatus.CHECKED_IN.value, "Checked in"),
            (VisitStatus.MEETING_STARTED.value, "Meeting started"),
            (VisitStatus.CHECKED_OUT.value, "Checked out"),
        ],
        department_options=[("", "All departments")]
        + [(str(d.id), d.name) for d in directory.all_departments(g.company.id)],
        filtered=bool(q or visit_type or status or dept_id or visit_date_str),
        is_receptionist=(g.staff_user.role == StaffRole.RECEPTIONIST.value),
        when_local=_when_local,
        **workspace_context("visits"),
    )


@bp.get("/app/appointments/<uuid:appt_id>")
@staff_required()
def appointment_detail(appt_id):
    appt = _company_appointment_or_404(appt_id)
    visit = visits.latest_visit_for_appointment(g.company.id, appt.id)
    appt._live_visit_status = visit.status if visit is not None else None
    sentiment_signal = predict_sentiment(appt.purpose)
    return render_template(
        "company/appointment_detail.html",
        company=g.company,
        appt=appt,
        visit=visit,
        sentiment_signal=sentiment_signal,
        is_receptionist=(g.staff_user.role == StaffRole.RECEPTIONIST.value),
        reschedule_error=None,
        when=_when,
        when_local=_when_local,
        **workspace_context("appointments"),
    )


@bp.post("/app/appointments/<uuid:appt_id>/approve")
@staff_required(StaffRole.RECEPTIONIST.value)
def appointment_approve(appt_id):
    appt = _company_appointment_or_404(appt_id)
    err = appointments.approve_appointment(g.staff_user, g.company, appt)
    flash(err or f"Approved appointment {appt.reference}.", "error" if err else "success")
    return redirect(url_for("company.appointment_detail", appt_id=appt.id))


@bp.route("/app/appointments/<uuid:appt_id>/reject", methods=["GET", "POST"])
@staff_required(StaffRole.RECEPTIONIST.value)
def appointment_reject(appt_id):
    appt = _company_appointment_or_404(appt_id)
    error = None
    reason = ""
    if request.method == "POST":
        reason = request.form.get("reason", "")
        error = appointments.reject_appointment(g.staff_user, g.company, appt, reason=reason)
        if not error:
            flash(f"Rejected appointment {appt.reference}.", "success")
            return redirect(url_for("company.appointment_detail", appt_id=appt.id))
    return render_template(
        "company/appointment_reject.html",
        company=g.company,
        appt=appt,
        reason=reason,
        error=error,
        when=_when,
        **workspace_context("appointments"),
    ), (422 if error else 200)


@bp.post("/app/appointments/<uuid:appt_id>/reschedule")
@staff_required(StaffRole.RECEPTIONIST.value)
def appointment_reschedule(appt_id):
    appt = _company_appointment_or_404(appt_id)
    reason = request.form.get("reason", "")
    err = appointments.request_reschedule(g.staff_user, g.company, appt, reason=reason)
    if err:
        visit = visits.latest_visit_for_appointment(g.company.id, appt.id)
        appt._live_visit_status = visit.status if visit is not None else None
        return render_template(
            "company/appointment_detail.html",
            company=g.company,
            appt=appt,
            visit=visit,
            sentiment_signal=predict_sentiment(appt.purpose),
            is_receptionist=True,
            reschedule_error=err,
            when=_when,
            when_local=_when_local,
            **workspace_context("appointments"),
        ), 422
    flash(f"Reschedule requested for {appt.reference}. Visitor notified.", "success")
    return redirect(url_for("company.appointment_detail", appt_id=appt.id))


@bp.post("/app/appointments/<uuid:appt_id>/not-attended")
@staff_required(StaffRole.RECEPTIONIST.value)
def appointment_not_attended(appt_id):
    appt = _company_appointment_or_404(appt_id)
    err = appointments.mark_not_attended(
        g.staff_user, g.company, appt, reason=request.form.get("reason")
    )
    flash(err or f"Marked appointment {appt.reference} as Not Attended.", "error" if err else "success")
    return redirect(url_for("company.appointment_detail", appt_id=appt.id))


@bp.get("/app/branding/<kind>")
@staff_required()
def branding_asset(kind: str):
    """Serve company logo or cover inside private uploads strictly to signed-in staff of that company."""
    if kind == "logo":
        stored_name = g.company.logo_stored_name
        content_type = g.company.logo_content_type
    elif kind == "cover":
        stored_name = g.company.cover_stored_name
        content_type = g.company.cover_content_type
    else:
        abort(404)
    if not stored_name or not content_type:
        abort(404)
    path = onboarding.resolve_stored_file(stored_name)
    if path is None:
        abort(404)
    response = make_response(
        send_file(path, mimetype=content_type, as_attachment=False, conditional=True)
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, max-age=300"
    return response


@bp.route("/app/staffing", methods=["GET", "POST"])
@staff_required(StaffRole.COMPANY_ADMIN.value)
def staffing():
    """Company Admin management of additional employees needed per department."""
    errors: dict[str, str] = {}
    if request.method == "POST":
        staff_action = request.form.get("staff_action", "").strip()
        if staff_action:
            rows = directory.apply_staffing_row_action(
                directory.extract_raw_staffing_rows(request.form), staff_action
            )
            return render_template(
                "company/staffing.html",
                staffing_rows=rows,
                departments_list=directory.staffing_department_options(g.company),
                errors={},
                **workspace_context("staffing"),
            )
        rows, errors = directory.save_staffing_rows(g.staff_user, g.company, request.form)
        if not errors:
            flash("Department staffing requirements saved.", "success")
            return redirect(url_for("company.staffing"))
    else:
        rows = directory.list_staffing_rows(g.company)
        if len(rows) == 1 and not rows[0]["department"]:
            existing_depts = [d for d in directory.all_departments(g.company.id) if d.is_active]
            if existing_depts:
                rows = [{"department": d.name, "employees_needed": 0} for d in existing_depts]
    return render_template(
        "company/staffing.html",
        staffing_rows=rows,
        departments_list=directory.staffing_department_options(g.company),
        errors=errors,
        **workspace_context("staffing"),
    ), (422 if errors else 200)


def _render_receptionists(
    *,
    form: dict | None = None,
    errors: dict | None = None,
    reset_target: StaffUser | None = None,
    reset_errors: dict | None = None,
    one_time_credentials: dict | None = None,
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
    admin_notices = db.session.execute(
        select(AuditLog)
        .where(
            AuditLog.company_id == g.company.id,
            AuditLog.action == "staff.admin_invited",
        )
        .order_by(AuditLog.created_at.desc())
        .limit(10)
    ).scalars().all()
    emp_map = staff_accounts.receptionist_employee_map(g.company.id)
    dept_options = [
        ("", "Auto (Reception / active department)"),
        *[(str(d.id), d.name) for d in directory.all_departments(g.company.id) if d.is_active],
    ]
    return render_template(
        "company/receptionists.html",
        rows=rows,
        emp_map=emp_map,
        dept_options=dept_options,
        admin_notices=admin_notices,
        form=form or {},
        errors=errors or {},
        reset_target=reset_target,
        reset_errors=reset_errors or {},
        one_time_credentials=one_time_credentials,
        when=_when,
        **workspace_context("receptionists"),
    ), code


@bp.get("/app/receptionists")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionists():
    return staff_accounts.no_store(make_response(_render_receptionists()))


@bp.post("/app/receptionists/create")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionist_create():
    can_recruit = request.form.get("can_manage_recruitment") == "on"
    raw_password = request.form.get("password", "")
    raw_dept = request.form.get("department_id", "")
    user, errors = staff_accounts.create_receptionist(
        g.company,
        full_name=request.form.get("full_name"),
        login_id=request.form.get("login_id"),
        password=raw_password,
        confirm_password=request.form.get("confirm_password", ""),
        actor_id=g.staff_user.id,
        can_manage_recruitment=can_recruit,
        department_id=raw_dept,
    )
    if errors or user is None:
        return _render_receptionists(
            form={
                "full_name": request.form.get("full_name", ""),
                "login_id": request.form.get("login_id", ""),
                "department_id": raw_dept,
                "can_manage_recruitment": can_recruit,
            },
            errors=errors,
            code=422,
        )
    return staff_accounts.no_store(
        make_response(
            _render_receptionists(
                one_time_credentials={
                    "mode": "created",
                    "company_code": g.company.slug,
                    "full_name": user.full_name,
                    "login_id": user.login_id,
                    "password": raw_password,
                },
            )
        )
    )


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


@bp.post("/app/receptionists/<uuid:user_id>/enable")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionist_enable(user_id):
    user = _receptionist_or_404(user_id)
    err = staff_accounts.enable_staff_account(
        g.company, user, actor_audience="staff", actor_id=g.staff_user.id
    )
    flash(err or "Receptionist enabled.", "error" if err else "success")
    return redirect(url_for("company.receptionists"))


@bp.post("/app/receptionists/<uuid:user_id>/recruitment-permission")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionist_recruitment_permission(user_id):
    user = _receptionist_or_404(user_id)
    enabled = (request.form.get("enabled") or "").strip().lower() in ("1", "true", "on", "yes")
    err = staff_accounts.set_receptionist_recruitment_permission(
        g.company, user, enabled, actor_id=g.staff_user.id
    )
    flash(
        err or (f"Recruitment access granted to {user.full_name}." if enabled else f"Recruitment access revoked for {user.full_name}."),
        "error" if err else "success",
    )
    return redirect(url_for("company.receptionists"))


def _recruitment_filter_options():
    status_options = [("", "All statuses")] + [
        (item.value, item.value) for item in RecruitmentApplicationStatus
    ]
    kind_options = [("", "All submissions"), ("vacancy", "Vacancy applications"), ("general", "General interest")]
    review_statuses = [
        (RecruitmentApplicationStatus.RECEIVED.value, "Received"),
        (RecruitmentApplicationStatus.IN_REVIEW.value, "Seen / In review"),
        (RecruitmentApplicationStatus.SHORTLISTED.value, "Shortlisted"),
        (RecruitmentApplicationStatus.OFFER_SENT.value, "Selected / Offer sent (requires message)"),
        (RecruitmentApplicationStatus.NOT_SELECTED.value, "Rejected / Not selected"),
    ]
    return status_options, kind_options, review_statuses


def _application_detail_context(application, *, hire_form=None, hire_errors=None, form=None, errors=None):
    _, _, review_statuses = _recruitment_filter_options()
    shortlist_statuses = [
        (RecruitmentApplicationStatus.RECEIVED.value, "Received"),
        (RecruitmentApplicationStatus.IN_REVIEW.value, "In review"),
        (RecruitmentApplicationStatus.SHORTLISTED.value, "Shortlisted"),
    ]
    assigned_department = (
        application.vacancy.department
        if application.vacancy and application.vacancy.department
        else None
    )
    default_dept = str(assigned_department.id) if assigned_department is not None else ""
    default_title = application.vacancy.title if application.vacancy else ""
    depts = [d for d in directory.all_departments(g.company.id) if d.is_active]
    return {
        "company": g.company,
        "application": application,
        "assigned_department": assigned_department,
        "review_statuses": review_statuses,
        "shortlist_statuses": shortlist_statuses,
        "hire_dept_options": [("", "Choose department…"), *[(str(d.id), d.name) for d in depts]],
        "is_company_admin": g.staff_user.role == StaffRole.COMPANY_ADMIN.value,
        "errors": errors or {},
        "form": form or {"status": application.status, "message": ""},
        "hire_errors": hire_errors or {},
        "hire_form": hire_form or {"department_id": default_dept, "job_title": default_title, "employee_code": ""},
        "when": _when_local,
        **workspace_context("recruitment"),
    }


@bp.get("/app/recruitment")
@recruitment_required
def recruitment_home():
    tab = request.args.get("tab", "applications")
    if tab not in ("applications", "vacancies", "history"):
        tab = "applications"
    status_filter = (request.args.get("status") or "").strip()
    kind_filter = (request.args.get("kind") or "").strip()
    q = " ".join((request.args.get("q") or "").split())[:100]
    selected_id = parse_uuid(request.args.get("selected"))

    applications = recruitment.list_company_applications(
        g.company,
        g.staff_user,
        status=status_filter,
        kind=kind_filter,
        q=q,
    )
    history_applications = [
        row for row in recruitment.list_company_applications(g.company, g.staff_user)
        if row.status in recruitment.CLOSED_RECRUITMENT_STATUSES
    ]
    selected_app = None
    if selected_id is not None:
        selected_app = next((row for row in applications if row.id == selected_id), None)

    vacancies = recruitment.list_company_vacancies(g.company, g.staff_user)
    vacancy_capacities = recruitment.vacancy_capacity_map(
        g.company.id, [v.id for v in vacancies], vacancies=vacancies
    )
    rec_overview = recruitment.company_overview_counts(g.company.id)
    status_options, kind_options, review_statuses = _recruitment_filter_options()
    shortlist_statuses = [
        (RecruitmentApplicationStatus.RECEIVED.value, "Received"),
        (RecruitmentApplicationStatus.IN_REVIEW.value, "In review"),
        (RecruitmentApplicationStatus.SHORTLISTED.value, "Shortlisted"),
    ]
    assigned_department = (
        selected_app.vacancy.department
        if selected_app and selected_app.vacancy and selected_app.vacancy.department
        else None
    )
    depts = [d for d in directory.all_departments(g.company.id) if d.is_active]
    offer_notices = recruitment.list_offer_decision_notices(g.company.id)
    return render_template(
        "company/recruitment.html",
        company=g.company,
        tab=tab,
        applications=applications,
        history_applications=history_applications,
        pipeline_counts=rec_overview["stage_counts"],
        selected_app=selected_app,
        assigned_department=assigned_department,
        hire_dept_options=[("", "Choose department…"), *[(str(d.id), d.name) for d in depts]],
        vacancies=vacancies,
        vacancy_capacities=vacancy_capacities,
        status_filter=status_filter,
        kind_filter=kind_filter,
        q=q,
        status_options=status_options,
        kind_options=kind_options,
        review_statuses=review_statuses,
        shortlist_statuses=shortlist_statuses,
        is_company_admin=(g.staff_user.role == StaffRole.COMPANY_ADMIN.value),
        offer_notices=offer_notices,
        when=_when_local,
        **workspace_context("recruitment"),
    )


@bp.get("/app/recruitment/applications/<uuid:application_id>")
@recruitment_required
def recruitment_application_detail(application_id):
    application = recruitment.get_company_application(g.company, g.staff_user, application_id)
    if application is None:
        abort(404)
    return render_template(
        "company/recruitment_detail.html",
        **_application_detail_context(application),
    )


@bp.post("/app/recruitment/applications/<uuid:application_id>/update")
@recruitment_required
def recruitment_application_update(application_id):
    application = recruitment.get_company_application(g.company, g.staff_user, application_id)
    if application is None:
        abort(404)
    errors = recruitment.update_application_and_message(
        g.company,
        g.staff_user,
        application,
        new_status=request.form.get("status"),
        message_text=request.form.get("message"),
    )
    if errors:
        return render_template(
            "company/recruitment_detail.html",
            **_application_detail_context(
                application,
                form={
                    "status": request.form.get("status") or application.status,
                    "message": request.form.get("message", ""),
                },
                errors=errors,
            ),
        ), 422
    flash(f"Updated application {application.reference}.", "success")
    if request.form.get("return_to") == "list":
        return redirect(url_for("company.recruitment_home", tab="applications", selected=application.id))
    return redirect(url_for("company.recruitment_application_detail", application_id=application.id))


@bp.post("/app/recruitment/applications/<uuid:application_id>/reject")
@recruitment_required
def recruitment_application_reject(application_id):
    application = recruitment.get_company_application(g.company, g.staff_user, application_id)
    if application is None:
        abort(404)
    if application.status in recruitment.CLOSED_RECRUITMENT_STATUSES:
        return render_template(
            "company/recruitment_detail.html",
            **_application_detail_context(
                application,
                form={
                    "status": application.status,
                    "message": request.form.get("message", ""),
                },
                errors={"_form": f"Closed applications ('{application.status}') cannot be rejected again."},
            ),
        ), 422
    note = (request.form.get("message") or "").strip() or "Application was not selected."
    errors = recruitment.update_application_and_message(
        g.company,
        g.staff_user,
        application,
        new_status=RecruitmentApplicationStatus.NOT_SELECTED.value,
        message_text=note,
    )
    if errors:
        return render_template(
            "company/recruitment_detail.html",
            **_application_detail_context(
                application,
                form={
                    "status": application.status,
                    "message": request.form.get("message", ""),
                },
                errors=errors,
            ),
        ), 422
    flash(f"Application {application.reference} rejected (Not selected).", "success")
    if request.form.get("return_to") == "list":
        return redirect(url_for("company.recruitment_home", tab="applications", selected=application.id))
    return redirect(url_for("company.recruitment_application_detail", application_id=application.id))


@bp.post("/app/recruitment/applications/<uuid:application_id>/hire")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def recruitment_application_hire(application_id):
    application = recruitment.get_company_application(g.company, g.staff_user, application_id)
    if application is None:
        abort(404)
    employee, errors = recruitment.complete_hiring(
        g.company,
        g.staff_user,
        application.id,
        department_id=request.form.get("department_id"),
        employee_code=request.form.get("employee_code"),
        job_title=request.form.get("job_title"),
    )
    if errors or employee is None:
        return render_template(
            "company/recruitment_detail.html",
            **_application_detail_context(
                application,
                hire_form={
                    "department_id": request.form.get("department_id", ""),
                    "job_title": request.form.get("job_title", ""),
                    "employee_code": request.form.get("employee_code", ""),
                },
                hire_errors=errors,
            ),
        ), 422
    flash(
        f"Recruited & hired: {employee.full_name} ({employee.employee_code}) was added to the Employees directory.",
        "success",
    )
    if request.form.get("return_to") == "list":
        return redirect(url_for("company.recruitment_home", tab="applications", selected=application.id))
    return redirect(url_for("company.recruitment_application_detail", application_id=application.id))


@bp.get("/app/recruitment/applications/<uuid:application_id>/cv")
@recruitment_required
def recruitment_cv_download(application_id):
    application, cv_file, path = recruitment.authorize_cv_download(
        g.company, g.staff_user, application_id
    )
    if application is None or cv_file is None or path is None:
        abort(404)
    response = make_response(
        send_file(
            path,
            mimetype=cv_file.content_type,
            as_attachment=True,
            download_name=cv_file.original_filename,
        )
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return staff_accounts.no_store(response)


def _vacancy_form_context(vacancy=None) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]]:
    depts = db.session.scalars(
        select(Department)
        .where(Department.company_id == g.company.id, Department.is_active.is_(True))
        .order_by(func.lower(Department.name))
    ).all()
    dept_options = [("", "General / None")] + [(str(d.id), d.name) for d in depts]
    status_options = [
        (VacancyStatus.PUBLISHED.value, "Published"),
        (VacancyStatus.DRAFT.value, "Draft"),
        (VacancyStatus.CLOSED.value, "Closed"),
    ]
    return dept_options, list(recruitment.EMPLOYMENT_TYPE_OPTIONS), status_options


@bp.route("/app/recruitment/vacancies/new", methods=["GET", "POST"])
@recruitment_required
def recruitment_vacancy_new():
    dept_options, emp_options, status_options = _vacancy_form_context()
    form = {
        "title": "",
        "department_id": "",
        "location": "",
        "employment_type": "Full-time",
        "positions_needed": "1",
        "description": "",
        "status": VacancyStatus.PUBLISHED.value,
    }
    errors: dict[str, str] = {}
    if request.method == "POST":
        form = {
            "title": request.form.get("title", ""),
            "department_id": request.form.get("department_id", ""),
            "location": request.form.get("location", ""),
            "employment_type": request.form.get("employment_type", "Full-time"),
            "positions_needed": request.form.get("positions_needed", "1"),
            "description": request.form.get("description", ""),
            "status": request.form.get("status", VacancyStatus.PUBLISHED.value),
        }
        vacancy, errors = recruitment.create_vacancy(g.company, g.staff_user, request.form)
        if vacancy is not None and not errors:
            flash(f"Vacancy '{vacancy.title}' saved ({vacancy.status_label}).", "success")
            return redirect(url_for("company.recruitment_home", tab="vacancies"))
    return render_template(
        "company/vacancy_form.html",
        mode="create",
        vacancy=None,
        form=form,
        errors=errors,
        dept_options=dept_options,
        emp_options=emp_options,
        status_options=status_options,
        **workspace_context("recruitment"),
    ), (422 if errors else 200)


@bp.route("/app/recruitment/vacancies/<uuid:vacancy_id>/edit", methods=["GET", "POST"])
@recruitment_required
def recruitment_vacancy_edit(vacancy_id):
    vacancy = recruitment.get_company_vacancy(g.company, g.staff_user, vacancy_id)
    if vacancy is None:
        abort(404)
    dept_options, emp_options, status_options = _vacancy_form_context(vacancy)
    form = {
        "title": vacancy.title,
        "department_id": str(vacancy.department_id) if vacancy.department_id else "",
        "location": vacancy.location or "",
        "employment_type": vacancy.employment_type,
        "positions_needed": str(getattr(vacancy, "positions_needed", 1) or 1),
        "description": vacancy.description,
        "status": vacancy.status,
    }
    errors: dict[str, str] = {}
    if request.method == "POST":
        form = {
            "title": request.form.get("title", ""),
            "department_id": request.form.get("department_id", ""),
            "location": request.form.get("location", ""),
            "employment_type": request.form.get("employment_type", ""),
            "positions_needed": request.form.get("positions_needed", str(getattr(vacancy, "positions_needed", 1) or 1)),
            "description": request.form.get("description", ""),
            "status": request.form.get("status", vacancy.status),
        }
        errors = recruitment.update_vacancy(g.company, g.staff_user, vacancy, request.form)
        if not errors:
            flash(f"Vacancy '{vacancy.title}' updated ({vacancy.status_label}).", "success")
            return redirect(url_for("company.recruitment_home", tab="vacancies"))
    return render_template(
        "company/vacancy_form.html",
        mode="edit",
        vacancy=vacancy,
        form=form,
        errors=errors,
        dept_options=dept_options,
        emp_options=emp_options,
        status_options=status_options,
        **workspace_context("recruitment"),
    ), (422 if errors else 200)


@bp.post("/app/recruitment/vacancies/<uuid:vacancy_id>/publish")
@recruitment_required
def recruitment_vacancy_publish(vacancy_id):
    vacancy = recruitment.get_company_vacancy(g.company, g.staff_user, vacancy_id)
    if vacancy is None:
        abort(404)
    recruitment.publish_vacancy(g.company, g.staff_user, vacancy)
    flash(f"Vacancy '{vacancy.title}' published to the public Vacancies page.", "success")
    return redirect(url_for("company.recruitment_home", tab="vacancies"))


@bp.post("/app/recruitment/general-cv-setting")
@recruitment_required
def recruitment_general_cv_setting():
    enabled = (request.form.get("accepts_general_cvs") or "").strip().lower() in ("1", "true", "on", "yes")
    recruitment.set_accepts_general_cvs(g.company, g.staff_user, enabled)
    flash(
        "General-interest CV submissions enabled."
        if enabled
        else "General-interest CV submissions disabled.",
        "success",
    )
    return redirect(url_for("company.recruitment_home", tab="vacancies"))


@bp.post("/app/assistant/message")
@staff_required()
def assistant_message():
    """Company staff assistant endpoint (staff_users of this active company only)."""
    ctx = resolve_assistant_context(AssistantScope.STAFF.value)
    return handle_assistant_request(ctx)


@bp.route("/app/knowledge", methods=["GET", "POST"])
@staff_required(StaffRole.COMPANY_ADMIN.value)
def knowledge_list():
    """Company Admin management of Public, Visitor, and Staff-only knowledge items."""
    form = {
        "title": "",
        "visibility": KnowledgeVisibility.PUBLIC.value,
        "content": "",
        "is_active": True,
    }
    errors: dict[str, str] = {}
    if request.method == "POST":
        form = {
            "title": request.form.get("title", ""),
            "visibility": request.form.get("visibility", KnowledgeVisibility.PUBLIC.value),
            "content": request.form.get("content", ""),
            "is_active": request.form.get("is_active") == "on",
        }
        item, errors = create_knowledge_item(g.company, g.staff_user, request.form)
        if item is not None and not errors:
            flash(f"Knowledge item '{item.title}' added ({item.visibility_label}).", "success")
            return redirect(url_for("company.knowledge_list"))

    items = list_company_knowledge(g.company, g.staff_user)
    return render_template(
        "company/knowledge.html",
        items=items,
        form=form,
        errors=errors,
        editing=None,
        visibility_options=VISIBILITY_OPTIONS,
        when=_when,
        **workspace_context("knowledge"),
    ), (422 if errors else 200)


@bp.route("/app/knowledge/<uuid:item_id>/edit", methods=["GET", "POST"])
@staff_required(StaffRole.COMPANY_ADMIN.value)
def knowledge_edit(item_id):
    item = get_company_knowledge_item(g.company, g.staff_user, item_id)
    if item is None:
        abort(404)
    form = {
        "title": item.title,
        "visibility": item.visibility,
        "content": item.content,
        "is_active": item.is_active,
    }
    errors: dict[str, str] = {}
    if request.method == "POST":
        form = {
            "title": request.form.get("title", ""),
            "visibility": request.form.get("visibility", item.visibility),
            "content": request.form.get("content", ""),
            "is_active": request.form.get("is_active") == "on",
        }
        errors = update_knowledge_item(g.company, g.staff_user, item, request.form)
        if not errors:
            flash(f"Knowledge item '{item.title}' updated.", "success")
            return redirect(url_for("company.knowledge_list"))

    items = list_company_knowledge(g.company, g.staff_user)
    return render_template(
        "company/knowledge.html",
        items=items,
        form=form,
        errors=errors,
        editing=item,
        visibility_options=VISIBILITY_OPTIONS,
        when=_when,
        **workspace_context("knowledge"),
    ), (422 if errors else 200)


@bp.post("/app/knowledge/<uuid:item_id>/toggle")
@staff_required(StaffRole.COMPANY_ADMIN.value)
def knowledge_toggle(item_id):
    item = get_company_knowledge_item(g.company, g.staff_user, item_id)
    if item is None:
        abort(404)
    is_active = toggle_knowledge_item(g.company, g.staff_user, item)
    flash(
        f"Knowledge item '{item.title}' {'activated' if is_active else 'deactivated'}.",
        "success",
    )
    return redirect(url_for("company.knowledge_list"))


@bp.route("/app/receptionists/<uuid:user_id>/reset", methods=["GET", "POST"])
@staff_required(StaffRole.COMPANY_ADMIN.value)
def receptionist_reset(user_id):
    user = _receptionist_or_404(user_id)
    if request.method == "GET":
        return staff_accounts.no_store(make_response(_render_receptionists(reset_target=user)))
    raw_password = request.form.get("password", "")
    errors = staff_accounts.reset_receptionist_password(
        g.company,
        user,
        raw_password,
        request.form.get("confirm_password", ""),
        actor_id=g.staff_user.id,
    )
    if errors:
        return _render_receptionists(reset_target=user, reset_errors=errors, code=422)
    return staff_accounts.no_store(
        make_response(
            _render_receptionists(
                one_time_credentials={
                    "mode": "reset",
                    "company_code": g.company.slug,
                    "full_name": user.full_name,
                    "login_id": user.login_id,
                    "password": raw_password,
                },
            )
        )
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
@staff_required(StaffRole.COMPANY_ADMIN.value)
def change_password():
    errors = {}
    was_forced = bool(getattr(g.staff_user, "must_change_password", False))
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
            if was_forced:
                return redirect(url_for(HOME[g.staff_user.role]))
            return redirect(url_for("company.change_password"))
    return render_template(
        "company/password.html",
        errors=errors,
        must_change=was_forced,
        **workspace_context("password"),
    ), (422 if errors else 200)