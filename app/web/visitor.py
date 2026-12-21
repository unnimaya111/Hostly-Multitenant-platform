"""Global Visitor Portal (D1): auth, security, dashboard, Stage 5 booking, reschedule, cancel & notifications."""
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import (
    Blueprint,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.ai.context import resolve_assistant_context
from app.ai.service import handle_assistant_request
from app.extensions import db, limiter
from app.models.appointments import Appointment
from app.models.assistant import AssistantScope
from app.models.visits import Visit
from app.security.auth import (
    COOKIES,
    clear_auth_cookie,
    end_session,
    set_auth_cookie,
    start_session,
)
from app.security.permissions import get_visitor, safe_next_url, visitor_required
from app.security.tenancy import resolve_company, visitor_context
from app.services import appointments, audit, recruitment, staff_accounts, visitors
from app.services.directory import parse_uuid
from app.web.public import _public_company_cards

bp = Blueprint("visitor", __name__, url_prefix="/visitor")

GENERIC_VISITOR_LOGIN_ERROR = (
    "The email or password is not correct, or the account is temporarily locked."
)


def _when_local(moment, tz_name: str = "UTC") -> str:
    if not moment:
        return "—"
    try:
        tz = ZoneInfo(tz_name or "UTC")
    except ZoneInfoNotFoundError:
        tz = UTC
    return moment.astimezone(tz).strftime("%d %b %Y, %H:%M")


def _visitor_workspace_context(active: str) -> dict:
    user = g.visitor
    nav = [
        {"group": "Visitor", "key": "dashboard", "label": "Dashboard", "href": url_for("visitor.dashboard")},
        {"group": "Visitor", "key": "book", "label": "Book a visit", "href": url_for("visitor.book_visit")},
        {"group": "Explore", "key": "jobs", "label": "Vacancies", "href": url_for("public.jobs")},
        {"group": "Explore", "key": "companies", "label": "Find a company", "href": url_for("public.companies")},
        {"group": "Account", "key": "security", "label": "Profile & security", "href": url_for("visitor.account")},
    ]
    return {
        "shell_class": "visitor",
        "nav_items": nav,
        "active": active,
        "user_name": user.full_name,
        "user_role": user.role_label,
        "logout_url": url_for("visitor.logout"),
        "when_local": _when_local,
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
    featured_visit = _arrival_visit(data["featured"]) if data["featured"] is not None else None
    companies = _public_company_cards(limit=6)
    active_tab = request.args.get("tab", "notifications")
    if active_tab not in ("notifications", "appointments", "history", "applications"):
        active_tab = "notifications"
    return render_template(
        "visitor/dashboard.html",
        visitor=g.visitor,
        companies=companies,
        active_tab=active_tab,
        featured_visit=featured_visit,
        applications=job_applications,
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
    companies = _public_company_cards(limit=20)
    return render_template(
        "visitor/book.html",
        visitor=g.visitor,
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
    if dept_uuid and parsed_date is not None:
        slots, slot_msg = appointments.available_slots_for_date(
            company, dept_uuid, parsed_date, exclude_appointment_id=exclude_id
        )
    elif not dept_options:
        slot_msg = "This company does not have active departments available for booking yet."
    elif parsed_date is None:
        slot_msg = "Enter a valid date (YYYY-MM-DD)."

    return {
        "dept_options": [("", "Choose department…"), *dept_options] if dept_options else [],
        "selected_dept": str(dept_uuid) if dept_uuid else selected_dept,
        "selected_date": chosen_date_str,
        "selected_slot": raw_slot,
        "min_date": today_str,
        "slots": slots,
        "slot_options": [("", "Choose a time slot…"), *[(s["value"], f"{s['label']} ({s['remaining']} left)") for s in slots]]
        if slots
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

    slots, msg = appointments.available_slots_for_date(
        company, dept_uuid, target_date, exclude_appointment_id=exclude_id
    )
    return jsonify(
        slots=[
            {"value": s["value"], "label": f"{s['label']} ({s['remaining']} left)"}
            for s in slots
        ],
        message=msg,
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
    return redirect(url_for("visitor.dashboard", tab="notifications"))


@bp.post("/notifications/read-all")
@visitor_required
def notifications_read_all():
    count = appointments.mark_all_notifications_read(g.visitor)
    flash(
        f"Marked {count} notification(s) as read." if count else "All notifications are already read.",
        "info",
    )
    return redirect(url_for("visitor.dashboard", tab="notifications"))


@bp.route("/vacancies/<uuid:vacancy_id>/apply", methods=["GET", "POST"])
@visitor_required
def apply_vacancy(vacancy_id):
    """Vacancy-specific application submission (signed-in visitors only)."""
    company, vacancy = recruitment.get_public_vacancy(vacancy_id)
    if company is None or vacancy is None:
        abort(404)

    existing_active = recruitment.visitor_has_active_vacancy_application(
        company.id, vacancy.id, g.visitor.id
    )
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


@bp.post("/assistant/message")
@visitor_required
def assistant_message():
    """Signed-in visitor assistant endpoint."""
    ctx = resolve_assistant_context(AssistantScope.VISITOR.value)
    return handle_assistant_request(ctx)


@bp.post("/companies/<slug>/assistant/message")
@visitor_required
def company_assistant_message(slug: str):
    """Signed-in visitor assistant scoped to one approved company (Public + Visitor items)."""
    ctx = resolve_assistant_context(AssistantScope.VISITOR.value, company_slug=slug)
    return handle_assistant_request(ctx)
