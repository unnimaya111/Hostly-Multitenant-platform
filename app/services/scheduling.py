"""Company weekly operating hours, holidays, timezone, pending expiry, and department slot capacity."""
from datetime import date, time
from zoneinfo import available_timezones

from sqlalchemy import select

from app.extensions import db
from app.models.company import Company, CompanyHoliday, CompanyHour
from app.services import audit
from app.services.directory import CONTROL_CHARS, all_departments

DAYS_OF_WEEK = (
    (0, "Monday"),
    (1, "Tuesday"),
    (2, "Wednesday"),
    (3, "Thursday"),
    (4, "Friday"),
    (5, "Saturday"),
    (6, "Sunday"),
)
SLOT_DURATIONS = (15, 20, 30, 45, 60)
MIN_EXPIRY_HOURS = 1
MAX_EXPIRY_HOURS = 336
MAX_SLOT_CAPACITY = 500
DEFAULT_OPEN_TIME = time(9, 0)
DEFAULT_CLOSE_TIME = time(17, 0)

_VALID_TIMEZONES = available_timezones()


def timezone_options(current_tz: str | None = None) -> list[tuple[str, str]]:
    """Return sorted IANA timezone options backed by tzdata."""
    zones = sorted(_VALID_TIMEZONES)
    if current_tz and current_tz not in _VALID_TIMEZONES:
        zones = [current_tz, *zones]
    return [(z, z) for z in zones]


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


def list_hours_grid(company: Company) -> list[dict]:
    """Return 7 day dicts (0..6), falling back to Mon-Fri 09:00-17:00 before first save."""
    saved = {
        row.day_of_week: row
        for row in db.session.scalars(
            select(CompanyHour).where(CompanyHour.company_id == company.id)
        ).all()
    }
    grid = []
    for day_idx, label in DAYS_OF_WEEK:
        row = saved.get(day_idx)
        if row is not None:
            grid.append(
                {
                    "day_of_week": day_idx,
                    "label": label,
                    "is_open": row.is_open,
                    "open_time": row.open_time.strftime("%H:%M") if row.open_time else "09:00",
                    "close_time": row.close_time.strftime("%H:%M") if row.close_time else "17:00",
                }
            )
        else:
            default_open = day_idx < 5
            grid.append(
                {
                    "day_of_week": day_idx,
                    "label": label,
                    "is_open": default_open,
                    "open_time": "09:00",
                    "close_time": "17:00",
                }
            )
    return grid


def update_hours_and_capacity(
    user, company: Company, form
) -> tuple[dict, list[dict], dict[str, str], dict[str, str]]:
    """Validate and save timezone, expiry hours, slot duration, weekly hours, and department slot capacity."""
    errors: dict[str, str] = {}
    tz_val = (form.get("timezone") or "").strip()
    if not tz_val or tz_val not in _VALID_TIMEZONES:
        errors["timezone"] = "Select a valid IANA timezone."

    raw_expiry = (form.get("pending_expiry_hours") or "").strip()
    expiry_val = company.pending_expiry_hours
    try:
        expiry_val = int(raw_expiry)
        if not (MIN_EXPIRY_HOURS <= expiry_val <= MAX_EXPIRY_HOURS):
            errors["pending_expiry_hours"] = (
                f"Pending expiry must be between {MIN_EXPIRY_HOURS} and {MAX_EXPIRY_HOURS} hours."
            )
    except ValueError:
        errors["pending_expiry_hours"] = "Enter a valid whole number of hours."

    raw_duration = (form.get("slot_duration_minutes") or "").strip()
    duration_val = company.slot_duration_minutes
    try:
        duration_val = int(raw_duration)
        if duration_val not in SLOT_DURATIONS:
            errors["slot_duration_minutes"] = "Choose a supported slot duration."
    except ValueError:
        errors["slot_duration_minutes"] = "Choose a supported slot duration."

    parsed_days = []
    submitted_grid = []
    for day_idx, label in DAYS_OF_WEEK:
        is_open = f"day_{day_idx}_open" in form
        start_raw = (form.get(f"day_{day_idx}_start") or "").strip()
        end_raw = (form.get(f"day_{day_idx}_end") or "").strip()
        submitted_grid.append(
            {
                "day_of_week": day_idx,
                "label": label,
                "is_open": is_open,
                "open_time": start_raw or "09:00",
                "close_time": end_raw or "17:00",
            }
        )
        if is_open:
            t_start = _parse_hhmm(start_raw)
            t_end = _parse_hhmm(end_raw)
            if t_start is None or t_end is None:
                errors[f"day_{day_idx}"] = f"Enter valid opening and closing times (HH:MM) for {label}."
            elif t_end <= t_start:
                errors[f"day_{day_idx}"] = f"Closing time must be after opening time for {label}."
            else:
                parsed_days.append((day_idx, True, t_start, t_end))
        else:
            parsed_days.append((day_idx, False, None, None))

    depts = [d for d in all_departments(company.id) if d.is_active]
    cap_values: dict[str, str] = {}
    parsed_caps: list[tuple] = []
    for dept in depts:
        key = f"cap_{dept.id}"
        if key not in form:
            continue
        raw_cap = (form.get(key) or "").strip()
        cap_values[str(dept.id)] = raw_cap
        try:
            cap_int = int(raw_cap)
        except ValueError:
            errors[key] = f"Enter a whole number between 1 and {MAX_SLOT_CAPACITY} for {dept.name}."
            continue
        if not (1 <= cap_int <= MAX_SLOT_CAPACITY):
            errors[key] = f"Slot capacity for {dept.name} must be between 1 and {MAX_SLOT_CAPACITY}."
            continue
        parsed_caps.append((dept, cap_int))

    form_values = {
        "timezone": tz_val,
        "pending_expiry_hours": raw_expiry,
        "slot_duration_minutes": raw_duration,
    }
    if errors:
        return form_values, submitted_grid, cap_values, errors

    company.timezone = tz_val
    company.pending_expiry_hours = expiry_val
    company.slot_duration_minutes = duration_val

    existing_hours = {
        row.day_of_week: row
        for row in db.session.scalars(
            select(CompanyHour).where(CompanyHour.company_id == company.id)
        ).all()
    }
    for day_idx, is_open, t_start, t_end in parsed_days:
        row = existing_hours.get(day_idx)
        if row is None:
            db.session.add(
                CompanyHour(
                    company_id=company.id,
                    day_of_week=day_idx,
                    is_open=is_open,
                    open_time=t_start,
                    close_time=t_end,
                )
            )
        else:
            row.is_open = is_open
            row.open_time = t_start
            row.close_time = t_end

    for dept, cap_int in parsed_caps:
        dept.slot_capacity = cap_int

    db.session.flush()
    audit.record(
        "company.hours_updated",
        actor_audience="staff",
        actor_id=user.id,
        company_id=company.id,
        detail={
            "timezone": tz_val,
            "pending_expiry_hours": expiry_val,
            "slot_duration_minutes": duration_val,
        },
    )
    db.session.commit()
    return form_values, list_hours_grid(company), cap_values, {}


def list_holidays(company_id) -> list[CompanyHoliday]:
    return list(
        db.session.scalars(
            select(CompanyHoliday)
            .where(CompanyHoliday.company_id == company_id)
            .order_by(CompanyHoliday.holiday_date.asc())
        ).all()
    )


def add_holiday(user, company: Company, form) -> tuple[CompanyHoliday | None, dict[str, str]]:
    errors: dict[str, str] = {}
    raw_date = (form.get("holiday_date") or "").strip()
    raw_name = form.get("holiday_name") or ""
    if CONTROL_CHARS.search(raw_name.replace("\t", " ").replace("\r", " ").replace("\n", " ")):
        errors["holiday_name"] = "Holiday name contains characters that are not allowed."
    name = " ".join(raw_name.split())
    if not name and "holiday_name" not in errors:
        errors["holiday_name"] = "Holiday name is required."
    elif len(name) > 120:
        errors["holiday_name"] = "Holiday name must be at most 120 characters."

    parsed_date = None
    if not raw_date:
        errors["holiday_date"] = "Choose a holiday date."
    else:
        try:
            parsed_date = date.fromisoformat(raw_date)
        except ValueError:
            errors["holiday_date"] = "Enter a valid date (YYYY-MM-DD)."

    if parsed_date is not None:
        exists = db.session.scalar(
            select(CompanyHoliday.id).where(
                CompanyHoliday.company_id == company.id,
                CompanyHoliday.holiday_date == parsed_date,
            )
        )
        if exists is not None:
            errors["holiday_date"] = "A holiday already exists on that date."

    if errors or parsed_date is None:
        return None, errors

    holiday = CompanyHoliday(company_id=company.id, holiday_date=parsed_date, name=name)
    db.session.add(holiday)
    db.session.flush()
    audit.record(
        "company.holiday_added",
        actor_audience="staff",
        actor_id=user.id,
        company_id=company.id,
        target_type="company_holiday",
        target_id=holiday.id,
        detail={"date": parsed_date.isoformat()},
    )
    db.session.commit()
    return holiday, {}


def delete_holiday(user, company: Company, holiday_id) -> bool:
    holiday = db.session.scalar(
        select(CompanyHoliday).where(
            CompanyHoliday.company_id == company.id,
            CompanyHoliday.id == holiday_id,
        )
    )
    if holiday is None:
        return False
    detail = {"date": holiday.holiday_date.isoformat(), "name": holiday.name}
    db.session.delete(holiday)
    db.session.flush()
    audit.record(
        "company.holiday_removed",
        actor_audience="staff",
        actor_id=user.id,
        company_id=company.id,
        target_type="company_holiday",
        target_id=holiday_id,
        detail=detail,
    )
    db.session.commit()
    return True
