"""Department-based appointment booking, slot availability (D5), decisions, expiry, and notifications."""
import secrets
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models.accounts import Visitor
from app.models.appointments import (
    Appointment,
    AppointmentHistory,
    AppointmentStatus,
    VisitorNotification,
)
from app.models.base import utcnow
from app.models.company import (
    ApplicationStatus,
    Company,
    CompanyApplication,
    CompanyHoliday,
    CompanyHour,
    CompanyStatus,
)
from app.models.directory import Department
from app.models.visits import Visit
from app.security.tenancy import tenant_context, visitor_context
from app.services import audit, scheduling
from app.services.directory import CONTROL_CHARS, clean_filter, like_pattern
from app.services.timefmt import format_date_readable, format_time_12h


def is_company_appointment_eligible(company: Company | None) -> bool:
    """Return True if a company is active/approved for appointments (independent of published job vacancies)."""
    if company is None or company.status != CompanyStatus.ACTIVE.value:
        return False
    with tenant_context(company.id):
        app_status = db.session.scalar(
            select(CompanyApplication.status).where(
                CompanyApplication.company_id == company.id
            )
        )
    return app_status is None or app_status == ApplicationStatus.APPROVED.value


def list_appointment_eligible_companies(limit: int = 20) -> list[dict]:
    """Return active/approved companies with active departments for visitor appointment booking.

    Strictly ignores published job vacancies so companies without open roles remain bookable.
    """
    rows = db.session.scalars(
        select(Company)
        .where(Company.status == CompanyStatus.ACTIVE.value)
        .order_by(func.lower(Company.display_name), Company.id)
        .limit(max(limit * 2, limit))
    ).all()
    eligible: list[dict] = []
    for comp in rows:
        if not is_company_appointment_eligible(comp):
            continue
        with tenant_context(comp.id):
            app_row = db.session.execute(
                select(CompanyApplication.city, CompanyApplication.country).where(
                    CompanyApplication.company_id == comp.id
                )
            ).first()
            depts = db.session.scalars(
                select(Department.name)
                .where(Department.company_id == comp.id, Department.is_active.is_(True))
                .order_by(Department.name.asc())
            ).all()
        if not depts:
            continue
        loc = None
        if app_row is not None:
            parts = [p.strip() for p in app_row if p and p.strip()]
            loc = ", ".join(parts) if parts else None
        eligible.append(
            {
                "slug": comp.slug,
                "name": comp.display_name,
                "location": loc,
                "departments": list(depts),
            }
        )
        if len(eligible) >= limit:
            break
    return eligible

ACTIVE_LIST_STATUSES = (
    AppointmentStatus.PENDING.value,
    AppointmentStatus.APPROVED.value,
    AppointmentStatus.RESCHEDULE_REQUESTED.value,
)
HISTORY_STATUSES = (
    AppointmentStatus.COMPLETED.value,
    AppointmentStatus.CANCELLED.value,
    AppointmentStatus.REJECTED.value,
    AppointmentStatus.NOT_ATTENDED.value,
)
WEEK_DAY_LABELS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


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


def _company_tz(company: Company) -> ZoneInfo:
    try:
        return ZoneInfo(company.timezone or "UTC")
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _day_window(company: Company, target_date: date) -> tuple[bool, time | None, time | None]:
    weekday = target_date.weekday()
    saved_any = db.session.scalar(
        select(CompanyHour.id).where(CompanyHour.company_id == company.id).limit(1)
    )
    if saved_any is None:
        return (weekday < 5, time(9, 0), time(17, 0)) if weekday < 5 else (False, None, None)
    row = db.session.scalar(
        select(CompanyHour).where(
            CompanyHour.company_id == company.id,
            CompanyHour.day_of_week == weekday,
        )
    )
    if row is None or not row.is_open or row.open_time is None or row.close_time is None:
        return False, None, None
    return True, row.open_time, row.close_time


def _parse_hhmm(raw: str | None) -> time | None:
    text = (raw or "").strip()
    if len(text) != 5 or text[2] != ":":
        return None
    hh, mm = text[:2], text[3:]
    if not (hh.isdigit() and mm.isdigit()):
        return None
    hour, minute = int(hh), int(mm)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour, minute)


def _booked_slot_counts(
    company_id,
    department_id,
    target_date: date,
    *,
    now_utc: datetime,
    exclude_appointment_id=None,
) -> dict[time, int]:
    stmt = (
        select(Appointment.start_time, func.count(Appointment.id))
        .where(
            Appointment.company_id == company_id,
            Appointment.department_id == department_id,
            Appointment.scheduled_date == target_date,
            or_(
                Appointment.status == AppointmentStatus.APPROVED.value,
                (
                    (Appointment.status == AppointmentStatus.PENDING.value)
                    & or_(Appointment.expires_at.is_(None), Appointment.expires_at > now_utc)
                ),
            ),
        )
        .group_by(Appointment.start_time)
    )
    if exclude_appointment_id is not None:
        stmt = stmt.where(Appointment.id != exclude_appointment_id)
    return {row[0]: int(row[1]) for row in db.session.execute(stmt).all()}


def is_date_closed(company: Company, target_date: date) -> str | None:
    """Return a clear closed-day reason when company does not accept bookings on target_date."""
    holiday = db.session.scalar(
        select(CompanyHoliday).where(
            CompanyHoliday.company_id == company.id,
            CompanyHoliday.holiday_date == target_date,
        )
    )
    if holiday is not None:
        return f"Closed on {target_date.isoformat()} ({holiday.name}). Choose another date."

    if company.close_second_saturdays and scheduling.is_second_saturday(target_date):
        return f"Closed on {target_date.isoformat()} (Second Saturday). Choose another date."

    is_open, open_t, close_t = _day_window(company, target_date)
    if not is_open or open_t is None or close_t is None:
        return f"The company is closed on {target_date.strftime('%A')} ({target_date.isoformat()}). Choose another date."
    return None


def available_slots_for_date(
    company: Company,
    department_id,
    target_date: date,
    *,
    exclude_appointment_id=None,
) -> tuple[list[dict], str | None]:
    """Compute available slots for an active department on a date in Company.timezone."""
    if company.status != CompanyStatus.ACTIVE.value:
        return [], "Appointments are only available for active companies."

    with tenant_context(company.id):
        dept = db.session.scalar(
            select(Department).where(
                Department.company_id == company.id,
                Department.id == department_id,
                Department.is_active.is_(True),
            )
        )
        if dept is None:
            return [], "Choose an active department."

        tz = _company_tz(company)
        now_utc = utcnow()
        today_local = now_utc.astimezone(tz).date()
        if target_date < today_local:
            return [], "Choose today or a future date."

        closed_msg = is_date_closed(company, target_date)
        if closed_msg is not None:
            return [], closed_msg

        _is_open, open_t, close_t = _day_window(company, target_date)
        step = timedelta(minutes=int(company.slot_duration_minutes or 30))
        open_dt = datetime.combine(target_date, open_t, tzinfo=tz)
        close_dt = datetime.combine(target_date, close_t, tzinfo=tz)

        booked = _booked_slot_counts(
            company.id,
            dept.id,
            target_date,
            now_utc=now_utc,
            exclude_appointment_id=exclude_appointment_id,
        )

        slots: list[dict] = []
        cursor = open_dt
        while cursor + step <= close_dt:
            end_dt = cursor + step
            if cursor.astimezone(UTC) > now_utc:
                slot_t = cursor.time()
                used = booked.get(slot_t, 0)
                remaining = dept.slot_capacity - used
                if remaining > 0:
                    slots.append(
                        {
                            "value": slot_t.strftime("%H:%M"),
                            "label": f"{format_time_12h(slot_t)} – {format_time_12h(end_dt.time())}",
                            "remaining": remaining,
                            "start_time": slot_t,
                            "end_time": end_dt.time(),
                            "starts_at": cursor.astimezone(UTC),
                            "ends_at": end_dt.astimezone(UTC),
                        }
                    )
            cursor = end_dt

        if not slots:
            return [], "No times are available on this date. Try another date."
        return slots, None


def find_next_open_date(
    company: Company,
    department_id,
    start_date: date,
    *,
    exclude_appointment_id=None,
    max_days: int = 30,
) -> date | None:
    """Return the soonest open date after start_date that has at least one bookable slot."""
    for offset in range(1, max_days + 1):
        cand = start_date + timedelta(days=offset)
        slots, _ = available_slots_for_date(
            company,
            department_id,
            cand,
            exclude_appointment_id=exclude_appointment_id,
        )
        if slots:
            return cand
    return None


def attach_department_names(appts: list[Appointment]) -> list[Appointment]:
    """Resolve Appointment.department names within each company's RLS tenant context."""
    by_company: dict = {}
    for appt in appts:
        if appt.department is not None:
            appt._department_name = appt.department.name
            continue
        if appt.company_id and appt.department_id:
            by_company.setdefault(appt.company_id, set()).add(appt.department_id)
    if not by_company:
        return appts

    name_map: dict[tuple, str] = {}
    for cid, dept_ids in by_company.items():
        with tenant_context(cid):
            rows = db.session.execute(
                select(Department.id, Department.name).where(
                    Department.company_id == cid,
                    Department.id.in_(list(dept_ids)),
                )
            ).all()
            for did, dname in rows:
                name_map[(cid, did)] = dname
    for appt in appts:
        if not getattr(appt, "_department_name", None):
            appt._department_name = name_map.get((appt.company_id, appt.department_id), "—")
    return appts


def _notify_visitor(
    visitor_id,
    company_id,
    appointment_id,
    title: str,
    message: str,
) -> None:
    db.session.add(
        VisitorNotification(
            visitor_id=visitor_id,
            company_id=company_id,
            appointment_id=appointment_id,
            category="appointment",
            title=title[:160],
            message=message,
        )
    )


def _record_history(
    appt: Appointment,
    *,
    from_status: str | None,
    to_status: str,
    actor_audience: str,
    actor_id=None,
    note: str | None = None,
) -> None:
    db.session.add(
        AppointmentHistory(
            company_id=appt.company_id,
            appointment_id=appt.id,
            visitor_id=appt.visitor_id,
            from_status=from_status,
            to_status=to_status,
            actor_audience=actor_audience,
            actor_id=actor_id,
            note=note,
            scheduled_date=appt.scheduled_date,
            start_time=appt.start_time,
        )
    )


def _validate_and_lock_slot(
    company: Company,
    department_id,
    raw_date: str | None,
    raw_slot: str | None,
    *,
    exclude_appointment_id=None,
) -> tuple[Department | None, dict | None, dict[str, str]]:
    """Lock the department row (D5) inside tenant_context and validate date + slot availability."""
    errors: dict[str, str] = {}
    if not department_id:
        errors["department_id"] = "Choose a department."
        return None, None, errors

    dept = db.session.scalar(
        select(Department)
        .where(
            Department.company_id == company.id,
            Department.id == department_id,
            Department.is_active.is_(True),
        )
        .with_for_update()
    )
    if dept is None:
        errors["department_id"] = "Choose an active department."

    parsed_date = None
    if not (raw_date or "").strip():
        errors["scheduled_date"] = "Choose a visit date."
    else:
        try:
            parsed_date = date.fromisoformat((raw_date or "").strip())
        except ValueError:
            errors["scheduled_date"] = "Enter a valid date (YYYY-MM-DD)."

    if errors or dept is None or parsed_date is None:
        return None, None, errors

    tz = _company_tz(company)
    now_utc = utcnow()
    if parsed_date < now_utc.astimezone(tz).date():
        errors["scheduled_date"] = "Choose today or a future date."
        return None, None, errors

    closed_reason = is_date_closed(company, parsed_date)
    if closed_reason is not None:
        errors["scheduled_date"] = closed_reason
        return None, None, errors

    parsed_slot = _parse_hhmm(raw_slot)
    if parsed_slot is None:
        errors["slot_time"] = "Choose an available time slot."
        return None, None, errors

    holiday = db.session.scalar(
        select(CompanyHoliday).where(
            CompanyHoliday.company_id == company.id,
            CompanyHoliday.holiday_date == parsed_date,
        )
    )
    if holiday is not None:
        errors["scheduled_date"] = f"Closed on {parsed_date.isoformat()} ({holiday.name})."
        return None, None, errors

    if company.close_second_saturdays and scheduling.is_second_saturday(parsed_date):
        errors["scheduled_date"] = f"Closed on {parsed_date.isoformat()} (Second Saturday)."
        return None, None, errors

    is_open, open_t, close_t = _day_window(company, parsed_date)
    if not is_open or open_t is None or close_t is None:
        errors["scheduled_date"] = "The company is closed on that day."
        return None, None, errors

    step = timedelta(minutes=int(company.slot_duration_minutes or 30))
    open_dt = datetime.combine(parsed_date, open_t, tzinfo=tz)
    close_dt = datetime.combine(parsed_date, close_t, tzinfo=tz)

    chosen_slot = None
    cursor = open_dt
    while cursor + step <= close_dt:
        if cursor.time() == parsed_slot:
            chosen_slot = {
                "scheduled_date": parsed_date,
                "start_time": cursor.time(),
                "end_time": (cursor + step).time(),
                "starts_at": cursor.astimezone(UTC),
                "ends_at": (cursor + step).astimezone(UTC),
            }
            break
        cursor += step

    if chosen_slot is None or chosen_slot["starts_at"] <= now_utc:
        errors["slot_time"] = "That time slot is not open."
        return None, None, errors

    booked = _booked_slot_counts(
        company.id,
        dept.id,
        parsed_date,
        now_utc=now_utc,
        exclude_appointment_id=exclude_appointment_id,
    )
    if booked.get(chosen_slot["start_time"], 0) >= dept.slot_capacity:
        errors["slot_time"] = "That time slot is full. Choose another time."
        return None, None, errors

    return dept, chosen_slot, {}


def create_appointment(
    visitor: Visitor,
    company: Company,
    *,
    department_id,
    scheduled_date: str | None,
    slot_time: str | None,
    purpose: str | None,
) -> tuple[Appointment | None, dict[str, str]]:
    """Submit a new Pending appointment request for an active company department."""
    if company.status != CompanyStatus.ACTIVE.value:
        return None, {"_form": "This company is not accepting appointments."}

    purpose_clean, purpose_err = _clean_text(purpose, 300, "Purpose of visit", required=True)
    with tenant_context(company.id), visitor_context(visitor.id):
        dept, slot_info, errors = _validate_and_lock_slot(
            company, department_id, scheduled_date, slot_time
        )
        if purpose_err:
            errors["purpose"] = purpose_err
        elif purpose_clean and len(purpose_clean) < 3:
            errors["purpose"] = "Enter at least 3 characters describing your visit purpose."

        if errors or dept is None or slot_info is None or purpose_clean is None:
            return None, errors

        now_utc = utcnow()
        appt = Appointment(
            company_id=company.id,
            visitor_id=visitor.id,
            department_id=dept.id,
            reference=f"APT-{secrets.token_hex(4).upper()}",
            purpose=purpose_clean,
            scheduled_date=slot_info["scheduled_date"],
            start_time=slot_info["start_time"],
            end_time=slot_info["end_time"],
            starts_at=slot_info["starts_at"],
            ends_at=slot_info["ends_at"],
            status=AppointmentStatus.PENDING.value,
            expires_at=now_utc + timedelta(hours=int(company.pending_expiry_hours or 48)),
        )
        db.session.add(appt)
        db.session.flush()
        _record_history(
            appt,
            from_status=None,
            to_status=AppointmentStatus.PENDING.value,
            actor_audience="visitor",
            actor_id=visitor.id,
            note="Appointment request submitted.",
        )
        _notify_visitor(
            visitor.id,
            company.id,
            appt.id,
            f"Appointment requested: {company.display_name}",
            f"Your request ({appt.reference}) for {dept.name} on "
            f"{format_date_readable(appt.scheduled_date)} at {format_time_12h(appt.start_time)} "
            f"({company.timezone}) is pending reception review.",
        )
        audit.record(
            "appointment.requested",
            actor_audience="visitor",
            actor_id=visitor.id,
            company_id=company.id,
            target_type="appointment",
            target_id=appt.id,
            detail={"department_id": str(dept.id), "reference": appt.reference},
        )
        db.session.commit()
        return appt, {}


def _expire_if_due(appt: Appointment, company: Company, *, now_utc: datetime) -> bool:
    if (
        appt.status == AppointmentStatus.PENDING.value
        and appt.expires_at is not None
        and appt.expires_at <= now_utc
    ):
        appt.status = AppointmentStatus.CANCELLED.value
        appt.decision_reason = "Cancelled (expired)"
        appt.decided_at = now_utc
        appt.expires_at = None
        _record_history(
            appt,
            from_status=AppointmentStatus.PENDING.value,
            to_status=AppointmentStatus.CANCELLED.value,
            actor_audience="system",
            note="Cancelled (expired)",
        )
        if appt.visitor_id is not None:
            _notify_visitor(
                appt.visitor_id,
                company.id,
                appt.id,
                f"Request expired: {company.display_name}",
                f"Appointment request {appt.reference} expired without a decision within "
                f"{company.pending_expiry_hours} hours.",
            )
        audit.record(
            "appointment.expired",
            actor_audience="system",
            company_id=company.id,
            target_type="appointment",
            target_id=appt.id,
            detail={"reference": appt.reference},
        )
        return True
    return False


def _has_visit(company_id, appointment_id) -> bool:
    return (
        db.session.scalar(
            select(Visit.id).where(
                Visit.company_id == company_id,
                Visit.appointment_id == appointment_id,
            )
        )
        is not None
    )


def reschedule_by_visitor(
    visitor: Visitor,
    appt: Appointment,
    company: Company,
    *,
    department_id,
    scheduled_date: str | None,
    slot_time: str | None,
    commit_on_expiry: bool = True,
) -> dict[str, str]:
    """Allow a visitor to pick a new slot for their active/reschedule-requested appointment."""
    if appt.visitor_id != visitor.id:
        return {"_form": "You cannot modify this appointment."}
    if appt.status not in ACTIVE_LIST_STATUSES:
        return {"_form": "Only pending, approved, or reschedule-requested appointments can be rescheduled."}

    now_utc = utcnow()
    with tenant_context(company.id), visitor_context(visitor.id):
        if _expire_if_due(appt, company, now_utc=now_utc):
            if commit_on_expiry:
                db.session.commit()
            return {"_form": "This pending request expired and cannot be rescheduled."}
        if _has_visit(company.id, appt.id):
            return {"_form": "Checked-in appointments cannot be rescheduled."}

        dept, slot_info, errors = _validate_and_lock_slot(
            company,
            department_id,
            scheduled_date,
            slot_time,
            exclude_appointment_id=appt.id,
        )
        if errors or dept is None or slot_info is None:
            return errors

        prev_status = appt.status
        appt.department_id = dept.id
        appt.scheduled_date = slot_info["scheduled_date"]
        appt.start_time = slot_info["start_time"]
        appt.end_time = slot_info["end_time"]
        appt.starts_at = slot_info["starts_at"]
        appt.ends_at = slot_info["ends_at"]
        appt.status = AppointmentStatus.PENDING.value
        appt.decision_reason = None
        appt.decided_at = None
        appt.decided_by_staff_id = None
        appt.expires_at = now_utc + timedelta(hours=int(company.pending_expiry_hours or 48))

        _record_history(
            appt,
            from_status=prev_status,
            to_status=AppointmentStatus.PENDING.value,
            actor_audience="visitor",
            actor_id=visitor.id,
            note=f"Visitor rescheduled to {format_date_readable(appt.scheduled_date)} at {format_time_12h(appt.start_time)}.",
        )
        _notify_visitor(
            visitor.id,
            company.id,
            appt.id,
            f"Appointment rescheduled: {company.display_name}",
            f"Your appointment {appt.reference} ({dept.name}) is now pending approval for "
            f"{format_date_readable(appt.scheduled_date)} at {format_time_12h(appt.start_time)}.",
        )
        audit.record(
            "appointment.rescheduled_by_visitor",
            actor_audience="visitor",
            actor_id=visitor.id,
            company_id=company.id,
            target_type="appointment",
            target_id=appt.id,
            detail={"reference": appt.reference},
        )
        db.session.commit()
        return {}


def cancel_by_visitor(
    visitor: Visitor,
    appt: Appointment,
    company: Company,
    *,
    commit_on_expiry: bool = True,
) -> str | None:
    """Allow a visitor to cancel their own Pending, Approved, or Reschedule Requested appointment."""
    if appt.visitor_id != visitor.id:
        return "You cannot cancel this appointment."
    if appt.status not in ACTIVE_LIST_STATUSES:
        return "This appointment can no longer be cancelled."

    now_utc = utcnow()
    with tenant_context(company.id), visitor_context(visitor.id):
        if _expire_if_due(appt, company, now_utc=now_utc):
            if commit_on_expiry:
                db.session.commit()
            return "This appointment request already expired."
        if _has_visit(company.id, appt.id):
            return "Checked-in appointments cannot be cancelled."
        prev_status = appt.status
        appt.status = AppointmentStatus.CANCELLED.value
        appt.decision_reason = "Cancelled by visitor"
        appt.decided_at = now_utc
        appt.expires_at = None
        _record_history(
            appt,
            from_status=prev_status,
            to_status=AppointmentStatus.CANCELLED.value,
            actor_audience="visitor",
            actor_id=visitor.id,
            note="Cancelled by visitor.",
        )
        _notify_visitor(
            visitor.id,
            company.id,
            appt.id,
            f"Appointment cancelled: {company.display_name}",
            f"You cancelled appointment {appt.reference} for "
            f"{format_date_readable(appt.scheduled_date)} at {format_time_12h(appt.start_time)}.",
        )
        audit.record(
            "appointment.cancelled_by_visitor",
            actor_audience="visitor",
            actor_id=visitor.id,
            company_id=company.id,
            target_type="appointment",
            target_id=appt.id,
            detail={"reference": appt.reference},
        )
        db.session.commit()
        return None


def approve_appointment(staff_user, company: Company, appt: Appointment) -> str | None:
    """Receptionist approves a Pending appointment while locking D5 department slot capacity."""
    now_utc = utcnow()
    if _expire_if_due(appt, company, now_utc=now_utc):
        db.session.commit()
        return "This pending appointment expired and was automatically cancelled."
    if appt.status != AppointmentStatus.PENDING.value:
        return "Only Pending appointments can be approved."

    dept = db.session.scalar(
        select(Department)
        .where(
            Department.company_id == company.id,
            Department.id == appt.department_id,
        )
        .with_for_update()
    )
    if dept is None or not dept.is_active:
        return "The selected department is inactive."

    holiday = db.session.scalar(
        select(CompanyHoliday).where(
            CompanyHoliday.company_id == company.id,
            CompanyHoliday.holiday_date == appt.scheduled_date,
        )
    )
    if holiday is not None:
        return f"Cannot approve: closed on {appt.scheduled_date.isoformat()} ({holiday.name})."

    if company.close_second_saturdays and scheduling.is_second_saturday(appt.scheduled_date):
        return f"Cannot approve: closed on {appt.scheduled_date.isoformat()} (Second Saturday)."

    is_open, open_t, close_t = _day_window(company, appt.scheduled_date)
    if (
        not is_open
        or open_t is None
        or close_t is None
        or appt.start_time < open_t
        or appt.end_time > close_t
    ):
        return "Cannot approve: that slot falls outside the company's current operating hours."

    approved_count = db.session.scalar(
        select(func.count(Appointment.id)).where(
            Appointment.company_id == company.id,
            Appointment.department_id == appt.department_id,
            Appointment.scheduled_date == appt.scheduled_date,
            Appointment.start_time == appt.start_time,
            Appointment.status == AppointmentStatus.APPROVED.value,
            Appointment.id != appt.id,
        )
    )
    if int(approved_count or 0) >= dept.slot_capacity:
        return "Department slot capacity is already full for this time slot."

    appt.status = AppointmentStatus.APPROVED.value
    appt.decision_reason = None
    appt.decided_at = now_utc
    appt.decided_by_staff_id = staff_user.id
    appt.expires_at = None
    _record_history(
        appt,
        from_status=AppointmentStatus.PENDING.value,
        to_status=AppointmentStatus.APPROVED.value,
        actor_audience="staff",
        actor_id=staff_user.id,
        note="Approved by reception.",
    )
    if appt.visitor_id is not None:
        _notify_visitor(
            appt.visitor_id,
            company.id,
            appt.id,
            f"Appointment approved: {company.display_name}",
            f"Your request ({appt.reference}) to {dept.name} on "
            f"{format_date_readable(appt.scheduled_date)} at {format_time_12h(appt.start_time)} was approved. "
            f"Present reference {appt.reference} at reception on arrival.",
        )
    audit.record(
        "appointment.approved",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="appointment",
        target_id=appt.id,
        detail={"reference": appt.reference},
    )
    db.session.commit()
    return None


def reject_appointment(staff_user, company: Company, appt: Appointment, *, reason: str | None) -> str | None:
    """Receptionist rejects a Pending or Reschedule Requested appointment with a mandatory reason."""
    now_utc = utcnow()
    if _expire_if_due(appt, company, now_utc=now_utc):
        db.session.commit()
        return "This pending appointment already expired."
    if appt.status not in (
        AppointmentStatus.PENDING.value,
        AppointmentStatus.RESCHEDULE_REQUESTED.value,
    ):
        return "Only Pending or Reschedule Requested appointments can be rejected."

    cleaned, err = _clean_text(reason, 500, "Rejection reason", required=True)
    if err or cleaned is None:
        return err or "Rejection reason is required."

    prev_status = appt.status
    appt.status = AppointmentStatus.REJECTED.value
    appt.decision_reason = cleaned
    appt.decided_at = now_utc
    appt.decided_by_staff_id = staff_user.id
    appt.expires_at = None
    _record_history(
        appt,
        from_status=prev_status,
        to_status=AppointmentStatus.REJECTED.value,
        actor_audience="staff",
        actor_id=staff_user.id,
        note=cleaned,
    )
    if appt.visitor_id is not None:
        _notify_visitor(
            appt.visitor_id,
            company.id,
            appt.id,
            f"Appointment declined: {company.display_name}",
            f"Your request ({appt.reference}) was declined: {cleaned}",
        )
    audit.record(
        "appointment.rejected",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="appointment",
        target_id=appt.id,
        detail={"reference": appt.reference},
    )
    db.session.commit()
    return None


def request_reschedule(staff_user, company: Company, appt: Appointment, *, reason: str | None) -> str | None:
    """Receptionist asks the visitor to reschedule with a mandatory note."""
    now_utc = utcnow()
    if _expire_if_due(appt, company, now_utc=now_utc):
        db.session.commit()
        return "This pending appointment already expired."
    if appt.status not in (
        AppointmentStatus.PENDING.value,
        AppointmentStatus.APPROVED.value,
    ):
        return "Only Pending or Approved appointments can be asked to reschedule."
    if _has_visit(company.id, appt.id):
        return "Checked-in appointments cannot be rescheduled."

    cleaned, err = _clean_text(reason, 500, "Reschedule note", required=True)
    if err or cleaned is None:
        return err or "Enter a note explaining why a reschedule is requested."

    prev_status = appt.status
    appt.status = AppointmentStatus.RESCHEDULE_REQUESTED.value
    appt.decision_reason = cleaned
    appt.decided_at = now_utc
    appt.decided_by_staff_id = staff_user.id
    appt.expires_at = None
    _record_history(
        appt,
        from_status=prev_status,
        to_status=AppointmentStatus.RESCHEDULE_REQUESTED.value,
        actor_audience="staff",
        actor_id=staff_user.id,
        note=cleaned,
    )
    if appt.visitor_id is not None:
        _notify_visitor(
            appt.visitor_id,
            company.id,
            appt.id,
            f"Reschedule requested: {company.display_name}",
            f"Reception requested a new time for {appt.reference}: {cleaned}",
        )
    audit.record(
        "appointment.reschedule_requested",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="appointment",
        target_id=appt.id,
        detail={"reference": appt.reference},
    )
    db.session.commit()
    return None


def mark_not_attended(staff_user, company: Company, appt: Appointment, *, reason: str | None = None) -> str | None:
    """Mark an Approved appointment as Not Attended (explicitly separate from Cancelled)."""
    if appt.status != AppointmentStatus.APPROVED.value:
        return "Only Approved appointments can be marked Not Attended."
    if _has_visit(company.id, appt.id):
        return "Checked-in appointments cannot be marked Not Attended."
    cleaned, err = _clean_text(reason, 300, "Note", required=False)
    if err:
        return err

    now_utc = utcnow()
    appt.status = AppointmentStatus.NOT_ATTENDED.value
    appt.decision_reason = cleaned or "Visitor did not attend"
    appt.decided_at = now_utc
    appt.decided_by_staff_id = staff_user.id
    _record_history(
        appt,
        from_status=AppointmentStatus.APPROVED.value,
        to_status=AppointmentStatus.NOT_ATTENDED.value,
        actor_audience="staff",
        actor_id=staff_user.id,
        note=appt.decision_reason,
    )
    if appt.visitor_id is not None:
        _notify_visitor(
            appt.visitor_id,
            company.id,
            appt.id,
            f"Appointment marked Not Attended: {company.display_name}",
            f"Appointment {appt.reference} on {format_date_readable(appt.scheduled_date)} "
            f"at {format_time_12h(appt.start_time)} was marked Not Attended.",
        )
    audit.record(
        "appointment.not_attended",
        actor_audience="staff",
        actor_id=staff_user.id,
        company_id=company.id,
        target_type="appointment",
        target_id=appt.id,
        detail={"reference": appt.reference},
    )
    db.session.commit()
    return None


def expire_pending_appointments() -> int:
    """Idempotently expire overdue Pending appointments company-by-company under RLS."""
    now_utc = utcnow()
    expired_total = 0
    companies = list(db.session.scalars(select(Company)).all())
    for company in companies:
        with tenant_context(company.id):
            due = list(
                db.session.scalars(
                    select(Appointment)
                    .where(
                        Appointment.company_id == company.id,
                        Appointment.status == AppointmentStatus.PENDING.value,
                        Appointment.expires_at.is_not(None),
                        Appointment.expires_at <= now_utc,
                    )
                    .with_for_update(skip_locked=True)
                ).all()
            )
            changed = 0
            for appt in due:
                if _expire_if_due(appt, company, now_utc=now_utc):
                    changed += 1
            if changed:
                db.session.commit()
                expired_total += changed
    return expired_total


def attach_visit_progress(company_id, appts: list[Appointment]) -> dict:
    """Attach active/completed Visit progress onto Appointment rows and return {appt_id: Visit}."""
    if not appts:
        return {}
    appt_ids = [a.id for a in appts]
    visits_rows = list(
        db.session.scalars(
            select(Visit)
            .where(
                Visit.company_id == company_id,
                Visit.appointment_id.in_(appt_ids),
            )
            .order_by(Visit.checked_in_at.desc())
        ).all()
    )
    visit_by_appt: dict = {}
    for v in visits_rows:
        if v.appointment_id is not None and v.appointment_id not in visit_by_appt:
            visit_by_appt[v.appointment_id] = v
    for a in appts:
        v = visit_by_appt.get(a.id)
        a._live_visit_status = v.status if v is not None else None
    return visit_by_appt


def list_company_appointments(
    company_id,
    *,
    status: str = "",
    department_id=None,
    q: str = "",
    scheduled_date: date | None = None,
    scope: str = "",
    today_local: date | None = None,
    page: int = 1,
    per_page: int = 20,
) -> tuple[list[Appointment], int, int, int]:
    """List tenant appointments with optional status, visit-progress, department, date, and text filters."""
    stmt = (
        select(Appointment)
        .options(joinedload(Appointment.department), joinedload(Appointment.visitor))
        .where(Appointment.company_id == company_id)
    )
    if scheduled_date is not None:
        stmt = stmt.where(Appointment.scheduled_date == scheduled_date)
    elif today_local is not None:
        if scope == "today":
            stmt = stmt.where(Appointment.scheduled_date == today_local)
        elif scope == "upcoming":
            stmt = stmt.where(Appointment.scheduled_date >= today_local)
    valid_statuses = {s.value for s in AppointmentStatus}
    if status == "Checked in":
        stmt = stmt.where(
            Appointment.status == AppointmentStatus.APPROVED.value,
            exists(
                select(Visit.id).where(
                    Visit.company_id == company_id,
                    Visit.appointment_id == Appointment.id,
                    Visit.status == "checked_in",
                )
            ),
        )
    elif status == "Meeting started":
        stmt = stmt.where(
            Appointment.status == AppointmentStatus.APPROVED.value,
            exists(
                select(Visit.id).where(
                    Visit.company_id == company_id,
                    Visit.appointment_id == Appointment.id,
                    Visit.status == "meeting_started",
                )
            ),
        )
    elif status in valid_statuses:
        stmt = stmt.where(Appointment.status == status)
    if department_id is not None:
        stmt = stmt.where(Appointment.department_id == department_id)
    clean_q = clean_filter(q)
    if clean_q:
        pat = like_pattern(clean_q)
        stmt = stmt.join(Visitor, Appointment.visitor_id == Visitor.id, isouter=True).where(
            or_(
                Appointment.reference.ilike(pat, escape="\\"),
                Appointment.purpose.ilike(pat, escape="\\"),
                Visitor.full_name.ilike(pat, escape="\\"),
            )
        )

    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    pages = max(1, (total + per_page - 1) // per_page)
    page = max(1, min(page, pages))
    rows = list(
        db.session.scalars(
            stmt.order_by(Appointment.starts_at.desc(), Appointment.created_at.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        ).all()
    )
    attach_visit_progress(company_id, rows)
    return rows, total, page, pages


def week_schedule(company: Company, raw_week_start: str | None = None) -> dict:
    """Build a 7-day weekly calendar grid in Company.timezone."""
    tz = _company_tz(company)
    today_local = utcnow().astimezone(tz).date()
    anchor = today_local
    if raw_week_start:
        try:
            anchor = date.fromisoformat(raw_week_start.strip())
        except ValueError:
            anchor = today_local
    monday = anchor - timedelta(days=anchor.weekday())
    sunday = monday + timedelta(days=6)

    appts = list(
        db.session.scalars(
            select(Appointment)
            .options(joinedload(Appointment.department), joinedload(Appointment.visitor))
            .where(
                Appointment.company_id == company.id,
                Appointment.scheduled_date >= monday,
                Appointment.scheduled_date <= sunday,
            )
            .order_by(Appointment.scheduled_date.asc(), Appointment.start_time.asc())
        ).all()
    )
    attach_visit_progress(company.id, appts)
    by_day: dict[date, list[Appointment]] = {}
    for a in appts:
        by_day.setdefault(a.scheduled_date, []).append(a)

    days = []
    for offset in range(7):
        d = monday + timedelta(days=offset)
        days.append(
            {
                "label": WEEK_DAY_LABELS[offset],
                "date": d,
                "is_today": d == today_local,
                "appointments": by_day.get(d, []),
            }
        )
    return {
        "monday": monday,
        "sunday": sunday,
        "prev_week": (monday - timedelta(days=7)).isoformat(),
        "next_week": (monday + timedelta(days=7)).isoformat(),
        "days": days,
    }


def visitor_dashboard_data(visitor_id) -> dict:
    """Load the signed-in visitor's appointments, history, and in-app notifications."""
    with visitor_context(visitor_id):
        appts = list(
            db.session.scalars(
                select(Appointment)
                .options(joinedload(Appointment.company), joinedload(Appointment.department))
                .where(Appointment.visitor_id == visitor_id)
                .order_by(Appointment.starts_at.asc())
            ).all()
        )
        notifications = list(
            db.session.scalars(
                select(VisitorNotification)
                .where(VisitorNotification.visitor_id == visitor_id)
                .order_by(VisitorNotification.created_at.desc())
                .limit(30)
            ).all()
        )
        unread_count = db.session.scalar(
            select(func.count(VisitorNotification.id)).where(
                VisitorNotification.visitor_id == visitor_id,
                VisitorNotification.is_read.is_(False),
            )
        ) or 0

    attach_department_names(appts)
    active_appts = [a for a in appts if a.status in ACTIVE_LIST_STATUSES]
    past_appts = list(reversed([a for a in appts if a.status in HISTORY_STATUSES]))
    featured = active_appts[0] if active_appts else None
    return {
        "featured": featured,
        "active_appointments": active_appts,
        "past_appointments": past_appts,
        "notifications": notifications,
        "unread_count": int(unread_count),
    }


def visitor_bell_notifications(visitor_id, *, limit: int = 10) -> tuple[list[VisitorNotification], int]:
    """Return newest visitor notifications plus total unread count for the shared topbar bell."""
    with visitor_context(visitor_id):
        rows = list(
            db.session.scalars(
                select(VisitorNotification)
                .where(VisitorNotification.visitor_id == visitor_id)
                .order_by(VisitorNotification.created_at.desc())
                .limit(limit)
            ).all()
        )
        unread_count = (
            db.session.scalar(
                select(func.count(VisitorNotification.id)).where(
                    VisitorNotification.visitor_id == visitor_id,
                    VisitorNotification.is_read.is_(False),
                )
            )
            or 0
        )
    return rows, int(unread_count)


def mark_notification_read(visitor: Visitor, notification_id) -> bool:
    with visitor_context(visitor.id):
        notif = db.session.scalar(
            select(VisitorNotification).where(
                VisitorNotification.visitor_id == visitor.id,
                VisitorNotification.id == notification_id,
            )
        )
        if notif is None:
            return False
        if not notif.is_read:
            notif.is_read = True
            notif.read_at = utcnow()
            db.session.commit()
        return True


def mark_all_notifications_read(visitor: Visitor) -> int:
    with visitor_context(visitor.id):
        rows = list(
            db.session.scalars(
                select(VisitorNotification).where(
                    VisitorNotification.visitor_id == visitor.id,
                    VisitorNotification.is_read.is_(False),
                )
            ).all()
        )
        now_utc = utcnow()
        for row in rows:
            row.is_read = True
            row.read_at = now_utc
        if rows:
            db.session.commit()
        return len(rows)
