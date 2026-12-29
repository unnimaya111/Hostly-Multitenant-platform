"""Physical reception desk operations: reference lookup, atomic check-in, walk-ins, and visit lifecycle (Stage 6)."""
import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models.appointments import Appointment, AppointmentHistory, AppointmentStatus
from app.models.base import utcnow
from app.models.company import Company
from app.models.directory import Department
from app.models.visits import Visit, VisitStatus, VisitType
from app.security.tenancy import tenant_context
from app.services import audit
from app.services.directory import (
    CONTROL_CHARS,
    EMAIL_PATTERN,
    PHONE_PATTERN,
    clean_filter,
    like_pattern,
    parse_uuid,
)

APPT_REF_RE = re.compile(r"^APT-[0-9A-F]{8}$")


def _clean_text(raw: str | None, maximum: int, label: str, *, required: bool) -> tuple[str | None, str | None]:
    raw_text = (raw or "").replace("\t", " ").replace("\r", " ").replace("\n", " ")
    if CONTROL_CHARS.search(raw_text):
        return None, f"{label} contains characters that are not allowed."
    cleaned = " ".join(raw_text.split())
    if required and not cleaned:
        return None, f"{label} is required."
    if len(cleaned) > maximum:
        return None, f"{label} must be at most {maximum} characters."
    return (cleaned or None), None


def _validate_appointment_for_checkin(
    company_id,
    raw_reference: str | None,
    *,
    for_update: bool,
) -> tuple[Appointment | None, str, str]:
    ref = (raw_reference or "").strip().upper()
    if not ref or not APPT_REF_RE.match(ref):
        return None, "not_found", "Enter a valid appointment reference (e.g. APT-1A2B3C4D)."

    stmt = (
        select(Appointment)
        .options(joinedload(Appointment.department), joinedload(Appointment.visitor))
        .where(
            Appointment.company_id == company_id,
            func.upper(Appointment.reference) == ref,
        )
    )
    if for_update:
        stmt = stmt.with_for_update(of=Appointment).execution_options(populate_existing=True)

    appt = db.session.scalar(stmt)
    if appt is None:
        return None, "not_found", "Appointment reference was not found for this company."
    if appt.status != AppointmentStatus.APPROVED.value:
        return (
            None,
            "not_approved",
            f"Appointment {appt.reference} has status {appt.display_status} and cannot check in.",
        )

    existing_visit = db.session.scalar(
        select(Visit.id).where(
            Visit.company_id == company_id,
            Visit.appointment_id == appt.id,
        )
    )
    if existing_visit is not None:
        return (
            None,
            "already_checked_in",
            f"Appointment {appt.reference} has already been checked in.",
        )

    if appt.visitor_id is not None:
        open_visitor_visit = db.session.scalar(
            select(Visit.id).where(
                Visit.company_id == company_id,
                Visit.visitor_id == appt.visitor_id,
                Visit.checked_out_at.is_(None),
            )
        )
        if open_visitor_visit is not None:
            return (
                None,
                "already_checked_in",
                "This visitor already has an open visit in progress.",
            )

    return appt, "valid", "Approved appointment verified and ready for check-in."


def lookup_appointment_for_desk(company: Company, raw_reference: str | None) -> dict:
    """Look up an approved appointment by APT- reference for reception check-in."""
    with tenant_context(company.id):
        appt, state, message = _validate_appointment_for_checkin(
            company.id, raw_reference, for_update=False
        )
        if state == "valid" and appt is not None:
            return {
                "valid": True,
                "state": "valid",
                "message": message,
                "appointment": appt,
            }
        return {
            "valid": False,
            "state": state,
            "message": message,
            "appointment": None,
        }


def check_in_appointment(
    staff_user,
    company: Company,
    raw_reference: str | None,
) -> tuple[Visit | None, str | None, str]:
    """Atomically lock an Approved appointment and create a checked-in Visit record."""
    now_utc = utcnow()
    with tenant_context(company.id):
        appt, state, message = _validate_appointment_for_checkin(
            company.id, raw_reference, for_update=True
        )
        if state != "valid" or appt is None:
            return None, state, message
        if appt.visitor is None:
            return None, "not_approved", "Visitor record is unavailable for this appointment."

        visit = Visit(
            company_id=company.id,
            appointment_id=appt.id,
            visitor_id=appt.visitor_id,
            department_id=appt.department_id,
            visit_type=VisitType.APPOINTMENT.value,
            status=VisitStatus.CHECKED_IN.value,
            visitor_name=appt.visitor.full_name,
            visitor_email=appt.visitor.email,
            visitor_phone=appt.visitor.phone,
            purpose=appt.purpose,
            checked_in_at=now_utc,
            checked_in_by_staff_id=staff_user.id,
        )
        db.session.add(visit)
        try:
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            return (
                None,
                "already_checked_in",
                "This appointment or visitor already has an open visit.",
            )

        audit.record(
            "visit.checked_in",
            actor_audience="staff",
            actor_id=staff_user.id,
            company_id=company.id,
            target_type="visit",
            target_id=visit.id,
            detail={
                "appointment_id": str(appt.id),
                "reference": appt.reference,
                "visit_type": VisitType.APPOINTMENT.value,
            },
        )
        db.session.commit()
        return visit, None, f"Checked in {visit.visitor_name} ({appt.reference})."


def register_walk_in(staff_user, company: Company, form) -> tuple[Visit | None, dict[str, str]]:
    """Register an independent walk-in visitor. Never searches or links global Visitor accounts."""
    errors: dict[str, str] = {}
    name, name_err = _clean_text(form.get("visitor_name"), 120, "Visitor name", required=True)
    if name_err:
        errors["visitor_name"] = name_err
    elif name and len(name) < 2:
        errors["visitor_name"] = "Visitor name must be at least 2 characters."

    raw_email = (form.get("visitor_email") or "").strip().lower()[:254]
    if raw_email and not EMAIL_PATTERN.match(raw_email):
        errors["visitor_email"] = "Enter a valid email address."

    raw_phone = " ".join((form.get("visitor_phone") or "").split())[:30]
    if raw_phone and not PHONE_PATTERN.match(raw_phone):
        errors["visitor_phone"] = "Enter a valid phone number (7 to 30 digits and + - ( ) characters)."

    if not raw_email and not raw_phone:
        errors["visitor_phone"] = "Provide a phone number or email address for the visitor."

    purpose, purpose_err = _clean_text(form.get("purpose"), 300, "Visit purpose", required=True)
    if purpose_err:
        errors["purpose"] = purpose_err
    elif purpose and len(purpose) < 3:
        errors["purpose"] = "Visit purpose must be at least 3 characters."

    dept_id = parse_uuid(form.get("department_id"))
    with tenant_context(company.id):
        dept = None
        if dept_id is None:
            errors["department_id"] = "Choose an active department."
        else:
            dept = db.session.scalar(
                select(Department).where(
                    Department.company_id == company.id,
                    Department.id == dept_id,
                    Department.is_active.is_(True),
                )
            )
            if dept is None:
                errors["department_id"] = "Choose an active department."

        if errors or dept is None or name is None or purpose is None:
            return None, errors

        now_utc = utcnow()
        # CRITICAL: Always visitor_id=None and appointment_id=None for walk-ins, even if email matches a Visitor.
        visit = Visit(
            company_id=company.id,
            appointment_id=None,
            visitor_id=None,
            department_id=dept.id,
            visit_type=VisitType.WALK_IN.value,
            status=VisitStatus.CHECKED_IN.value,
            visitor_name=name,
            visitor_email=(raw_email or None),
            visitor_phone=(raw_phone or None),
            purpose=purpose,
            checked_in_at=now_utc,
            checked_in_by_staff_id=staff_user.id,
        )
        db.session.add(visit)
        db.session.flush()
        audit.record(
            "visit.walk_in_created",
            actor_audience="staff",
            actor_id=staff_user.id,
            company_id=company.id,
            target_type="visit",
            target_id=visit.id,
            detail={"department_id": str(dept.id), "visit_type": VisitType.WALK_IN.value},
        )
        db.session.commit()
        return visit, {}


def start_meeting(staff_user, company: Company, visit_id) -> str | None:
    """Transition a checked_in visit to meeting_started."""
    now_utc = utcnow()
    with tenant_context(company.id):
        visit = db.session.scalar(
            select(Visit)
            .where(Visit.company_id == company.id, Visit.id == visit_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if visit is None:
            return "Visit record not found."
        if visit.checked_out_at is not None or visit.status == VisitStatus.CHECKED_OUT.value:
            return "Cannot start a meeting after checkout."
        if visit.status != VisitStatus.CHECKED_IN.value:
            return "Meeting has already started for this visit."

        visit.status = VisitStatus.MEETING_STARTED.value
        visit.meeting_started_at = now_utc
        visit.meeting_started_by_staff_id = staff_user.id
        audit.record(
            "visit.meeting_started",
            actor_audience="staff",
            actor_id=staff_user.id,
            company_id=company.id,
            target_type="visit",
            target_id=visit.id,
            detail={"visit_type": visit.visit_type},
        )
        db.session.commit()
        return None


def check_out_visit(staff_user, company: Company, visit_id) -> str | None:
    """Transition a checked_in or meeting_started visit to checked_out and complete any backing appointment."""
    now_utc = utcnow()
    with tenant_context(company.id):
        visit = db.session.scalar(
            select(Visit)
            .where(Visit.company_id == company.id, Visit.id == visit_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if visit is None:
            return "Visit record not found."
        if visit.checked_out_at is not None or visit.status == VisitStatus.CHECKED_OUT.value:
            return "Visitor is already checked out."
        if visit.status not in (
            VisitStatus.CHECKED_IN.value,
            VisitStatus.MEETING_STARTED.value,
        ):
            return "Visit cannot be checked out from its current state."

        visit.status = VisitStatus.CHECKED_OUT.value
        visit.checked_out_at = now_utc
        visit.checked_out_by_staff_id = staff_user.id

        if visit.appointment_id is not None:
            appt = db.session.scalar(
                select(Appointment)
                .where(
                    Appointment.company_id == company.id,
                    Appointment.id == visit.appointment_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if appt is not None and appt.status == AppointmentStatus.APPROVED.value:
                appt.status = AppointmentStatus.COMPLETED.value
                db.session.add(
                    AppointmentHistory(
                        company_id=appt.company_id,
                        appointment_id=appt.id,
                        visitor_id=appt.visitor_id,
                        from_status=AppointmentStatus.APPROVED.value,
                        to_status=AppointmentStatus.COMPLETED.value,
                        actor_audience="staff",
                        actor_id=staff_user.id,
                        note="Checked out at reception.",
                        scheduled_date=appt.scheduled_date,
                        start_time=appt.start_time,
                    )
                )

        audit.record(
            "visit.checked_out",
            actor_audience="staff",
            actor_id=staff_user.id,
            company_id=company.id,
            target_type="visit",
            target_id=visit.id,
            detail={
                "visit_type": visit.visit_type,
                "appointment_id": str(visit.appointment_id) if visit.appointment_id else None,
            },
        )
        db.session.commit()
        return None


def _local_day_utc_bounds(target_date: date, timezone_name: str | None) -> tuple[datetime, datetime]:
    try:
        tz = ZoneInfo(timezone_name or "UTC")
    except ZoneInfoNotFoundError:
        tz = UTC
    start_local = datetime.combine(target_date, time.min, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def desk_operational_data(company: Company) -> dict:
    """Load arriving appointments (today), inside visitors, and recent checked-out visits for the desk."""
    try:
        tz = ZoneInfo(company.timezone or "UTC")
    except ZoneInfoNotFoundError:
        tz = UTC
    today_local = datetime.now(UTC).astimezone(tz).date()
    day_start_utc, day_end_utc = _local_day_utc_bounds(today_local, company.timezone)

    with tenant_context(company.id):
        checked_in_appt_ids = select(Visit.appointment_id).where(
            Visit.company_id == company.id,
            Visit.appointment_id.is_not(None),
        )
        arriving = list(
            db.session.scalars(
                select(Appointment)
                .options(joinedload(Appointment.department), joinedload(Appointment.visitor))
                .where(
                    Appointment.company_id == company.id,
                    Appointment.scheduled_date == today_local,
                    Appointment.status == AppointmentStatus.APPROVED.value,
                    ~Appointment.id.in_(checked_in_appt_ids),
                )
                .order_by(Appointment.start_time.asc())
            ).all()
        )
        inside = list(
            db.session.scalars(
                select(Visit)
                .options(
                    joinedload(Visit.department),
                    joinedload(Visit.appointment),
                    joinedload(Visit.checked_in_by),
                )
                .where(
                    Visit.company_id == company.id,
                    Visit.checked_out_at.is_(None),
                )
                .order_by(Visit.checked_in_at.asc())
            ).all()
        )
        recent_history = list(
            db.session.scalars(
                select(Visit)
                .options(
                    joinedload(Visit.department),
                    joinedload(Visit.appointment),
                    joinedload(Visit.checked_in_by),
                    joinedload(Visit.checked_out_by),
                )
                .where(
                    Visit.company_id == company.id,
                    Visit.checked_out_at.is_not(None),
                )
                .order_by(Visit.checked_out_at.desc())
                .limit(15)
            ).all()
        )
        scheduled_today_total = (
            db.session.scalar(
                select(func.count(Appointment.id)).where(
                    Appointment.company_id == company.id,
                    Appointment.scheduled_date == today_local,
                )
            )
            or 0
        )
        walkins_today = (
            db.session.scalar(
                select(func.count(Visit.id)).where(
                    Visit.company_id == company.id,
                    Visit.visit_type == VisitType.WALK_IN.value,
                    Visit.checked_in_at >= day_start_utc,
                    Visit.checked_in_at < day_end_utc,
                )
            )
            or 0
        )
        completed_today = (
            db.session.scalar(
                select(func.count(Visit.id)).where(
                    Visit.company_id == company.id,
                    Visit.status == VisitStatus.CHECKED_OUT.value,
                    Visit.checked_out_at >= day_start_utc,
                    Visit.checked_out_at < day_end_utc,
                )
            )
            or 0
        )
    return {
        "today_local": today_local,
        "arriving": arriving,
        "inside": inside,
        "recent_history": recent_history,
        "scheduled_today_total": int(scheduled_today_total),
        "walkins_today": int(walkins_today),
        "completed_today": int(completed_today),
    }


def list_visit_history(
    company_id,
    *,
    visit_type: str = "",
    status: str = "",
    department_id=None,
    q: str = "",
    visit_date: date | None = None,
    timezone_name: str = "UTC",
    page: int = 1,
    per_page: int = 25,
) -> tuple[list[Visit], int, int, int]:
    """List tenant visit history with optional filters."""
    with tenant_context(company_id):
        stmt = (
            select(Visit)
            .options(
                joinedload(Visit.department),
                joinedload(Visit.appointment),
                joinedload(Visit.checked_in_by),
                joinedload(Visit.checked_out_by),
            )
            .where(Visit.company_id == company_id)
        )
        if visit_type in (VisitType.APPOINTMENT.value, VisitType.WALK_IN.value):
            stmt = stmt.where(Visit.visit_type == visit_type)
        if status in {s.value for s in VisitStatus}:
            stmt = stmt.where(Visit.status == status)
        if department_id is not None:
            stmt = stmt.where(Visit.department_id == department_id)
        if visit_date is not None:
            day_start_utc, day_end_utc = _local_day_utc_bounds(visit_date, timezone_name)
            stmt = stmt.where(
                Visit.checked_in_at >= day_start_utc,
                Visit.checked_in_at < day_end_utc,
            )
        clean_q = clean_filter(q)
        if clean_q:
            pat = like_pattern(clean_q)
            stmt = stmt.outerjoin(
                Appointment,
                (Visit.appointment_id == Appointment.id) & (Visit.company_id == Appointment.company_id),
            ).where(
                or_(
                    Visit.visitor_name.ilike(pat, escape="\\"),
                    Visit.visitor_email.ilike(pat, escape="\\"),
                    Visit.purpose.ilike(pat, escape="\\"),
                    Appointment.reference.ilike(pat, escape="\\"),
                )
            )
        total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        pages = max(1, (total + per_page - 1) // per_page)
        page = max(1, min(page, pages))
        rows = list(
            db.session.scalars(
                stmt.order_by(Visit.checked_in_at.desc())
                .offset((page - 1) * per_page)
                .limit(per_page)
            ).all()
        )
    return rows, total, page, pages


def latest_visit_for_appointment(company_id, appointment_id) -> Visit | None:
    """Return the visit linked to a company appointment, if checked in."""
    with tenant_context(company_id):
        return db.session.scalar(
            select(Visit)
            .options(
                joinedload(Visit.checked_in_by),
                joinedload(Visit.meeting_started_by),
                joinedload(Visit.checked_out_by),
            )
            .where(Visit.company_id == company_id, Visit.appointment_id == appointment_id)
            .order_by(Visit.checked_in_at.desc())
            .limit(1)
        )
