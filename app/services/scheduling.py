"""Company weekly operating hours, holidays, timezone, pending expiry, and department slot capacity."""
import calendar as py_calendar
import re
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

import holidays as holidays_lib
from sqlalchemy import select

from app.extensions import db
from app.models.company import Company, CompanyHoliday, CompanyHour
from app.services import audit
from app.services.directory import CONTROL_CHARS, all_departments
from app.services.timefmt import format_time_12h, short_tz_label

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
_NUMERIC_TZ_ABBR_RE = re.compile(r"^[+-]\d{2,4}$")

_LEGACY_ALIAS_PREFIXES = ("Etc/", "US/", "Canada/", "Brazil/", "Mexico/", "Chile/", "SystemV/", "Antarctica/")
_LEGACY_ALIAS_NAMES = frozenset(
    {
        "Factory",
        "localtime",
        "Asia/Calcutta",
        "Asia/Katmandu",
        "Asia/Rangoon",
        "Asia/Saigon",
        "Asia/Dacca",
        "Asia/Ashkhabad",
        "Asia/Chungking",
        "Asia/Macao",
        "Asia/Thimbu",
        "Asia/Ujung_Pandang",
        "Asia/Ulan_Bator",
        "Europe/Kiev",
        "Europe/Belfast",
        "Europe/Tiraspol",
        "America/Buenos_Aires",
        "America/Godthab",
        "America/Indianapolis",
        "America/Louisville",
        "Australia/ACT",
        "Australia/Canberra",
        "Australia/LHI",
        "Australia/NSW",
        "Australia/North",
        "Australia/Queensland",
        "Australia/South",
        "Australia/Tasmania",
        "Australia/Victoria",
        "Australia/West",
        "Australia/Yancowinna",
    }
)

# Curated popular global timezones first, storing canonical IANA IDs cleanly.
_STANDARD_TIMEZONES: tuple[tuple[str, str, str], ...] = (
    ("Asia/Kolkata", "India Standard Time", "Kolkata, Bengaluru, Mumbai"),
    ("Asia/Dubai", "Gulf Standard Time", "Dubai"),
    ("Asia/Singapore", "Singapore Standard Time", "Singapore"),
    ("Europe/London", "Greenwich / UK Time", "London"),
    ("Europe/Paris", "Central European Time", "Paris, Berlin"),
    ("America/New_York", "Eastern Time", "New York"),
    ("America/Chicago", "Central Time", "Chicago"),
    ("America/Denver", "Mountain Time", "Denver"),
    ("America/Los_Angeles", "Pacific Time", "Los Angeles"),
    ("Australia/Sydney", "Australian Eastern Time", "Sydney"),
    ("UTC", "Coordinated Universal Time", "UTC"),
    ("Asia/Riyadh", "Arabia Standard Time", "Riyadh"),
    ("Asia/Qatar", "Arabia Standard Time", "Doha"),
    ("Asia/Kuala_Lumpur", "Malaysia Time", "Kuala Lumpur"),
    ("Asia/Tokyo", "Japan Standard Time", "Tokyo"),
    ("Europe/Berlin", "Central European Time", "Berlin"),
    ("Europe/Dublin", "Irish Standard Time", "Dublin"),
    ("America/Toronto", "Eastern Time", "Toronto"),
    ("America/Vancouver", "Pacific Time", "Vancouver"),
    ("Pacific/Auckland", "New Zealand Time", "Auckland"),
)

_FRIENDLY_TIMEZONE_NAMES: dict[str, tuple[str, str]] = {
    tz_id: (name, places) for tz_id, name, places in _STANDARD_TIMEZONES
}
_STANDARD_TIMEZONE_IDS: tuple[str, ...] = tuple(
    tz_id for tz_id, _name, _places in _STANDARD_TIMEZONES if tz_id in _VALID_TIMEZONES
)
_STANDARD_TIMEZONE_SET = frozenset(_STANDARD_TIMEZONE_IDS)


def is_second_saturday(target_date: date) -> bool:
    """Return True when target_date is the second Saturday of its calendar month."""
    return target_date.weekday() == 5 and 8 <= target_date.day <= 14


def is_valid_selectable_timezone(tz_id: str | None, existing_tz: str | None = None) -> bool:
    """Validate canonical IANA timezone IDs while preserving any legacy zone already saved on a company."""
    tz = (tz_id or "").strip()
    if not tz or tz not in _VALID_TIMEZONES:
        return False
    if tz in _STANDARD_TIMEZONE_SET:
        return True
    if existing_tz and tz == existing_tz:
        return True
    if tz == "UTC":
        return True
    return not ("/" not in tz or tz in _LEGACY_ALIAS_NAMES or tz.startswith(_LEGACY_ALIAS_PREFIXES))


def _format_utc_offset(offset) -> str:
    if offset is None:
        return "UTC+00:00"
    total_mins = round(offset.total_seconds() / 60)
    sign = "+" if total_mins >= 0 else "-"
    abs_mins = abs(total_mins)
    hh, mm = divmod(abs_mins, 60)
    return f"UTC{sign}{hh:02d}:{mm:02d}"


def format_timezone_label(tz_id: str, at_dt: datetime | date | None = None) -> str:
    """Format an IANA timezone ID cleanly as 'India Standard Time (IST, UTC+05:30) — Asia/Kolkata'."""
    if tz_id not in _VALID_TIMEZONES:
        return tz_id
    try:
        z = ZoneInfo(tz_id)
        if isinstance(at_dt, datetime):
            ref = at_dt.astimezone(UTC) if at_dt.tzinfo else at_dt.replace(tzinfo=UTC)
        elif isinstance(at_dt, date):
            ref = datetime(at_dt.year, at_dt.month, at_dt.day, 12, 0, tzinfo=UTC)
        else:
            ref = datetime.now(UTC)
        sample = ref.astimezone(z)
        offset_str = _format_utc_offset(sample.utcoffset())
        abbr = short_tz_label(tz_id, ref)
    except ZoneInfoNotFoundError:
        return tz_id

    friendly = _FRIENDLY_TIMEZONE_NAMES.get(tz_id)
    if friendly:
        name, _place = friendly
        if tz_id == "UTC":
            return f"Coordinated Universal Time (UTC, {offset_str}) — UTC"
        if abbr:
            return f"{name} ({abbr}, {offset_str}) — {tz_id}"
        return f"{name} ({offset_str}) — {tz_id}"

    parts = [part.replace("_", " ") for part in tz_id.split("/")]
    city = parts[-1]
    details = f"{abbr}, {offset_str}" if abbr else offset_str
    return f"{city} ({details}) — {tz_id}"


def timezone_options(current_tz: str | None = None) -> list[tuple[str, str]]:
    """Return deduplicated canonical IANA timezone options, keeping any existing company zone selectable."""
    opts: list[tuple[str, str]] = [
        (tz_id, format_timezone_label(tz_id)) for tz_id in _STANDARD_TIMEZONE_IDS
    ]
    if current_tz and current_tz not in _STANDARD_TIMEZONE_SET:
        opts.insert(0, (current_tz, format_timezone_label(current_tz)))
    return opts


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
            open_str = row.open_time.strftime("%H:%M") if row.open_time else "09:00"
            close_str = row.close_time.strftime("%H:%M") if row.close_time else "17:00"
        else:
            open_str = "09:00"
            close_str = "17:00"
        grid.append(
            {
                "day_of_week": day_idx,
                "label": label,
                "is_open": row.is_open if row is not None else (day_idx < 5),
                "open_time": open_str,
                "close_time": close_str,
                "open_time_12h": format_time_12h(open_str),
                "close_time_12h": format_time_12h(close_str),
            }
        )
    return grid


def update_hours_and_capacity(
    user, company: Company, form
) -> tuple[dict, list[dict], dict[str, str], dict[str, str]]:
    """Validate and save timezone, expiry hours, slot duration, weekly hours, and department slot capacity."""
    errors: dict[str, str] = {}
    simple_mode = form.get("hours_simple_mode") == "1" or (
        "mon_sat_start" in form and "day_0_start" not in form
    )
    tz_val = (form.get("timezone") or (company.timezone or "Asia/Kolkata" if simple_mode else "")).strip()
    if not is_valid_selectable_timezone(tz_val, existing_tz=company.timezone):
        errors["timezone"] = "Select a valid IANA timezone."

    if "pending_expiry_hours" in form:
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
    else:
        expiry_val = company.pending_expiry_hours
        raw_expiry = str(expiry_val)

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
    if simple_mode:
        start_raw = (form.get("mon_sat_start") or "").strip()
        end_raw = (form.get("mon_sat_end") or "").strip()
        t_start = _parse_hhmm(start_raw)
        t_end = _parse_hhmm(end_raw)
        if t_start is None or t_end is None:
            errors["mon_sat_hours"] = "Enter valid opening and closing times (HH:MM) for Monday to Saturday."
        elif t_end <= t_start:
            errors["mon_sat_hours"] = "Closing time must be after opening time."
        for day_idx, label in DAYS_OF_WEEK:
            is_open = day_idx < 6
            submitted_grid.append(
                {
                    "day_of_week": day_idx,
                    "label": label,
                    "is_open": is_open,
                    "open_time": (start_raw or "09:00") if is_open else "09:00",
                    "close_time": (end_raw or "17:00") if is_open else "17:00",
                }
            )
            if is_open and t_start is not None and t_end is not None:
                parsed_days.append((day_idx, True, t_start, t_end))
            else:
                parsed_days.append((day_idx, False, None, None))
    else:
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

    if "close_second_saturdays" in form:
        close_second_saturdays = True
    elif simple_mode:
        close_second_saturdays = bool(company.close_second_saturdays)
    else:
        close_second_saturdays = False

    form_values = {
        "timezone": tz_val,
        "pending_expiry_hours": raw_expiry,
        "slot_duration_minutes": raw_duration,
        "close_second_saturdays": close_second_saturdays,
        "mon_sat_start": (form.get("mon_sat_start") or "").strip(),
        "mon_sat_end": (form.get("mon_sat_end") or "").strip(),
    }
    if errors:
        return form_values, submitted_grid, cap_values, errors

    company.timezone = tz_val
    company.pending_expiry_hours = expiry_val
    company.slot_duration_minutes = duration_val
    company.close_second_saturdays = close_second_saturdays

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
            "close_second_saturdays": close_second_saturdays,
        },
    )
    db.session.commit()
    return form_values, list_hours_grid(company), cap_values, {}


_SHORT_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def format_concise_schedule(hours_grid: list[dict], *, close_second_saturdays: bool = False) -> str:
    """Format weekly hours into a concise human-readable summary like 'Mon–Sat: 9:00 AM–5:00 PM · Sun: Closed'."""
    if not hours_grid:
        return "Schedule not configured"
    groups: list[tuple[int, int, str]] = []
    for row in hours_grid:
        dow = int(row["day_of_week"])
        if row["is_open"]:
            val = f"{row['open_time_12h']}–{row['close_time_12h']}"
        else:
            val = "Closed"
        if groups and groups[-1][2] == val and groups[-1][1] == dow - 1:
            start_d, _end_d, _v = groups[-1]
            groups[-1] = (start_d, dow, val)
        else:
            groups.append((dow, dow, val))
    parts = []
    for start_d, end_d, val in groups:
        day_lbl = (
            _SHORT_DAYS[start_d]
            if start_d == end_d
            else f"{_SHORT_DAYS[start_d]}–{_SHORT_DAYS[end_d]}"
        )
        parts.append(f"{day_lbl}: {val}")
    if close_second_saturdays and hours_grid[5]["is_open"]:
        parts.append("Second Saturdays closed")
    return " · ".join(parts)


def combined_upcoming_holidays(
    upcoming_company: list[CompanyHoliday],
    upcoming_public: list[dict],
    *,
    limit: int = 12,
) -> list[dict]:
    """Merge company holidays and upcoming public holidays into one chronological list."""
    seen_company_dates = {h.holiday_date for h in upcoming_company}
    merged: list[dict] = []
    for h in upcoming_company:
        merged.append(
            {
                "date": h.holiday_date,
                "name": h.name,
                "source_label": "Company holiday",
                "is_closed": True,
                "holiday_id": h.id,
            }
        )
    for ph in upcoming_public:
        if ph["date"] in seen_company_dates:
            continue
        merged.append(
            {
                "date": ph["date"],
                "name": ph["name"],
                "source_label": ph["kind_label"],
                "is_closed": bool(ph.get("is_company_closed")),
                "holiday_id": None,
            }
        )
    merged.sort(key=lambda item: (item["date"], item["name"]))
    return merged[:limit]


def company_schedule_summary(company: Company) -> dict:
    """Shared schedule & upcoming holiday summary for Admin, Receptionist, and Platform views."""
    hours_grid = list_hours_grid(company)
    all_holidays = list_holidays(company.id)
    try:
        tz = ZoneInfo(company.timezone or "UTC")
    except ZoneInfoNotFoundError:
        tz = UTC
    today_local = datetime.now(UTC).astimezone(tz).date()
    upcoming_holidays = [h for h in all_holidays if h.holiday_date >= today_local]
    pub_map, location_label = public_holidays_for_company(
        company, years=(today_local.year, today_local.year + 1)
    )
    company_dates = {h.holiday_date for h in all_holidays}
    today_holiday = next((h for h in all_holidays if h.holiday_date == today_local), None)
    today_is_closed = _is_date_closed_by_company(
        today_local,
        company_holiday_dates=company_dates,
        hours_grid=hours_grid,
        close_second_saturdays=bool(company.close_second_saturdays),
    )
    upcoming_public = _collect_upcoming_public_holidays(
        pub_map,
        since_date=today_local,
        company_holiday_dates=company_dates,
        hours_grid=hours_grid,
        close_second_saturdays=bool(company.close_second_saturdays),
        limit=10,
    )
    return {
        "hours_grid": hours_grid,
        "concise_schedule": format_concise_schedule(
            hours_grid, close_second_saturdays=bool(company.close_second_saturdays)
        ),
        "today_hours_row": hours_grid[today_local.weekday()],
        "today_holiday": today_holiday,
        "today_is_closed": today_is_closed,
        "open_days": sum(1 for row in hours_grid if row["is_open"]),
        "sunday_closed": not hours_grid[6]["is_open"],
        "close_second_saturdays": bool(company.close_second_saturdays),
        "all_holidays": all_holidays,
        "upcoming_holidays": upcoming_holidays,
        "upcoming_public_holidays": upcoming_public,
        "combined_holidays": combined_upcoming_holidays(upcoming_holidays, upcoming_public),
        "location_label": location_label,
        "holiday_count": len(all_holidays),
        "today_local": today_local,
        "timezone_label": format_timezone_label(company.timezone),
    }


_COUNTRY_ISO_MAP: dict[str, str] = {
    "India": "IN",
    "United States": "US",
    "United Kingdom": "GB",
    "Canada": "CA",
    "Australia": "AU",
    "United Arab Emirates": "AE",
    "Singapore": "SG",
    "Germany": "DE",
    "Ireland": "IE",
    "Qatar": "QA",
    "Saudi Arabia": "SA",
    "Malaysia": "MY",
    "Japan": "JP",
    "Netherlands": "NL",
    "New Zealand": "NZ",
}

_STATE_SUBDIV_MAP: dict[tuple[str, str], str] = {
    ("IN", "Andaman and Nicobar Islands"): "AN",
    ("IN", "Andhra Pradesh"): "AP",
    ("IN", "Arunachal Pradesh"): "AR",
    ("IN", "Assam"): "AS",
    ("IN", "Bihar"): "BR",
    ("IN", "Chandigarh"): "CH",
    ("IN", "Chhattisgarh"): "CG",
    ("IN", "Dadra and Nagar Haveli and Daman and Diu"): "DH",
    ("IN", "Delhi"): "DL",
    ("IN", "Goa"): "GA",
    ("IN", "Gujarat"): "GJ",
    ("IN", "Haryana"): "HR",
    ("IN", "Himachal Pradesh"): "HP",
    ("IN", "Jammu and Kashmir"): "JK",
    ("IN", "Jharkhand"): "JH",
    ("IN", "Karnataka"): "KA",
    ("IN", "Kerala"): "KL",
    ("IN", "Ladakh"): "LA",
    ("IN", "Lakshadweep"): "LD",
    ("IN", "Madhya Pradesh"): "MP",
    ("IN", "Maharashtra"): "MH",
    ("IN", "Manipur"): "MN",
    ("IN", "Meghalaya"): "ML",
    ("IN", "Mizoram"): "MZ",
    ("IN", "Nagaland"): "NL",
    ("IN", "Odisha"): "OD",
    ("IN", "Puducherry"): "PY",
    ("IN", "Punjab"): "PB",
    ("IN", "Rajasthan"): "RJ",
    ("IN", "Sikkim"): "SK",
    ("IN", "Tamil Nadu"): "TN",
    ("IN", "Telangana"): "TS",
    ("IN", "Tripura"): "TR",
    ("IN", "Uttar Pradesh"): "UP",
    ("IN", "Uttarakhand"): "UK",
    ("IN", "West Bengal"): "WB",
    ("US", "California"): "CA",
    ("US", "Florida"): "FL",
    ("US", "Illinois"): "IL",
    ("US", "Massachusetts"): "MA",
    ("US", "New York"): "NY",
    ("US", "Texas"): "TX",
    ("US", "Washington"): "WA",
    ("GB", "England"): "ENG",
    ("GB", "Scotland"): "SCT",
    ("GB", "Wales"): "WLS",
    ("GB", "Northern Ireland"): "NIR",
    ("CA", "Alberta"): "AB",
    ("CA", "British Columbia"): "BC",
    ("CA", "Ontario"): "ON",
    ("CA", "Quebec"): "QC",
    ("AU", "New South Wales"): "NSW",
    ("AU", "Queensland"): "QLD",
    ("AU", "Victoria"): "VIC",
    ("AU", "Western Australia"): "WA",
    ("DE", "Bavaria"): "BY",
    ("DE", "Berlin"): "BE",
    ("DE", "Hamburg"): "HH",
    ("DE", "Hesse"): "HE",
    ("DE", "North Rhine-Westphalia"): "NW",
}


def public_holidays_for_company(
    company: Company,
    *,
    years: tuple[int, ...],
) -> tuple[dict[date, list[dict]], str | None]:
    """Return informational public holidays for the company's country and state without assuming closure."""
    app_row = getattr(company, "application", None)
    if app_row is None or not (app_row.country or "").strip():
        return {}, None

    country_name = app_row.country.strip()
    state_name = (app_row.state_region or "").strip()
    country_code = _COUNTRY_ISO_MAP.get(country_name)
    location_label = f"{state_name}, {country_name}" if state_name else country_name
    if not country_code:
        return {}, location_label

    year_list = sorted({int(y) for y in years})
    try:
        national = holidays_lib.country_holidays(country_code, years=year_list)
    except (NotImplementedError, KeyError, ValueError):
        return {}, location_label

    subdiv = _STATE_SUBDIV_MAP.get((country_code, state_name)) if state_name else None
    regional = None
    if subdiv:
        try:
            regional = holidays_lib.country_holidays(country_code, subdiv=subdiv, years=year_list)
        except (NotImplementedError, KeyError, ValueError):
            regional = None

    by_date: dict[date, list[dict]] = {}
    for dt, name in sorted(national.items()):
        display_name = regional.get(dt, name) if regional is not None else name
        by_date.setdefault(dt, []).append(
            {
                "name": display_name,
                "kind": "national_public",
                "kind_label": "National public holiday",
            }
        )

    if regional is not None:
        state_lbl = f"{state_name} public holiday" if state_name else "State public holiday"
        for dt, name in sorted(regional.items()):
            if dt in national:
                continue
            by_date.setdefault(dt, []).append(
                {
                    "name": name,
                    "kind": "state_public",
                    "kind_label": state_lbl,
                }
            )
    return by_date, location_label


def _is_date_closed_by_company(
    dt: date,
    *,
    company_holiday_dates: set[date],
    hours_grid: list[dict],
    close_second_saturdays: bool,
) -> bool:
    if dt in company_holiday_dates:
        return True
    if close_second_saturdays and is_second_saturday(dt):
        return True
    weekday_row = hours_grid[dt.weekday()]
    return not weekday_row["is_open"]


def _collect_upcoming_public_holidays(
    pub_map: dict[date, list[dict]],
    *,
    since_date: date,
    company_holiday_dates: set[date],
    hours_grid: list[dict],
    close_second_saturdays: bool,
    limit: int = 10,
) -> list[dict]:
    items: list[dict] = []
    for dt in sorted(d for d in pub_map if d >= since_date):
        is_closed = _is_date_closed_by_company(
            dt,
            company_holiday_dates=company_holiday_dates,
            hours_grid=hours_grid,
            close_second_saturdays=close_second_saturdays,
        )
        for entry in pub_map[dt]:
            items.append(
                {
                    "date": dt,
                    "name": entry["name"],
                    "kind": entry["kind"],
                    "kind_label": entry["kind_label"],
                    "is_company_closed": is_closed,
                }
            )
            if len(items) >= limit:
                return items
    return items


def build_month_calendar(company: Company, *, month_str: str | None = None) -> dict:
    """Build a Monday–Sunday monthly calendar grid combining company closures with public holidays."""
    try:
        tz = ZoneInfo(company.timezone or "UTC")
    except ZoneInfoNotFoundError:
        tz = UTC
    today_local = datetime.now(UTC).astimezone(tz).date()

    target_year, target_month = today_local.year, today_local.month
    clean_month = (month_str or "").strip()
    if re.match(r"^\d{4}-\d{2}$", clean_month):
        try:
            yy, mm = int(clean_month[:4]), int(clean_month[5:7])
            if 1 <= mm <= 12 and 2000 <= yy <= 2100:
                target_year, target_month = yy, mm
        except ValueError:
            pass

    first_day = date(target_year, target_month, 1)
    _, days_in_month = py_calendar.monthrange(target_year, target_month)
    leading_blanks = first_day.weekday()  # Monday=0 .. Sunday=6
    prev_month = (
        f"{target_year - 1}-12"
        if target_month == 1
        else f"{target_year}-{target_month - 1:02d}"
    )
    next_month = (
        f"{target_year + 1}-01"
        if target_month == 12
        else f"{target_year}-{target_month + 1:02d}"
    )

    hours_grid = list_hours_grid(company)
    all_company_holidays = list_holidays(company.id)
    company_by_date = {h.holiday_date: h for h in all_company_holidays}
    company_dates = set(company_by_date.keys())
    close_second_sat = bool(company.close_second_saturdays)
    pub_map, location_label = public_holidays_for_company(
        company, years=(target_year, today_local.year, today_local.year + 1)
    )

    days: list[dict] = []
    for day_num in range(1, days_in_month + 1):
        dt = date(target_year, target_month, day_num)
        is_sun = dt.weekday() == 6
        is_sun_closed = is_sun and not hours_grid[6]["is_open"]
        is_sec_sat = is_second_saturday(dt)
        is_sec_sat_closed = is_sec_sat and close_second_sat
        weekday_closed = not hours_grid[dt.weekday()]["is_open"]
        co_holiday = company_by_date.get(dt)
        pub_entries = pub_map.get(dt, [])
        is_closed = bool(
            is_sun_closed or is_sec_sat_closed or weekday_closed or co_holiday is not None
        )
        days.append(
            {
                "day": day_num,
                "date": dt,
                "iso": dt.isoformat(),
                "is_today": dt == today_local,
                "is_sunday": is_sun,
                "is_sunday_closed": is_sun_closed,
                "is_second_saturday": is_sec_sat,
                "is_second_saturday_closed": is_sec_sat_closed,
                "weekday_closed": weekday_closed,
                "company_holiday": co_holiday,
                "public_holidays": pub_entries,
                "has_public_holiday": bool(pub_entries),
                "is_closed": is_closed,
            }
        )

    upcoming_public = _collect_upcoming_public_holidays(
        pub_map,
        since_date=today_local,
        company_holiday_dates=company_dates,
        hours_grid=hours_grid,
        close_second_saturdays=close_second_sat,
        limit=10,
    )
    upcoming_company = [h for h in all_company_holidays if h.holiday_date >= today_local]
    return {
        "month_key": f"{target_year}-{target_month:02d}",
        "current_month_key": f"{today_local.year}-{today_local.month:02d}",
        "month_label": first_day.strftime("%B %Y"),
        "prev_month": prev_month,
        "next_month": next_month,
        "leading_blanks": leading_blanks,
        "days": days,
        "today_local": today_local,
        "timezone": company.timezone,
        "location_label": location_label,
        "sunday_closed": not hours_grid[6]["is_open"],
        "close_second_saturdays": close_second_sat,
        "company_holidays": all_company_holidays,
        "upcoming_company_holidays": upcoming_company,
        "upcoming_public_holidays": upcoming_public,
    }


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
