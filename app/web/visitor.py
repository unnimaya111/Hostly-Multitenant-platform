"""Global Visitor Portal (D1): auth, security, dashboard, Stage 5 booking, reschedule, cancel & notifications."""
from datetime import UTC, date, datetime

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
    session,
    url_for,
)
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload
from werkzeug.exceptions import HTTPException

from app.ai import actions as ai_actions
from app.ai.context import resolve_assistant_context
from app.ai.service import handle_assistant_request
from app.extensions import db, limiter
from app.models.appointments import Appointment
from app.models.assistant import AssistantScope
from app.models.company import Company
from app.models.visits import Visit
from app.security.auth import (
    COOKIES,
    clear_auth_cookie,
    end_session,
    set_auth_cookie,
    start_session,
)
from app.security.permissions import get_visitor, safe_next_url, visitor_required
from app.security.tenancy import resolve_company, set_visitor, tenant_context, visitor_context
from app.services import appointments, audit, communication, recruitment, staff_accounts, visitors
from app.services.directory import parse_uuid
from app.services.timefmt import (
    DEFAULT_DISPLAY_TIMEZONE,
    format_date_short,
    format_friendly_datetime,
    format_time_12h,
    short_tz_label,
)
from app.web.public import _public_company_cards

bp = Blueprint("visitor", __name__, url_prefix="/visitor")

GENERIC_VISITOR_LOGIN_ERROR = (
    "The email or password is not correct, or the account is temporarily locked."
)


def _when_local(moment, tz_name: str = DEFAULT_DISPLAY_TIMEZONE) -> str:
    return format_friendly_datetime(moment, tz_name, include_tz=False)


def _visitor_workspace_context(active: str) -> dict:
    user = g.visitor
    nav = [
        {"group": "", "key": "dashboard", "label": "Dashboard", "href": url_for("visitor.dashboard")},
        {"group": "", "key": "book", "label": "Book a visit", "href": url_for("visitor.book_visit")},
        {"group": "", "key": "jobs", "label": "Vacancies", "href": url_for("public.jobs")},
    ]
    bell_rows, bell_unread = appointments.visitor_bell_notifications(user.id, limit=10)
    next_url = request.full_path.rstrip("?") if request.query_string else request.path
    bell_items = [
        {
            "id": str(n.id),
            "title": n.title,
            "message": n.message,
            "created_label": format_friendly_datetime(n.created_at, DEFAULT_DISPLAY_TIMEZONE),
            "is_read": bool(n.is_read),
            "href": (
                url_for("visitor.appointment_detail", appt_id=n.appointment_id)
                if n.appointment_id
                else (
                    url_for("visitor.dashboard", tab="applications")
                    if n.category == "recruitment"
                    else url_for("visitor.dashboard")
                )
            ),
            "mark_read_url": url_for("visitor.notification_read", notif_id=n.id),
        }
        for n in bell_rows
    ]
    try:
        v_feed = communication.build_conversations_feed(
            "visitor",
            visitor=user,
            seen_map=session.get("seen_threads"),
        )
        msg_bell_items = [
            {
                "id": f"msg-{t['id']}",
                "thread_id": t["id"],
                "title": f"New reply · {t.get('title') or t.get('company_name') or 'Reception'}",
                "message": t.get("preview") or "Unread message in Conversations.",
                "created_label": t.get("last_message_at") or "",
                "is_read": False,
                "href": url_for(
                    "visitor.dashboard",
                    open_conversations="1",
                    thread=t["id"],
                    channel="visitor_reception",
                ),
                "mark_read_url": None,
            }
            for t in v_feed.get("threads", [])
            if t.get("unread")
        ]
        if msg_bell_items:
            bell_items = msg_bell_items + bell_items
            bell_unread += len(msg_bell_items)
    except (SQLAlchemyError, RuntimeError, ValueError, LookupError):
        msg_bell_items = []
    return {
        "shell_class": "visitor",
        "nav_items": nav,
        "active": active,
        "user_name": user.full_name,
        "user_role": user.role_label,
        "account_url": url_for("visitor.account"),
        "logout_url": url_for("visitor.logout"),
        "when_local": _when_local,
        "bell_ctx": {
            "unread_count": bell_unread,
            "items": bell_items,
            "can_mark_read": True,
            "mark_all_url": url_for("visitor.notifications_read_all"),
            "next_url": next_url,
        },
    }


def _arrival_visit(appt: Appointment | None) -> Visit | None:
    if appt is None:
        return None
    with visitor_context(g.visitor.id):
        return db.session.scalar(
            select(Visit)
            .where(Visit.company_id == appt.company_id, Visit.appointment_id == appt.id)
            .order_by(Visit.checked_in_at.desc())
            .limit(1)
        )


def _visitor_appointment_or_404(appt_id) -> Appointment:
    with visitor_context(g.visitor.id):
        appt = db.session.scalar(
            select(Appointment)
            .options(
                joinedload(Appointment.company),
                joinedload(Appointment.department),
                joinedload(Appointment.history),
            )
            .where(Appointment.id == appt_id, Appointment.visitor_id == g.visitor.id)
        )
    if appt is None:
        abort(404)
    appointments.attach_department_names([appt])
    return appt


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute;40 per hour", methods=["POST"])
def login():
    next_url = safe_next_url(request.values.get("next"))
    if get_visitor() is not None:
        return redirect(next_url or url_for("visitor.dashboard"))

    error = None
    email = ""
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()[:254]
        password = request.form.get("password", "")
        account = visitors.authenticate_visitor(email, password)
        if account is not None:
            token = start_session("visitor", account.id)
            db.session.commit()
            response = redirect(next_url or url_for("visitor.dashboard"))
            set_auth_cookie(response, "visitor", token)
            return response
        error = GENERIC_VISITOR_LOGIN_ERROR

    return render_template(
        "visitor/auth.html",
        mode="login",
        email=email,
        form={},
        errors={},
        error=error,
        next_url=next_url,
    ), (401 if error else 200)


@bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per minute;30 per hour", methods=["POST"])
def register():
    next_url = safe_next_url(request.values.get("next"))
    if get_visitor() is not None:
        return redirect(next_url or url_for("visitor.dashboard"))

    form: dict[str, str] = {}
    errors: dict[str, str] = {}
    if request.method == "POST":
        form = {
            "full_name": request.form.get("full_name", ""),
            "email": request.form.get("email", ""),
            "phone": request.form.get("phone", ""),
        }
        account, errors = visitors.register_visitor(
            full_name=request.form.get("full_name"),
            email=request.form.get("email"),
            phone=request.form.get("phone"),
            password=request.form.get("password", ""),
            confirm_password=request.form.get("confirm_password", ""),
        )
        if account is not None and not errors:
            token = start_session("visitor", account.id)
            db.session.commit()
            flash("Your visitor account is ready.", "success")
            response = redirect(next_url or url_for("visitor.dashboard"))
            set_auth_cookie(response, "visitor", token)
            return response

    return render_template(
        "visitor/auth.html",
        mode="register",
        email="",
        form=form,
        errors=errors,
        error=None,
        next_url=next_url,
    ), (422 if errors else 200)


@bp.post("/logout")
@visitor_required
def logout():
    end_session("visitor", request.cookies.get(COOKIES["visitor"][0]))
    audit.record(
        "visitor.logout",
        actor_audience="visitor",
        actor_id=g.visitor.id,
        target_type="visitor",
        target_id=g.visitor.id,
    )
    db.session.commit()
    response = redirect(url_for("public.access", tab="visitor"))
    clear_auth_cookie(response, "visitor")
    return response


@bp.get("/")
@visitor_required
def dashboard():
    data = appointments.visitor_dashboard_data(g.visitor.id)
    job_applications = recruitment.list_visitor_applications(g.visitor.id)
    pending_apps = [
        a for a in job_applications if a.status in ("Received", "In review", "Shortlisted")
    ]
    offer_apps = [
        a for a in job_applications if a.status in ("Offer sent", "Offer accepted", "Hired")
    ]
    closed_apps = [
        a for a in job_applications if a.status in ("Not selected", "Offer declined")
    ]
    offer_awaiting_count = sum(1 for a in job_applications if a.status == "Offer sent")
    featured_visit = _arrival_visit(data["featured"]) if data["featured"] is not None else None
    companies = _public_company_cards(limit=6)
    active_tab = request.args.get("tab", "appointments")
    if active_tab not in ("appointments", "history", "applications"):
        active_tab = "appointments"
    return render_template(
        "visitor/dashboard.html",
        visitor=g.visitor,
        companies=companies,
        active_tab=active_tab,
        featured_visit=featured_visit,
        applications=job_applications,
        pending_apps=pending_apps,
        offer_apps=offer_apps,
        closed_apps=closed_apps,
        offer_awaiting_count=offer_awaiting_count,
        **data,
        **_visitor_workspace_context("dashboard"),
    )


def _render_account(*, profile_form=None, profile_errors=None, pw_errors=None, code=200):
    return (
        render_template(
            "visitor/account.html",
            visitor=g.visitor,
            profile_form=profile_form
            or {"full_name": g.visitor.full_name, "phone": g.visitor.phone or ""},
            profile_errors=profile_errors or {},
            pw_errors=pw_errors or {},
            **_visitor_workspace_context("security"),
        ),
        code,
    )


@bp.route("/account", methods=["GET", "POST"])
@bp.route("/account/password", methods=["GET", "POST"])
@visitor_required
def account():
    if request.method == "POST":
        action = (request.form.get("action") or "password").strip()
        if action == "profile":
            errors = visitors.update_visitor_profile(
                g.visitor,
                full_name=request.form.get("full_name"),
                phone=request.form.get("phone"),
            )
            if not errors:
                flash("Profile updated.", "success")
                return redirect(url_for("visitor.account"))
            return _render_account(
                profile_form={
                    "full_name": request.form.get("full_name", ""),
                    "phone": request.form.get("phone", ""),
                },
                profile_errors=errors,
                code=422,
            )

        pw_errors = staff_accounts.change_own_password(
            "visitor",
            g.visitor,
            g.auth_session.id,
            request.form.get("current_password", ""),
            request.form.get("new_password", ""),
            request.form.get("confirm_password", ""),
        )
        if not pw_errors:
            flash("Password updated. Other active sessions were signed out.", "success")
            return redirect(url_for("visitor.account"))
        return _render_account(pw_errors=pw_errors, code=422)

    return _render_account()


@bp.get("/book")
@visitor_required
def book_visit():
    q = " ".join((request.args.get("q") or "").split())[:100]
    companies = _public_company_cards(query_text=q or None, limit=20)
    return render_template(
        "visitor/book.html",
        visitor=g.visitor,
        q=q,
        companies=companies,
        **_visitor_workspace_context("book"),
    )


def _booking_context(company, details, *, raw_dept=None, raw_date=None, raw_slot="", exclude_id=None):
    dept_options = details["department_options"]
    selected_dept = raw_dept or (dept_options[0][0] if dept_options else "")
    dept_uuid = parse_uuid(selected_dept)

    tz = appointments._company_tz(company)
    today_str = datetime.now(UTC).astimezone(tz).date().isoformat()
    chosen_date_str = (raw_date or "").strip() or today_str
    parsed_date = None
    try:
        parsed_date = date.fromisoformat(chosen_date_str)
    except ValueError:
        parsed_date = None

    slots: list[dict] = []
    slot_msg: str | None = None
    is_closed_day = False
    next_open = None
    if dept_uuid and parsed_date is not None:
        with tenant_context(company.id):
            is_closed_day = appointments.is_date_closed(company, parsed_date) is not None
        slots, slot_msg = appointments.available_slots_for_date(
            company, dept_uuid, parsed_date, exclude_appointment_id=exclude_id
        )
        if is_closed_day or not slots:
            next_open = appointments.find_next_open_date(
                company, dept_uuid, parsed_date, exclude_appointment_id=exclude_id
            )
    elif not dept_options:
        slot_msg = "This company does not have active departments available for booking yet."
    elif parsed_date is None:
        slot_msg = "Enter a valid date (YYYY-MM-DD)."

    tz_short = short_tz_label(company.timezone)
    slot_chips = [{"value": s["value"], "label": format_time_12h(s["start_time"])} for s in slots]
    return {
        "dept_options": [("", "Choose department…"), *dept_options] if dept_options else [],
        "selected_dept": str(dept_uuid) if dept_uuid else selected_dept,
        "selected_date": chosen_date_str,
        "selected_slot": raw_slot,
        "min_date": today_str,
        "slots": slots,
        "slot_chips": slot_chips,
        "tz_short": tz_short,
        "next_open_date": next_open.isoformat() if next_open else None,
        "next_open_label": format_date_short(next_open) if next_open else None,
        "is_closed_day": is_closed_day,
        "all_full": (not is_closed_day and not slots and bool(dept_uuid) and parsed_date is not None),
        "slot_options": [("", "Choose a time slot…"), *[(s["value"], s["label"]) for s in slot_chips]]
        if slot_chips
        else [("", "No available slots")],
        "slot_msg": slot_msg,
    }


@bp.route("/companies/<slug>", methods=["GET", "POST"])
@visitor_required
def company_entry(slug: str):
    company, details = visitors.active_company_entry_context(slug)
    if company is None or details is None:
        abort(404)
    g.company = company

    errors: dict[str, str] = {}
    form_purpose = ""
    raw_dept = request.values.get("department_id")
    raw_date = request.values.get("scheduled_date")
    raw_slot = request.values.get("slot_time", "")

    if request.method == "POST":
        form_purpose = request.form.get("purpose", "")
        intent = (request.form.get("intent") or "submit").strip()
        if intent == "check_slots":
            ctx = _booking_context(
                company, details, raw_dept=raw_dept, raw_date=raw_date, raw_slot=raw_slot
            )
            return render_template(
                "visitor/company_entry.html",
                visitor=g.visitor,
                company=company,
                details=details,
                purpose=form_purpose,
                errors={},
                **ctx,
                **_visitor_workspace_context("book"),
            )

        appt, errors = appointments.create_appointment(
            g.visitor,
            company,
            department_id=parse_uuid(raw_dept),
            scheduled_date=raw_date,
            slot_time=raw_slot,
            purpose=form_purpose,
        )
        if appt is not None and not errors:
            flash(
                f"Appointment request {appt.reference} submitted for approval.",
                "success",
            )
            return redirect(url_for("visitor.appointment_detail", appt_id=appt.id))

    ctx = _booking_context(
        company, details, raw_dept=raw_dept, raw_date=raw_date, raw_slot=raw_slot
    )
    return render_template(
        "visitor/company_entry.html",
        visitor=g.visitor,
        company=company,
        details=details,
        purpose=form_purpose,
        errors=errors,
        **ctx,
        **_visitor_workspace_context("book"),
    ), (422 if errors else 200)


@bp.get("/companies/<slug>/slots")
@visitor_required
def company_slots(slug: str):
    company, details = visitors.active_company_entry_context(slug)
    if company is None or details is None:
        abort(404)
    dept_uuid = parse_uuid(request.args.get("department_id"))
    raw_date = (request.args.get("date") or "").strip()
    exclude_id = parse_uuid(request.args.get("exclude_id"))
    try:
        target_date = date.fromisoformat(raw_date)
    except ValueError:
        return jsonify(slots=[], message="Enter a valid date (YYYY-MM-DD)."), 400
    if not dept_uuid:
        return jsonify(slots=[], message="Choose a department."), 400

    with tenant_context(company.id):
        is_closed = appointments.is_date_closed(company, target_date) is not None
    slots, msg = appointments.available_slots_for_date(
        company, dept_uuid, target_date, exclude_appointment_id=exclude_id
    )
    next_open = (
        appointments.find_next_open_date(
            company, dept_uuid, target_date, exclude_appointment_id=exclude_id
        )
        if (is_closed or not slots)
        else None
    )
    return jsonify(
        slots=[
            {"value": s["value"], "label": format_time_12h(s["start_time"])}
            for s in slots
        ],
        message=msg,
        is_closed=is_closed,
        all_full=(not is_closed and not slots),
        next_open_date=next_open.isoformat() if next_open else None,
        next_open_label=format_date_short(next_open) if next_open else None,
        tz_short=short_tz_label(company.timezone),
    )


@bp.get("/appointments/<uuid:appt_id>")
@visitor_required
def appointment_detail(appt_id):
    appt = _visitor_appointment_or_404(appt_id)
    visit = _arrival_visit(appt)
    can_modify = appt.status in appointments.ACTIVE_LIST_STATUSES and visit is None
    return render_template(
        "visitor/appointment_detail.html",
        visitor=g.visitor,
        appt=appt,
        visit=visit,
        can_modify=can_modify,
        **_visitor_workspace_context("dashboard"),
    )


@bp.route("/appointments/<uuid:appt_id>/reschedule", methods=["GET", "POST"])
@visitor_required
def appointment_reschedule(appt_id):
    appt = _visitor_appointment_or_404(appt_id)
    company, details = visitors.active_company_entry_context(appt.company.slug)
    if company is None or details is None:
        flash("This company is not currently accepting schedule changes.", "error")
        return redirect(url_for("visitor.appointment_detail", appt_id=appt.id))

    errors: dict[str, str] = {}
    raw_dept = request.values.get("department_id") or str(appt.department_id)
    raw_date = request.values.get("scheduled_date") or appt.scheduled_date.isoformat()
    raw_slot = request.values.get("slot_time") or ""

    if request.method == "POST" and (request.form.get("intent") or "submit").strip() != "check_slots":
        errors = appointments.reschedule_by_visitor(
            g.visitor,
            appt,
            company,
            department_id=parse_uuid(raw_dept),
            scheduled_date=raw_date,
            slot_time=raw_slot,
        )
        if not errors:
            flash(
                f"Appointment {appt.reference} rescheduled and sent for approval.",
                "success",
            )
            return redirect(url_for("visitor.appointment_detail", appt_id=appt.id))

    ctx = _booking_context(
        company,
        details,
        raw_dept=raw_dept,
        raw_date=raw_date,
        raw_slot=raw_slot,
        exclude_id=appt.id,
    )
    return render_template(
        "visitor/appointment_reschedule.html",
        visitor=g.visitor,
        appt=appt,
        company=company,
        errors=errors,
        **ctx,
        **_visitor_workspace_context("dashboard"),
    ), (422 if errors else 200)


@bp.post("/appointments/<uuid:appt_id>/cancel")
@visitor_required
def appointment_cancel(appt_id):
    appt = _visitor_appointment_or_404(appt_id)
    err = appointments.cancel_by_visitor(g.visitor, appt, appt.company)
    flash(err or f"Appointment {appt.reference} was cancelled.", "error" if err else "success")
    return redirect(url_for("visitor.appointment_detail", appt_id=appt.id))


@bp.post("/notifications/<uuid:notif_id>/read")
@visitor_required
def notification_read(notif_id):
    if not appointments.mark_notification_read(g.visitor, notif_id):
        abort(404)
    target = safe_next_url(request.form.get("next"))
    return redirect(target or url_for("visitor.dashboard", tab="notifications"))


@bp.post("/notifications/read-all")
@visitor_required
def notifications_read_all():
    count = appointments.mark_all_notifications_read(g.visitor)
    flash(
        f"Marked {count} notification(s) as read." if count else "All notifications are already read.",
        "info",
    )
    target = safe_next_url(request.form.get("next"))
    return redirect(target or url_for("visitor.dashboard"))


@bp.route("/vacancies/<uuid:vacancy_id>/apply", methods=["GET", "POST"])
@visitor_required
def apply_vacancy(vacancy_id):
    """Vacancy-specific application submission (signed-in visitors only)."""
    company, vacancy = recruitment.get_public_vacancy(vacancy_id)
    if company is None or vacancy is None:
        abort(404)

    existing_active = recruitment.visitor_vacancy_application(
        company.id, vacancy.id, g.visitor.id
    )
    capacity = recruitment.vacancy_capacity_summary(company.id, vacancy)
    form = {
        "phone": g.visitor.phone or "",
        "cover_note": "",
        "consent": False,
    }
    errors: dict[str, str] = {}

    if request.method == "POST":
        form = {
            "phone": request.form.get("phone", ""),
            "cover_note": request.form.get("cover_note", ""),
            "consent": request.form.get("consent") == "on",
        }
        application, errors = recruitment.submit_vacancy_application(
            company,
            vacancy.id,
            g.visitor,
            phone=request.form.get("phone"),
            cover_note=request.form.get("cover_note"),
            consent=request.form.get("consent") == "on",
            cv_upload=request.files.get("cv"),
        )
        if application is not None and not errors:
            flash(f"Application {application.reference} submitted.", "success")
            return redirect(url_for("visitor.application_detail", application_id=application.id))

    return render_template(
        "visitor/apply.html",
        mode="vacancy",
        company=company,
        vacancy=vacancy,
        visitor=g.visitor,
        existing_active=existing_active,
        capacity=capacity,
        form=form,
        errors=errors,
        **_visitor_workspace_context("jobs"),
    ), (422 if errors else 200)


@bp.route("/companies/<slug>/general-cv", methods=["GET", "POST"])
@visitor_required
def apply_general(slug: str):
    """General-interest CV submission when enabled by an active company."""
    company = resolve_company(slug)
    if not recruitment.is_company_publicly_eligible(company):
        abort(404)
    if not company.accepts_general_cvs:
        abort(403)

    existing_active = recruitment.visitor_has_active_general_submission(company.id, g.visitor.id)
    form = {
        "phone": g.visitor.phone or "",
        "cover_note": "",
        "consent": False,
    }
    errors: dict[str, str] = {}

    if request.method == "POST":
        form = {
            "phone": request.form.get("phone", ""),
            "cover_note": request.form.get("cover_note", ""),
            "consent": request.form.get("consent") == "on",
        }
        submission, errors = recruitment.submit_general_cv(
            company,
            g.visitor,
            phone=request.form.get("phone"),
            cover_note=request.form.get("cover_note"),
            consent=request.form.get("consent") == "on",
            cv_upload=request.files.get("cv"),
        )
        if submission is not None and not errors:
            flash(f"General-interest CV submission {submission.reference} received.", "success")
            return redirect(url_for("visitor.application_detail", application_id=submission.id))

    return render_template(
        "visitor/apply.html",
        mode="general",
        company=company,
        vacancy=None,
        visitor=g.visitor,
        existing_active=existing_active,
        form=form,
        errors=errors,
        **_visitor_workspace_context("jobs"),
    ), (422 if errors else 200)


@bp.get("/applications/<uuid:application_id>")
@visitor_required
def application_detail(application_id):
    """Visitor's own application status, messages, history, and CV metadata."""
    application = recruitment.get_visitor_application(g.visitor.id, application_id)
    if application is None:
        abort(404)
    return render_template(
        "visitor/application_detail.html",
        visitor=g.visitor,
        application=application,
        **_visitor_workspace_context("dashboard"),
    )


@bp.post("/applications/<uuid:application_id>/offer-response")
@visitor_required
def application_offer_response(application_id):
    """Authenticated candidate accepts or declines their own recruitment offer."""
    existing = recruitment.get_visitor_application(g.visitor.id, application_id)
    if existing is None:
        abort(404)
    ok, msg = recruitment.respond_to_offer(
        g.visitor,
        application_id,
        request.form.get("decision"),
        note=request.form.get("note"),
    )
    if not ok:
        refreshed = recruitment.get_visitor_application(g.visitor.id, application_id) or existing
        return render_template(
            "visitor/application_detail.html",
            visitor=g.visitor,
            application=refreshed,
            offer_error=msg,
            **_visitor_workspace_context("dashboard"),
        ), 422
    flash(msg, "success")
    return redirect(url_for("visitor.application_detail", application_id=application_id))


def _visitor_json_session_or_401():
    visitor = get_visitor()
    if visitor is not None:
        g.visitor = visitor
        set_visitor(visitor.id)
        return visitor, None
    return None, staff_accounts.no_store(
        make_response(
            jsonify(
                {
                    "error": "Your visitor session expired. Please sign in again.",
                    "status": "unauthenticated",
                    "login_url": url_for("visitor.login"),
                }
            ),
            401,
        )
    )


@bp.post("/assistant/message")
def assistant_message():
    """Signed-in visitor assistant endpoint."""
    if get_visitor() is None and "application/json" in (request.headers.get("Accept") or "").lower():
        return _visitor_json_session_or_401()[1]
    return visitor_required(_assistant_message_impl)()


def _assistant_message_impl():
    ctx = resolve_assistant_context(AssistantScope.VISITOR.value)
    return handle_assistant_request(ctx)


@bp.post("/companies/<slug>/assistant/message")
def company_assistant_message(slug: str):
    """Signed-in visitor assistant scoped to one approved company (Public + Visitor items)."""
    if get_visitor() is None and "application/json" in (request.headers.get("Accept") or "").lower():
        return _visitor_json_session_or_401()[1]
    return visitor_required(_company_assistant_message_impl)(slug)


def _company_assistant_message_impl(slug: str):
    ctx = resolve_assistant_context(AssistantScope.VISITOR.value, company_slug=slug)
    return handle_assistant_request(ctx)


@bp.post("/assistant/actions/<token>/confirm")
def confirm_assistant_action(token: str):
    """Confirm and execute a pending single-use visitor assistant action."""
    visitor, err_resp = _visitor_json_session_or_401()
    if err_resp is not None:
        return err_resp
    req_lang = "ml" if (request.args.get("lang") == "ml") else "en"
    payload, status_code = ai_actions.confirm_action(visitor, token, response_language=req_lang)
    return staff_accounts.no_store(make_response(jsonify(payload), status_code))


@bp.post("/assistant/actions/<token>/cancel")
def cancel_assistant_action(token: str):
    """Cancel a pending single-use visitor assistant action."""
    visitor, err_resp = _visitor_json_session_or_401()
    if err_resp is not None:
        return err_resp
    req_lang = "ml" if (request.args.get("lang") == "ml") else "en"
    payload, status_code = ai_actions.cancel_action(visitor, token, response_language=req_lang)
    return staff_accounts.no_store(make_response(jsonify(payload), status_code))


@bp.get("/messages")
@visitor_required
def messages_inbox():
    """Legacy visitor Messages URL redirects cleanly to Assistant -> Conversations."""
    return redirect(
        url_for(
            "visitor.dashboard",
            open_conversations="1",
            thread=(request.args.get("thread") or None),
            company=(request.args.get("company") or None),
            channel="visitor_reception",
        )
    )


@bp.get("/messages/feed")
def messages_feed():
    visitor, err_resp = _visitor_json_session_or_401()
    if err_resp is not None:
        return err_resp
    feed = communication.build_conversations_feed(
        "visitor", visitor=visitor, seen_map=session.get("seen_threads")
    )
    return staff_accounts.no_store(make_response(jsonify(feed), 200))


@bp.get("/messages/unread")
def messages_unread():
    visitor = get_visitor()
    if visitor is None:
        return staff_accounts.no_store(make_response(jsonify(unread=0), 200))
    unread = communication.count_unread_for_actor(
        "visitor", visitor=visitor, seen_map=session.get("seen_threads")
    )
    return staff_accounts.no_store(make_response(jsonify(unread=unread), 200))


@bp.get("/messages/companies")
@visitor_required
def messages_companies():
    return staff_accounts.no_store(
        make_response(jsonify(companies=communication.list_visitor_target_companies(g.visitor)), 200)
    )


@bp.post("/messages/start")
def messages_start():
    is_json = request.is_json or "application/json" in (request.headers.get("Accept") or "").lower()
    if is_json:
        visitor, err_resp = _visitor_json_session_or_401()
        if err_resp is not None:
            return err_resp
    elif get_visitor() is None:
        return redirect(url_for("visitor.login", next=request.full_path))
    else:
        g.visitor = get_visitor()
        visitor = g.visitor
        set_visitor(visitor.id)

    body = request.get_json(silent=True) if request.is_json else None
    src = body if isinstance(body, dict) else request.form
    slug = (src.get("company_slug") or "").strip().lower()
    raw_cid = parse_uuid(src.get("company_id"))
    raw_ctx_cid = parse_uuid(src.get("context_company_id"))
    raw_appt_id = parse_uuid(src.get("appointment_id"))
    message_text = src.get("message")
    subject = src.get("subject")

    if raw_appt_id is not None and raw_cid is None:
        with visitor_context(visitor.id):
            appt = db.session.scalar(
                select(Appointment).where(
                    Appointment.id == raw_appt_id,
                    Appointment.visitor_id == visitor.id,
                )
            )
        if appt is not None:
            raw_cid = appt.company_id

    if raw_cid is None and slug:
        comp_by_slug = db.session.scalar(select(Company).where(Company.slug == slug))
        if comp_by_slug is not None:
            raw_cid = comp_by_slug.id

    comp = None
    if raw_cid is not None or raw_ctx_cid is not None:
        try:
            resolved_cid, _allowed = communication.resolve_contact_company(
                visitor,
                requested_company_id=raw_cid,
                context_company_id=raw_ctx_cid,
            )
        except HTTPException:
            if is_json:
                return staff_accounts.no_store(
                    make_response(jsonify(error="You are not authorised to contact that company."), 403)
                )
            abort(403)
        if resolved_cid is not None:
            comp = db.session.get(Company, resolved_cid)
    else:
        resolved_cid, _allowed = communication.resolve_contact_company(visitor)
        if resolved_cid is not None:
            comp = db.session.get(Company, resolved_cid)

    thread, err = communication.start_visitor_reception_thread(
        visitor,
        comp,
        message_text=message_text,
        subject=subject,
    )
    if err or thread is None:
        if is_json:
            return staff_accounts.no_store(
                make_response(jsonify(error=err or "Unable to start conversation."), 422)
            )
        flash(err or "Unable to start conversation.", "error")
        return redirect(url_for("visitor.messages_inbox", company=slug))

    if is_json:
        session["seen_threads"] = communication.mark_thread_seen_in_map(
        session.get("seen_threads"), thread, viewer_role="visitor"
    )
        tz = (comp.timezone if comp else None) or DEFAULT_DISPLAY_TIMEZONE
        data = communication._serialize_feed_thread(
            thread,
            viewer_role="visitor",
            tz_name=tz,
            seen_map=session.get("seen_threads"),
            detail_url=url_for("visitor.messages_thread", thread_id=thread.id),
            reply_url=url_for("visitor.messages_reply", thread_id=thread.id),
            close_url=None,
            history_url="",
        )
        return staff_accounts.no_store(make_response(jsonify(thread=data), 201))

    flash("Message sent to reception.", "success")
    return redirect(url_for("visitor.messages_inbox", thread=thread.id))


@bp.get("/messages/<uuid:thread_id>")
def messages_thread(thread_id):
    visitor, err_resp = _visitor_json_session_or_401()
    if err_resp is not None:
        return err_resp
    thread = communication.get_visitor_thread(visitor.id, thread_id)
    if thread is None:
        return staff_accounts.no_store(make_response(jsonify(error="Conversation not found."), 404))
    session["seen_threads"] = communication.mark_thread_seen_in_map(
        session.get("seen_threads"), thread, viewer_role="visitor"
    )
    tz = (thread.company.timezone if thread.company else None) or DEFAULT_DISPLAY_TIMEZONE
    data = communication._serialize_feed_thread(
        thread,
        viewer_role="visitor",
        tz_name=tz,
        seen_map=session.get("seen_threads"),
        detail_url=url_for("visitor.messages_thread", thread_id=thread.id),
        reply_url=url_for("visitor.messages_reply", thread_id=thread.id),
        close_url=None,
        history_url="",
    )
    return staff_accounts.no_store(make_response(jsonify(thread=data), 200))


@bp.post("/messages/<uuid:thread_id>/reply")
def messages_reply(thread_id):
    is_json = request.is_json or "application/json" in (request.headers.get("Accept") or "").lower()
    if is_json:
        visitor, err_resp = _visitor_json_session_or_401()
        if err_resp is not None:
            return err_resp
    elif get_visitor() is None:
        return redirect(url_for("visitor.login", next=url_for("visitor.messages_inbox", thread=thread_id)))
    else:
        g.visitor = get_visitor()
        visitor = g.visitor
        set_visitor(visitor.id)

    body = request.get_json(silent=True) if request.is_json else None
    src = body if isinstance(body, dict) else request.form
    existing = communication.get_visitor_thread(visitor.id, thread_id)
    if existing is None:
        if is_json:
            return staff_accounts.no_store(make_response(jsonify(error="Conversation not found."), 404))
        abort(404)

    updated, err = communication.reply_as_visitor(visitor, thread_id, src.get("message"))
    if err or updated is None:
        if is_json:
            return staff_accounts.no_store(
                make_response(jsonify(error=err or "Unable to send reply."), 422)
            )
        flash(err or "Unable to send reply.", "error")
        return redirect(url_for("visitor.messages_inbox", thread=thread_id))

    if updated is not None:
        session["seen_threads"] = communication.mark_thread_seen_in_map(
        session.get("seen_threads"), updated, viewer_role="visitor"
    )

    if is_json:
        tz = (updated.company.timezone if updated.company else None) or DEFAULT_DISPLAY_TIMEZONE
        data = communication._serialize_feed_thread(
            updated,
            viewer_role="visitor",
            tz_name=tz,
            seen_map=session.get("seen_threads"),
            detail_url=url_for("visitor.messages_thread", thread_id=updated.id),
            reply_url=url_for("visitor.messages_reply", thread_id=updated.id),
            close_url=None,
            history_url="",
        )
        return staff_accounts.no_store(make_response(jsonify(thread=data), 200))

    flash("Reply sent.", "success")
    return redirect(url_for("visitor.messages_inbox", thread=updated.id))
