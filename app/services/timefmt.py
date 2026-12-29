"""User-facing 12-hour AM/PM time and readable date formatting helpers.

Database timestamps and inputs stay authoritative; formatting converts only at display time.
"""
import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_DISPLAY_TIMEZONE = "Asia/Kolkata"

_NUMERIC_TZ_RE = re.compile(r"^[+-]\d{2,4}$")

_KNOWN_SHORT_TZ: dict[str, str] = {
    "Asia/Kolkata": "IST",
    "UTC": "UTC",
    "Asia/Dubai": "GST",
    "Asia/Singapore": "SGT",
    "Asia/Qatar": "AST",
    "Asia/Riyadh": "AST",
    "Asia/Kuala_Lumpur": "MYT",
    "Asia/Tokyo": "JST",
    "Asia/Seoul": "KST",
    "Asia/Shanghai": "CST",
    "Asia/Hong_Kong": "HKT",
    "Asia/Bangkok": "ICT",
    "Asia/Jakarta": "WIB",
    "Asia/Karachi": "PKT",
    "Asia/Dhaka": "BST",
    "Asia/Kathmandu": "NPT",
    "Asia/Colombo": "IST",
    "Asia/Tehran": "IRST",
    "Australia/Perth": "AWST",
    "Pacific/Auckland": "NZST",
}


def _resolve_tz(tz_name: str | None) -> ZoneInfo:
    candidate = (tz_name or "").strip() or DEFAULT_DISPLAY_TIMEZONE
    try:
        return ZoneInfo(candidate)
    except ZoneInfoNotFoundError:
        try:
            return ZoneInfo(DEFAULT_DISPLAY_TIMEZONE)
        except ZoneInfoNotFoundError:
            return UTC


def short_tz_label(tz_name: str | None, moment: datetime | date | None = None) -> str:
    """Return a clean short timezone label (e.g. 'IST'), never raw offsets like '+0330'."""
    canonical = (tz_name or "").strip() or DEFAULT_DISPLAY_TIMEZONE
    z = _resolve_tz(canonical)
    if isinstance(moment, datetime):
        aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
        ref = aware.astimezone(z)
    elif isinstance(moment, date):
        ref = datetime(moment.year, moment.month, moment.day, 12, 0, tzinfo=UTC).astimezone(z)
    else:
        ref = datetime.now(UTC).astimezone(z)

    abbr = (ref.tzname() or "").strip()
    if abbr and not _NUMERIC_TZ_RE.match(abbr):
        return abbr
    canonical_resolved = getattr(z, "key", None) or canonical
    if canonical_resolved in _KNOWN_SHORT_TZ:
        return _KNOWN_SHORT_TZ[canonical_resolved]
    return ""


def _coerce_time(value: time | str | None) -> time | None:
    if value is None:
        return None
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        parts = text.split(":")
        if len(parts) < 2 or not (parts[0].isdigit() and parts[1].isdigit()):
            return None
        hour, minute = int(parts[0]), int(parts[1])
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return time(hour, minute)
    return None


def format_time_12h(value: time | str | None) -> str:
    """Format a time or 'HH:MM' string as 12-hour AM/PM without leading hour zero (e.g. '9:00 AM')."""
    if value is None:
        return "—"
    parsed = _coerce_time(value)
    if parsed is None:
        return str(value).strip() or "—"

    hour12 = parsed.hour % 12 or 12
    suffix = "AM" if parsed.hour < 12 else "PM"
    return f"{hour12}:{parsed.minute:02d} {suffix}"


def format_time_range_12h(start_val: time | str | None, end_val: time | str | None) -> str:
    """Format a time range compactly in phone style (e.g. '9:30 – 10:00 AM' or '11:30 AM – 12:30 PM')."""
    start_t = _coerce_time(start_val)
    end_t = _coerce_time(end_val)
    if start_t is None or end_t is None:
        return f"{format_time_12h(start_val)} – {format_time_12h(end_val)}"
    s_suf = "AM" if start_t.hour < 12 else "PM"
    e_suf = "AM" if end_t.hour < 12 else "PM"
    s_hr = start_t.hour % 12 or 12
    e_hr = end_t.hour % 12 or 12
    if s_suf == e_suf:
        return f"{s_hr}:{start_t.minute:02d} – {e_hr}:{end_t.minute:02d} {e_suf}"
    return f"{s_hr}:{start_t.minute:02d} {s_suf} – {e_hr}:{end_t.minute:02d} {e_suf}"


def format_date_readable(value: date | str | None) -> str:
    """Format a date or 'YYYY-MM-DD' string as '26 Dec 2026'."""
    if value is None:
        return "—"
    parsed: date | None
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return "—"
        try:
            parsed = date.fromisoformat(text)
        except ValueError:
            return text
    else:
        return str(value)

    return f"{parsed.day} {parsed.strftime('%b %Y')}"


def format_date_short(value: date | str | None, *, reference_date: date | None = None) -> str:
    """Format a date compactly as '28 Dec' (or '28 Dec 2027' if year differs from reference)."""
    if value is None:
        return "—"
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return "—"
        try:
            parsed = date.fromisoformat(text)
        except ValueError:
            return text
    else:
        return str(value)

    if reference_date is not None and parsed.year != reference_date.year:
        return f"{parsed.day} {parsed.strftime('%b %Y')}"
    return f"{parsed.day} {parsed.strftime('%b')}"


def format_datetime_12h(
    moment: datetime | None,
    tz_name: str | None = None,
    *,
    include_tz: bool = False,
) -> str:
    """Convert an aware datetime (or UTC naive fallback) into local 12-hour AM/PM display."""
    if not moment:
        return "—"
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    local = aware.astimezone(_resolve_tz(tz_name))
    date_part = format_date_readable(local.date())
    time_part = format_time_12h(local.time())
    if include_tz:
        abbr = short_tz_label(tz_name, aware)
        if abbr:
            return f"{date_part}, {time_part} {abbr}"
    return f"{date_part}, {time_part}"


def format_friendly_datetime(
    moment: datetime | None,
    tz_name: str | None = None,
    *,
    include_tz: bool = False,
    reference_now: datetime | None = None,
) -> str:
    """Format a datetime in phone-style local wording: 'Today, 5:36 PM', 'Yesterday, 4:10 PM', or '28 Dec, 9:30 AM'."""
    if not moment:
        return "—"
    z = _resolve_tz(tz_name)
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    local = aware.astimezone(z)
    ref = (
        (reference_now if reference_now.tzinfo is not None else reference_now.replace(tzinfo=UTC))
        if reference_now is not None
        else datetime.now(UTC)
    ).astimezone(z)

    local_d = local.date()
    today_d = ref.date()
    if local_d == today_d:
        day_lbl = "Today"
    elif local_d == today_d - timedelta(days=1):
        day_lbl = "Yesterday"
    else:
        day_lbl = format_date_short(local_d, reference_date=today_d)

    time_part = format_time_12h(local.time())
    out = f"{day_lbl}, {time_part}"
    if include_tz:
        abbr = short_tz_label(tz_name, aware)
        if abbr and abbr != "UTC":
            out = f"{out} {abbr}"
    return out


def format_slot_window(
    target_date: date,
    start_val: time | str | None,
    end_val: time | str | None,
    tz_name: str | None = None,
    *,
    include_tz: bool = False,
    reference_now: datetime | None = None,
) -> str:
    """Format a booking window as '28 Dec, 9:30 – 10:00 AM' (or Today/Yesterday when applicable)."""
    z = _resolve_tz(tz_name)
    ref = (
        (reference_now if reference_now.tzinfo is not None else reference_now.replace(tzinfo=UTC))
        if reference_now is not None
        else datetime.now(UTC)
    ).astimezone(z)
    today_d = ref.date()
    if target_date == today_d:
        day_lbl = "Today"
    elif target_date == today_d - timedelta(days=1):
        day_lbl = "Yesterday"
    else:
        day_lbl = format_date_short(target_date, reference_date=today_d)

    window = format_time_range_12h(start_val, end_val)
    out = f"{day_lbl}, {window}"
    if include_tz:
        abbr = short_tz_label(tz_name, target_date)
        if abbr and abbr != "UTC":
            out = f"{out} {abbr}"
    return out


def format_slot_window_tz(
    target_date: date,
    start_val: time | str | None,
    end_val: time | str | None,
    tz_name: str | None = None,
) -> str:
    """Template helper for appointment windows including short timezone label when set."""
    return format_slot_window(target_date, start_val, end_val, tz_name, include_tz=bool(tz_name))
