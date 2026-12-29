"""Stage 8.3 controlled visitor AI actions, validation, confirmation persistence, and execution."""
import hashlib
import json
import re
import secrets
from datetime import date, time, timedelta
from urllib.parse import quote
from uuid import UUID

from flask import has_request_context, url_for
from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload

from app.ai.context import AssistantContext
from app.ai.gateway import ActionProposal
from app.ai.multilingual import localize_system_text, translate_to_canonical_query
from app.extensions import db
from app.models.accounts import Visitor
from app.models.appointments import Appointment, AppointmentStatus
from app.models.assistant import (
    ActionConfirmationStatus,
    AssistantActionConfirmation,
    AssistantScope,
)
from app.models.base import utcnow
from app.models.company import Company
from app.models.directory import Department
from app.security.auth import hash_token
from app.security.tenancy import tenant_context, visitor_context
from app.services import appointments, audit
from app.services.directory import CONTROL_CHARS, parse_uuid

ACTION_CONFIRMATION_TTL = timedelta(minutes=15)

READ_ONLY_ACTIONS = frozenset({"check_available_slots", "list_my_appointments"})
MUTATING_ACTIONS = frozenset(
    {"request_appointment", "reschedule_appointment", "cancel_appointment"}
)
APPROVED_ACTIONS = READ_ONLY_ACTIONS | MUTATING_ACTIONS

_ELIGIBLE_VISITOR_STATUSES = frozenset(
    {
        AppointmentStatus.PENDING.value,
        AppointmentStatus.APPROVED.value,
        AppointmentStatus.RESCHEDULE_REQUESTED.value,
    }
)
_REF_PATTERN = re.compile(r"^APT-[A-Z0-9]{4,24}$")
_TIME_PATTERN = re.compile(r"^(\d{1,2}):(\d{2})$")

_ACTION_PARAM_KEYS: dict[str, frozenset[str]] = {
    "check_available_slots": frozenset({"company_slug", "department_id", "department_name", "date"}),
    "list_my_appointments": frozenset({"status"}),
    "request_appointment": frozenset(
        {"company_slug", "department_id", "department_name", "date", "slot_time", "purpose"}
    ),
    "reschedule_appointment": frozenset(
        {"reference", "department_id", "department_name", "date", "slot_time"}
    ),
    "cancel_appointment": frozenset({"reference"}),
}

ACTION_TOOL_DEFINITIONS: tuple[dict[str, object], ...] = (
    {
        "name": "check_available_slots",
        "description": (
            "Read-only check of available appointment time slots for an active Hostly company "
            "and department on a given YYYY-MM-DD date."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "company_slug": {"type": "string", "description": "Approved company slug (optional if already scoped)."},
                "department_id": {"type": "string", "description": "Department UUID."},
                "department_name": {"type": "string", "description": "Department name, e.g. Sales."},
                "date": {"type": "string", "description": "Target date in YYYY-MM-DD format."},
            },
            "required": ["date"],
        },
    },
    {
        "name": "list_my_appointments",
        "description": "Read-only list of the signed-in visitor's own appointments.",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "description": "Optional status filter: all, active, history, or an appointment status.",
                },
            },
        },
    },
    {
        "name": "request_appointment",
        "description": (
            "Prepare a confirmation card for the signed-in visitor to request a new appointment. "
            "Never executes without explicit user confirmation."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "company_slug": {"type": "string", "description": "Approved company slug (optional if already scoped)."},
                "department_id": {"type": "string", "description": "Department UUID."},
                "department_name": {"type": "string", "description": "Department name."},
                "date": {"type": "string", "description": "Date in YYYY-MM-DD format."},
                "slot_time": {"type": "string", "description": "24-hour slot time in HH:MM format."},
                "purpose": {"type": "string", "description": "Short reason for visit (max 280 chars)."},
            },
            "required": ["date", "slot_time", "purpose"],
        },
    },
    {
        "name": "reschedule_appointment",
        "description": (
            "Prepare a confirmation card for the signed-in visitor to reschedule one of their own appointments."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reference": {"type": "string", "description": "Appointment reference such as APT-12345678."},
                "department_id": {"type": "string", "description": "Optional new department UUID."},
                "department_name": {"type": "string", "description": "Optional new department name."},
                "date": {"type": "string", "description": "New date in YYYY-MM-DD format."},
                "slot_time": {"type": "string", "description": "New 24-hour slot time in HH:MM format."},
            },
            "required": ["reference", "date", "slot_time"],
        },
    },
    {
        "name": "cancel_appointment",
        "description": (
            "Prepare a confirmation card for the signed-in visitor to cancel one of their own appointments."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reference": {"type": "string", "description": "Appointment reference such as APT-12345678."},
            },
            "required": ["reference"],
        },
    },
)


def action_tool_schemas(ctx: AssistantContext) -> tuple[dict[str, object], ...]:
    """Expose action tools strictly in signed-in visitor scope."""
    if ctx.scope != AssistantScope.VISITOR.value or ctx.visitor_id is None:
        return ()
    return ACTION_TOOL_DEFINITIONS


_ACTION_INTENT_RE = re.compile(
    r"(?:^action:|appointment|appointments|\bslot\b|\bslots\b|\bbook\b|\bbooking\b|"
    r"\bschedule\b|\breschedule\b|\bcancel\b|\bavailability\b|\bavailable\b|\bvisit\b|\bapt-|"
    r"അപ്പോയിന്റ്മെന്റ്|സമയ|ലഭ്യ|റദ്ദാക്ക|മാറ്റ|ബുക്ക്|naale|nale|venam|venum|undo|indo|"
    r"raddakanam|radhakanam|mattanam|maattanam|ariyanam|cheyyanam|cheyanam)",
    re.IGNORECASE,
)

_NON_ACTION_TOPIC_PIVOT_RE = re.compile(
    r"(?:\bcv\b|\bresume\b|\bvacancy\b|\bvacancies\b|\bjob\b|\bjobs\b|"
    r"\bparking\b|\bescalation\b|\balarm\b|\bshuttle\b|\bopening hours\b|"
    r"ഒഴിവുകൾ|ജോലി|സിവി)",
    re.IGNORECASE,
)

_FOLLOWUP_WORKFLOW_CUE_RE = re.compile(
    r"(?:which department|available slots|which date|which time|which company|"
    r"ഏത് ഡിപ്പാർട്ട്മെന്റ്|ലഭ്യമായ സമയങ്ങൾ|ഏത് തീയതി|ഏത് സമയ|ഏത് കമ്പനി)",
    re.IGNORECASE,
)


def has_visitor_action_intent(
    message: str | None, *, canonical_query: str | None = None
) -> bool:
    """Return True when a visitor message (English, Malayalam, or Manglish) relates to appointments."""
    if message and _ACTION_INTENT_RE.search(message):
        return True
    canon = canonical_query if canonical_query is not None else translate_to_canonical_query(message)
    return bool(canon and _ACTION_INTENT_RE.search(canon))


def has_visitor_action_context(
    ctx: AssistantContext,
    message: str | None,
    *,
    history: tuple = (),
    canonical_query: str | None = None,
) -> bool:
    """Keep visitor appointment action tools enabled across multi-turn follow-ups (e.g. 'HR', '10:00')."""
    if ctx.scope != AssistantScope.VISITOR.value or ctx.visitor_id is None:
        return False
    if has_visitor_action_intent(message, canonical_query=canonical_query):
        return True
    if not history:
        return False
    msg_clean = (message or "").strip()
    canon = canonical_query if canonical_query is not None else translate_to_canonical_query(msg_clean)
    if _NON_ACTION_TOPIC_PIVOT_RE.search(msg_clean) or _NON_ACTION_TOPIC_PIVOT_RE.search(canon):
        return False
    if len(msg_clean) > 80:
        return False
    for turn in history[-4:]:
        content = getattr(turn, "content", "") or ""
        if has_visitor_action_intent(content) or _FOLLOWUP_WORKFLOW_CUE_RE.search(content):
            return True
    return False


def _clean_arg_str(raw: object, maximum: int, label: str, *, required: bool = False) -> tuple[str | None, str | None]:
    if raw is None:
        return (None, f"{label} is required.") if required else (None, None)
    if not isinstance(raw, str):
        return None, f"{label} must be text."
    if CONTROL_CHARS.search(raw):
        return None, f"{label} contains characters that are not allowed."
    cleaned = " ".join(raw.replace("\r", " ").replace("\n", " ").replace("\t", " ").split())
    if required and not cleaned:
        return None, f"{label} is required."
    if len(cleaned) > maximum:
        return None, f"{label} cannot exceed {maximum} characters."
    return (cleaned or None), None


def _validate_arg_keys(action_name: str, raw_args: object) -> tuple[dict[str, object] | None, str | None]:
    if not isinstance(raw_args, dict):
        return None, "Action arguments must be a JSON object."
    allowed = _ACTION_PARAM_KEYS.get(action_name, frozenset())
    unknown = sorted(set(raw_args.keys()) - allowed)
    if unknown:
        return None, f"Unsupported parameters for {action_name}: {', '.join(unknown)}."
    return dict(raw_args), None


def _parse_iso_date(raw: object) -> tuple[date | None, str | None]:
    text_val, err = _clean_arg_str(raw, 20, "Date", required=True)
    if err or text_val is None:
        return None, err or "Date is required."
    try:
        return date.fromisoformat(text_val), None
    except ValueError:
        return None, "Enter a valid date in YYYY-MM-DD format."


def _parse_slot_time(raw: object) -> tuple[str | None, str | None]:
    text_val, err = _clean_arg_str(raw, 10, "Time slot", required=True)
    if err or text_val is None:
        return None, err or "Time slot is required."
    match = _TIME_PATTERN.match(text_val)
    if not match:
        return None, "Enter a valid 24-hour time slot in HH:MM format."
    hour, minute = int(match.group(1)), int(match.group(2))
    try:
        normalized = time(hour, minute)
    except ValueError:
        return None, "Enter a valid 24-hour time slot in HH:MM format."
    return normalized.strftime("%H:%M"), None


def _parse_reference(raw: object) -> tuple[str | None, str | None]:
    text_val, err = _clean_arg_str(raw, 32, "Appointment reference", required=True)
    if err or text_val is None:
        return None, err or "Appointment reference is required."
    normalized = text_val.upper()
    if not _REF_PATTERN.match(normalized):
        return None, "Enter a valid appointment reference (e.g., APT-12345678)."
    return normalized, None


def _state_hash(data: dict[str, object]) -> str:
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _appointment_state_hash(action_name: str, appt: Appointment) -> str:
    return _state_hash(
        {
            "action": action_name,
            "appointment_id": str(appt.id),
            "company_id": str(appt.company_id),
            "department_id": str(appt.department_id),
            "status": appt.status,
            "scheduled_date": appt.scheduled_date.isoformat(),
            "slot_time": appt.start_time.strftime("%H:%M"),
        }
    )


def _request_state_hash(company_id: UUID, department_id: UUID, target_date: str, slot_str: str) -> str:
    return _state_hash(
        {
            "action": "request_appointment",
            "company_id": str(company_id),
            "department_id": str(department_id),
            "scheduled_date": target_date,
            "slot_time": slot_str,
        }
    )


def _resolve_visitor_company(
    ctx: AssistantContext,
    raw_slug: object,
    *,
    response_language: str = "en",
) -> tuple[Company | None, str | None]:
    slug_arg, err = _clean_arg_str(raw_slug, 80, "Company slug", required=False)
    if err:
        return None, err

    if ctx.company_id is not None:
        if slug_arg and ctx.company_slug and slug_arg.lower() != ctx.company_slug.lower():
            return None, (
                f"ഈ അസിസ്റ്റന്റ് {ctx.company_name} കമ്പനിക്കായി മാത്രമാണ്. മറ്റൊരു കമ്പനി തിരഞ്ഞെടുക്കാൻ "
                "ആ കമ്പനിയുടെ പേജ് അല്ലെങ്കിൽ പൊതുവായ Visitor അസിസ്റ്റന്റ് തുറക്കുക."
                if response_language == "ml"
                else (
                    f"This assistant is scoped to {ctx.company_name}. "
                    "Open the target company's page or the general Visitor assistant to use another company."
                )
            )
        company = db.session.get(Company, ctx.company_id)
    else:
        if not slug_arg:
            return None, (
                "ഏത് സജീവ കമ്പനിയിലേക്കാണ് അപ്പോയിന്റ്മെന്റ് വേണ്ടതെന്ന് വ്യക്തമാക്കാമോ?"
                if response_language == "ml"
                else "Specify which active Hostly company slug you want to book with."
            )
        company = db.session.scalar(
            select(Company).where(Company.slug == slug_arg.lower())
        )
        if company is None:
            company = db.session.scalar(
                select(Company).where(Company.display_name.ilike(slug_arg))
            )

    if company is None or not appointments.is_company_appointment_eligible(company):
        return None, (
            "ആ കമ്പനി നിലവിൽ സന്ദർശക അപ്പോയിന്റ്മെന്റുകൾ സ്വീകരിക്കുന്നില്ല."
            if response_language == "ml"
            else "That company is not currently accepting visitor appointments."
        )
    return company, None


DEPARTMENT_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("human resources", "hr", "h r"),
    ("it & security", "it", "i t", "information technology"),
    ("customer support", "support", "cs"),
    ("finance", "accounts"),
    ("engineering",),
    ("sales",),
    ("operations", "ops"),
    ("administration", "admin"),
    ("legal",),
    ("marketing",),
    ("facilities",),
    ("procurement",),
)


def _department_candidates(low_dept: str) -> tuple[str, ...]:
    for group in DEPARTMENT_ALIAS_GROUPS:
        if low_dept in group:
            return group
    return (low_dept,)


def _resolve_department(
    company_id: UUID,
    raw_dept_id: object,
    raw_dept_name: object,
    *,
    fallback_dept_id: UUID | None = None,
    response_language: str = "en",
) -> tuple[Department | None, str | None]:
    dept_uuid_str, id_err = _clean_arg_str(raw_dept_id, 64, "Department ID", required=False)
    if id_err:
        return None, id_err
    dept_name, name_err = _clean_arg_str(raw_dept_name, 120, "Department name", required=False)
    if name_err:
        return None, name_err

    with tenant_context(company_id):
        active_depts = db.session.scalars(
            select(Department)
            .where(Department.company_id == company_id, Department.is_active.is_(True))
            .order_by(Department.name.asc())
        ).all()

    if not active_depts:
        return None, (
            "ഈ കമ്പനിയിൽ ബുക്കിംഗിനായി സജീവ ഡിപ്പാർട്ട്മെന്റുകൾ ലഭ്യമല്ല."
            if response_language == "ml"
            else "This company does not have active departments available for booking yet."
        )

    if dept_uuid_str:
        parsed = parse_uuid(dept_uuid_str)
        if parsed is None:
            return None, "Choose a valid active department."
        for dept in active_depts:
            if dept.id == parsed:
                return dept, None
        return None, "That department is not active for this company."

    if dept_name:
        low_dept = dept_name.lower()
        candidates = _department_candidates(low_dept)
        exact = [d for d in active_depts if d.name.lower() in candidates]
        if len(exact) == 1:
            return exact[0], None
        partial = [d for d in active_depts if any(c in d.name.lower() for c in candidates)]
        if len(partial) == 1:
            return partial[0], None
        available = ", ".join(d.name for d in active_depts)
        return None, (
            f"ലഭ്യമായ ഡിപ്പാർട്ട്മെന്റുകളിൽ ഒന്ന് തിരഞ്ഞെടുക്കുക: {available}."
            if response_language == "ml"
            else f"Choose one of the active departments: {available}."
        )

    if fallback_dept_id is not None:
        for dept in active_depts:
            if dept.id == fallback_dept_id:
                return dept, None
        return None, "The appointment's department is no longer active."

    if len(active_depts) == 1:
        return active_depts[0], None

    available = ", ".join(d.name for d in active_depts)
    return None, (
        f"ഒരു ഡിപ്പാർട്ട്മെന്റ് തിരഞ്ഞെടുക്കുക ({available})."
        if response_language == "ml"
        else f"Choose a department ({available})."
    )


def _load_owned_appointment(
    ctx: AssistantContext,
    reference: str,
) -> tuple[Appointment | None, Company | None, str | None]:
    with visitor_context(ctx.visitor_id):
        stmt = (
            select(Appointment)
            .options(joinedload(Appointment.department), joinedload(Appointment.company))
            .where(
                Appointment.visitor_id == ctx.visitor_id,
                Appointment.reference == reference,
            )
        )
        appt = db.session.scalar(stmt)

    if appt is None:
        return None, None, f"No appointment with reference {reference} was found on your account."

    if ctx.company_id is not None and appt.company_id != ctx.company_id:
        return None, None, (
            f"Appointment {reference} belongs to another company. "
            "Open that company's assistant or your main Visitor assistant."
        )

    company = appt.company
    if company is None or not appointments.is_company_appointment_eligible(company):
        return None, None, "That company is not currently active for visitor changes."
    return appt, company, None


def _audit_action(
    event_name: str,
    *,
    visitor_id: UUID | None,
    company_id: UUID | None = None,
    target_type: str | None = None,
    target_id: UUID | None = None,
    detail: dict[str, object] | None = None,
) -> None:
    audit.record(
        event_name,
        actor_audience="visitor" if visitor_id is not None else None,
        actor_id=visitor_id,
        company_id=company_id,
        target_type=target_type,
        target_id=target_id,
        detail=detail or {},
    )


def build_slot_picker_data(
    company: Company,
    dept: Department,
    target_date: date,
    slots: list[dict],
    *,
    response_language: str = "en",
) -> dict[str, object]:
    """Build grouped Morning / Afternoon selectable time-slot UI data from real schedule availability."""
    morning = [
        {"value": s["value"], "label": s["value"]}
        for s in slots[:24]
        if s["start_time"].hour < 12
    ]
    afternoon = [
        {"value": s["value"], "label": s["value"]}
        for s in slots[:24]
        if s["start_time"].hour >= 12
    ]
    return {
        "company_name": company.display_name,
        "department_name": dept.name,
        "date": target_date.isoformat(),
        "timezone": company.timezone or "Asia/Kolkata",
        "lang": response_language,
        "intro": (
            "താഴെ നൽകിയിരിക്കുന്ന സമയങ്ങളിൽ ഒന്ന് തിരഞ്ഞെടുക്കുക:"
            if response_language == "ml"
            else "Choose an available time slot below:"
        ),
        "date_label": "തീയതി" if response_language == "ml" else "Date",
        "morning_label": "രാവിലെ (Morning)" if response_language == "ml" else "Morning",
        "afternoon_label": "ഉച്ചയ്ക്ക് ശേഷം (Afternoon)" if response_language == "ml" else "Afternoon",
        "morning": morning,
        "afternoon": afternoon,
    }


def _execute_check_available_slots(
    ctx: AssistantContext,
    args: dict[str, object],
    *,
    response_language: str = "en",
) -> tuple[str, dict[str, object] | None, bool]:
    target_date, date_err = _parse_iso_date(args.get("date"))
    if date_err or target_date is None:
        return date_err or "Date is required.", None, False

    company, comp_err = _resolve_visitor_company(
        ctx, args.get("company_slug"), response_language=response_language
    )
    if comp_err or company is None:
        return comp_err or "Company unavailable.", None, False

    dept, dept_err = _resolve_department(
        company.id,
        args.get("department_id"),
        args.get("department_name"),
        response_language=response_language,
    )
    if dept_err or dept is None:
        return dept_err or "Department unavailable.", None, False

    slots, slot_msg = appointments.available_slots_for_date(company, dept.id, target_date)
    _audit_action(
        "assistant.action_read",
        visitor_id=ctx.visitor_id,
        company_id=company.id,
        target_type="department",
        target_id=dept.id,
        detail={"action_name": "check_available_slots", "mode": "read_only"},
    )
    if not slots:
        if response_language == "ml":
            return (
                f"{company.display_name} · {dept.name} ഡിപ്പാർട്ട്മെന്റിൽ {target_date.isoformat()} തീയതിയിൽ "
                "ലഭ്യമായ സമയങ്ങളൊന്നുമില്ല."
            ), None, False
        return (
            slot_msg or f"No slots are available for {company.display_name} ({dept.name}) on {target_date.isoformat()}."
        ), None, False

    picker = build_slot_picker_data(
        company, dept, target_date, slots, response_language=response_language
    )
    if response_language == "ml":
        summary = ", ".join(str(s["value"]) for s in slots[:12])
        suffix = " …" if len(slots) > 12 else ""
        first_slot = slots[0]["value"]
        return (
            f"{company.display_name} · {dept.name} ഡിപ്പാർട്ട്മെന്റിൽ {target_date.isoformat()}-ന് ലഭ്യമായ സമയങ്ങൾ: "
            f"{summary}{suffix}. അപ്പോയിന്റ്മെന്റ് അഭ്യർത്ഥിക്കാൻ ഒരു സമയം (ഉദാ: {first_slot}) നൽകുക."
        ), picker, False

    summary = ", ".join(str(s["value"]) for s in slots[:12])
    suffix = " …" if len(slots) > 12 else ""
    first_slot = slots[0]["value"]
    return (
        f"Available slots for {company.display_name} · {dept.name} on {target_date.isoformat()}: "
        f"{summary}{suffix}. Reply with a time (for example, {first_slot}) to request an appointment."
    ), picker, False


def _execute_list_my_appointments(
    ctx: AssistantContext,
    args: dict[str, object],
    *,
    response_language: str = "en",
) -> tuple[str, bool]:
    raw_status, status_err = _clean_arg_str(args.get("status"), 32, "Status filter", required=False)
    if status_err:
        return status_err, False

    now = utcnow()
    overdue_pending = (
        (Appointment.status == AppointmentStatus.PENDING.value)
        & Appointment.expires_at.is_not(None)
        & (Appointment.expires_at <= now)
    )
    not_overdue_pending = or_(
        Appointment.status != AppointmentStatus.PENDING.value,
        Appointment.expires_at.is_(None),
        Appointment.expires_at > now,
    )

    with visitor_context(ctx.visitor_id):
        stmt = (
            select(Appointment)
            .options(joinedload(Appointment.department), joinedload(Appointment.company))
            .where(Appointment.visitor_id == ctx.visitor_id)
        )
        if ctx.company_id is not None:
            stmt = stmt.where(Appointment.company_id == ctx.company_id)

        if raw_status:
            norm = raw_status.lower()
            if norm == "active":
                stmt = stmt.where(
                    Appointment.status.in_(_ELIGIBLE_VISITOR_STATUSES),
                    not_overdue_pending,
                )
            elif norm == "history":
                stmt = stmt.where(
                    or_(~Appointment.status.in_(_ELIGIBLE_VISITOR_STATUSES), overdue_pending)
                )
            elif norm != "all":
                stmt = stmt.where(func.lower(Appointment.status) == norm)
                if norm == AppointmentStatus.PENDING.value.lower():
                    stmt = stmt.where(not_overdue_pending)

        rows = db.session.scalars(
            stmt.order_by(Appointment.scheduled_date.desc(), Appointment.start_time.desc()).limit(15)
        ).all()

    _audit_action(
        "assistant.action_read",
        visitor_id=ctx.visitor_id,
        company_id=ctx.company_id,
        detail={"action_name": "list_my_appointments", "mode": "read_only", "count": len(rows)},
    )
    if not rows:
        if response_language == "ml":
            scope_note = f" ({ctx.company_name})" if ctx.company_name else ""
            return f"നിങ്ങളുടെ അക്കൗണ്ടിൽ അപ്പോയിന്റ്മെന്റുകളൊന്നും{scope_note} കണ്ടെത്തിയില്ല.", False
        scope_note = f" at {ctx.company_name}" if ctx.company_name else ""
        return f"You have no matching appointments{scope_note}.", False

    shown = rows[:8]
    dept_names: dict[UUID, str] = {}
    for comp_id in {a.company_id for a in shown}:
        with tenant_context(comp_id):
            pairs = db.session.execute(
                select(Department.id, Department.name).where(Department.company_id == comp_id)
            ).all()
            dept_names.update({did: dname for did, dname in pairs})

    lines = []
    for appt in shown:
        comp_name = appt.company.display_name if appt.company else "Company"
        dept_name = dept_names.get(appt.department_id) or (
            appt.department.name if appt.department else "Department"
        )
        shown_status = (
            "Cancelled (expired)"
            if (
                appt.status == AppointmentStatus.PENDING.value
                and appt.expires_at is not None
                and appt.expires_at <= now
            )
            else appt.display_status
        )
        lines.append(
            f"{appt.reference}: {comp_name} · {dept_name} on {appt.scheduled_date.isoformat()} "
            f"at {appt.start_time.strftime('%H:%M')} ({shown_status})"
        )
    prefix = "നിങ്ങളുടെ അപ്പോയിന്റ്മെന്റുകൾ:\n- " if response_language == "ml" else "Your appointments:\n- "
    return prefix + "\n- ".join(lines), False


def _prepare_mutating_proposal(
    ctx: AssistantContext,
    action_name: str,
    args: dict[str, object],
    *,
    conversation_id: UUID | None,
    response_language: str = "en",
) -> tuple[str, dict[str, object] | None, bool, str]:
    """Validate and persist a single-use confirmation card for a mutating visitor action."""
    now = utcnow()
    if action_name == "request_appointment":
        target_date, date_err = _parse_iso_date(args.get("date"))
        if date_err or target_date is None:
            return date_err or "Date is required.", None, False, "action_rejected"
        slot_str, slot_err = _parse_slot_time(args.get("slot_time"))
        if slot_err or slot_str is None:
            return slot_err or "Time slot is required.", None, False, "action_rejected"
        purpose, purpose_err = _clean_arg_str(args.get("purpose"), 280, "Purpose", required=True)
        if purpose_err or purpose is None:
            return purpose_err or "Purpose is required.", None, False, "action_rejected"
        company, comp_err = _resolve_visitor_company(ctx, args.get("company_slug"))
        if comp_err or company is None:
            return comp_err or "Company unavailable.", None, False, "action_rejected"
        dept, dept_err = _resolve_department(
            company.id, args.get("department_id"), args.get("department_name")
        )
        if dept_err or dept is None:
            return dept_err or "Department unavailable.", None, False, "action_rejected"

        slots, slot_msg = appointments.available_slots_for_date(company, dept.id, target_date)
        if not any(s["value"] == slot_str for s in slots):
            return (
                slot_msg or f"Slot {slot_str} on {target_date.isoformat()} is not available for {dept.name}."
            ), None, False, "action_rejected"

        summary_title = f"Confirm appointment request at {company.display_name}"
        details = [
            {"label": "Company", "value": company.display_name},
            {"label": "Department", "value": dept.name},
            {"label": "Date", "value": target_date.isoformat()},
            {"label": "Time", "value": slot_str},
            {"label": "Purpose", "value": purpose},
        ]
        payload = {
            "company_id": str(company.id),
            "department_id": str(dept.id),
            "date": target_date.isoformat(),
            "slot_time": slot_str,
            "purpose": purpose,
        }
        appt_id = None
        state_hash = _request_state_hash(company.id, dept.id, target_date.isoformat(), slot_str)
        reply_text = (
            f"Review your appointment request for {company.display_name} ({dept.name}) "
            f"on {target_date.isoformat()} at {slot_str}, then confirm below."
        )

    elif action_name == "reschedule_appointment":
        ref, ref_err = _parse_reference(args.get("reference"))
        if ref_err or ref is None:
            return ref_err or "Appointment reference is required.", None, False, "action_rejected"
        target_date, date_err = _parse_iso_date(args.get("date"))
        if date_err or target_date is None:
            return date_err or "Date is required.", None, False, "action_rejected"
        slot_str, slot_err = _parse_slot_time(args.get("slot_time"))
        if slot_err or slot_str is None:
            return slot_err or "Time slot is required.", None, False, "action_rejected"

        appt, company, appt_err = _load_owned_appointment(ctx, ref)
        if appt_err or appt is None or company is None:
            _audit_action(
                "assistant.action_rejected",
                visitor_id=ctx.visitor_id,
                company_id=ctx.company_id,
                detail={"action_name": action_name, "reason": "not_found_or_denied"},
            )
            return appt_err or "Appointment not found.", None, False, "action_rejected"

        with tenant_context(company.id):
            appointments._expire_if_due(appt, company, now_utc=now)
            has_visit = appointments._has_visit(company.id, appt.id)
        if appt.status not in _ELIGIBLE_VISITOR_STATUSES or has_visit:
            return (
                f"Appointment {appt.reference} ({appt.status}) cannot be rescheduled."
            ), None, False, "action_rejected"

        dept, dept_err = _resolve_department(
            company.id,
            args.get("department_id"),
            args.get("department_name"),
            fallback_dept_id=appt.department_id,
        )
        if dept_err or dept is None:
            return dept_err or "Department unavailable.", None, False, "action_rejected"

        slots, slot_msg = appointments.available_slots_for_date(
            company, dept.id, target_date, exclude_appointment_id=appt.id
        )
        if not any(s["value"] == slot_str for s in slots):
            return (
                slot_msg or f"Slot {slot_str} on {target_date.isoformat()} is not available for {dept.name}."
            ), None, False, "action_rejected"

        summary_title = f"Confirm reschedule for {appt.reference}"
        details = [
            {"label": "Reference", "value": appt.reference},
            {"label": "Company", "value": company.display_name},
            {"label": "New department", "value": dept.name},
            {"label": "New date", "value": target_date.isoformat()},
            {"label": "New time", "value": slot_str},
        ]
        payload = {
            "reference": appt.reference,
            "department_id": str(dept.id),
            "date": target_date.isoformat(),
            "slot_time": slot_str,
        }
        appt_id = appt.id
        state_hash = _appointment_state_hash(action_name, appt)
        reply_text = (
            f"Review your reschedule request for {appt.reference} ({company.display_name}, "
            f"{dept.name}) to {target_date.isoformat()} at {slot_str}, then confirm below."
        )

    else:  # cancel_appointment
        ref, ref_err = _parse_reference(args.get("reference"))
        if ref_err or ref is None:
            return ref_err or "Appointment reference is required.", None, False, "action_rejected"

        appt, company, appt_err = _load_owned_appointment(ctx, ref)
        if appt_err or appt is None or company is None:
            _audit_action(
                "assistant.action_rejected",
                visitor_id=ctx.visitor_id,
                company_id=ctx.company_id,
                detail={"action_name": action_name, "reason": "not_found_or_denied"},
            )
            return appt_err or "Appointment not found.", None, False, "action_rejected"

        with tenant_context(company.id):
            appointments._expire_if_due(appt, company, now_utc=now)
            has_visit = appointments._has_visit(company.id, appt.id)
        if appt.status not in _ELIGIBLE_VISITOR_STATUSES or has_visit:
            return (
                f"Appointment {appt.reference} ({appt.status}) cannot be cancelled."
            ), None, False, "action_rejected"

        dept_name = appt.department.name if appt.department else "Department"
        summary_title = f"Confirm cancellation for {appt.reference}"
        details = [
            {"label": "Reference", "value": appt.reference},
            {"label": "Company", "value": company.display_name},
            {"label": "Department", "value": dept_name},
            {"label": "Scheduled", "value": f"{appt.scheduled_date.isoformat()} {appt.start_time.strftime('%H:%M')}"},
            {"label": "Current status", "value": appt.status},
        ]
        payload = {"reference": appt.reference}
        appt_id = appt.id
        state_hash = _appointment_state_hash(action_name, appt)
        reply_text = (
            f"Review cancellation details for {appt.reference} ({company.display_name}), then confirm below."
        )

    raw_token = secrets.token_urlsafe(32)
    expires_at = now + ACTION_CONFIRMATION_TTL
    with visitor_context(ctx.visitor_id):
        conf = AssistantActionConfirmation(
            scope=AssistantScope.VISITOR.value,
            visitor_id=ctx.visitor_id,
            company_id=company.id,
            conversation_id=conversation_id,
            appointment_id=appt_id,
            action_name=action_name,
            token_hash=hash_token(raw_token),
            target_state_hash=state_hash,
            summary_title=summary_title[:160],
            payload_json=json.dumps(payload, sort_keys=True),
            status=ActionConfirmationStatus.PENDING.value,
            expires_at=expires_at,
            created_at=now,
            updated_at=now,
        )
        db.session.add(conf)
        db.session.flush()

    _audit_action(
        "assistant.action_proposed",
        visitor_id=ctx.visitor_id,
        company_id=company.id,
        target_type="assistant_action_confirmation",
        target_id=conf.id,
        detail={
            "action_name": action_name,
            "appointment_id": str(appt_id) if appt_id else None,
        },
    )

    encoded = quote(raw_token, safe="")
    lang_suffix = "?lang=ml" if response_language == "ml" else ""
    confirm_url = (
        url_for("visitor.confirm_assistant_action", token=encoded, lang="ml" if response_language == "ml" else None)
        if has_request_context()
        else f"/visitor/assistant/actions/{encoded}/confirm{lang_suffix}"
    )
    cancel_url = (
        url_for("visitor.cancel_assistant_action", token=encoded, lang="ml" if response_language == "ml" else None)
        if has_request_context()
        else f"/visitor/assistant/actions/{encoded}/cancel{lang_suffix}"
    )
    if response_language == "ml":
        if action_name == "request_appointment":
            reply_text = (
                f"{company.display_name} ({dept.name}) ഡിപ്പാർട്ട്മെന്റിലേക്ക് {target_date.isoformat()} തീയതി "
                f"{slot_str}-നുള്ള അപ്പോയിന്റ്മെന്റ് അഭ്യർത്ഥന പരിശോധിച്ച് താഴെ സ്ഥിരീകരിക്കുക."
            )
            card_title = f"{company.display_name} — അപ്പോയിന്റ്മെന്റ് അഭ്യർത്ഥന സ്ഥിരീകരിക്കുക"
        elif action_name == "reschedule_appointment":
            reply_text = (
                f"{appt.reference} ({company.display_name}, {dept.name}) അപ്പോയിന്റ്മെന്റ് "
                f"{target_date.isoformat()} {slot_str}-ലേക്ക് മാറ്റുന്നത് താഴെ പരിശോധിച്ച് സ്ഥിരീകരിക്കുക."
            )
            card_title = f"{appt.reference} — സമയം മാറ്റൽ സ്ഥിരീകരിക്കുക"
        else:
            reply_text = (
                f"{appt.reference} ({company.display_name}) അപ്പോയിന്റ്മെന്റ് റദ്ദാക്കൽ വിവരങ്ങൾ "
                "താഴെ പരിശോധിച്ച് സ്ഥിരീകരിക്കുക."
            )
            card_title = f"{appt.reference} — റദ്ദാക്കൽ സ്ഥിരീകരിക്കുക"
    else:
        card_title = conf.summary_title

    action_card: dict[str, object] = {
        "title": card_title,
        "action_name": action_name,
        "lang": response_language,
        "details": details,
        "expires_at": expires_at.isoformat(),
        "expires_in_minutes": 15,
        "confirm_url": confirm_url,
        "cancel_url": cancel_url,
        "confirm_label": localize_system_text("confirm_card_confirm_label", response_language),
        "cancel_label": localize_system_text("confirm_card_cancel_label", response_language),
        "expiry_note": localize_system_text("confirm_card_meta", response_language, mins=15),
    }
    return reply_text, action_card, False, "action_proposed"


def propose_visitor_action(
    ctx: AssistantContext,
    proposal: ActionProposal,
    *,
    conversation_id: UUID | None = None,
    response_language: str = "en",
) -> tuple[str, dict[str, object] | None, dict[str, object] | None, bool, str]:
    """Validate and execute read-only or propose mutating visitor actions with slot_picker UI data."""
    if ctx.scope != AssistantScope.VISITOR.value or ctx.visitor_id is None:
        _audit_action(
            "assistant.action_rejected",
            visitor_id=ctx.visitor_id,
            company_id=ctx.company_id,
            detail={"action_name": proposal.name, "reason": "scope_denied", "scope": ctx.scope},
        )
        return (
            "ഈ പ്രവർത്തനങ്ങൾ സൈൻ ഇൻ ചെയ്ത വിസിറ്റർ അക്കൗണ്ടിൽ മാത്രമേ ലഭ്യമാകൂ."
            if response_language == "ml"
            else "Assistant actions are only available in a signed-in Visitor account session."
        ), None, None, True, "refusal"

    if proposal.name not in APPROVED_ACTIONS:
        _audit_action(
            "assistant.action_rejected",
            visitor_id=ctx.visitor_id,
            company_id=ctx.company_id,
            detail={"action_name": proposal.name[:64], "reason": "unapproved_action"},
        )
        return (
            "ക്ഷമിക്കണം, ആ പ്രവർത്തനം എനിക്ക് ചെയ്യാൻ കഴിയില്ല. ലഭ്യമായ സമയങ്ങൾ, നിങ്ങളുടെ അപ്പോയിന്റ്മെന്റുകൾ, "
            "അല്ലെങ്കിൽ പുതിയ അഭ്യർത്ഥന/മാറ്റം/റദ്ദാക്കൽ സ്ഥിരീകരണങ്ങൾ എന്നിവയിൽ മാത്രമേ സഹായിക്കാനാകൂ."
            if response_language == "ml"
            else "I cannot perform that action. I can only check slots, list your appointments, or help you confirm an appointment request, reschedule, or cancellation."
        ), None, None, True, "refusal"

    clean_args, key_err = _validate_arg_keys(proposal.name, proposal.arguments)
    if key_err or clean_args is None:
        _audit_action(
            "assistant.action_rejected",
            visitor_id=ctx.visitor_id,
            company_id=ctx.company_id,
            detail={"action_name": proposal.name, "reason": "invalid_args"},
        )
        return key_err or "Invalid action parameters.", None, None, False, "action_rejected"

    if proposal.name == "check_available_slots":
        text_out, slot_picker, refused = _execute_check_available_slots(
            ctx, clean_args, response_language=response_language
        )
        return text_out, None, slot_picker, refused, "answered"

    if proposal.name == "list_my_appointments":
        text_out, refused = _execute_list_my_appointments(
            ctx, clean_args, response_language=response_language
        )
        return text_out, None, None, refused, "answered"

    reply_t, acard, refused, out = _prepare_mutating_proposal(
        ctx,
        proposal.name,
        clean_args,
        conversation_id=conversation_id,
        response_language=response_language,
    )
    return reply_t, acard, None, refused, out


def handle_tool_proposal(
    ctx: AssistantContext,
    proposal: ActionProposal,
    *,
    conversation_id: UUID | None = None,
    response_language: str = "en",
) -> tuple[str, dict[str, object] | None, bool, str]:
    """Validate and execute read-only or propose mutating visitor assistant actions."""
    reply_t, acard, _slot_picker, refused, out = propose_visitor_action(
        ctx,
        proposal,
        conversation_id=conversation_id,
        response_language=response_language,
    )
    return reply_t, acard, refused, out


def _mark_confirmation_terminal(
    visitor_id: UUID,
    conf_id: UUID,
    status: str,
    audit_event: str,
    *,
    company_id: UUID | None = None,
    detail: dict[str, object] | None = None,
) -> None:
    with visitor_context(visitor_id):
        row = db.session.scalar(
            select(AssistantActionConfirmation)
            .where(
                AssistantActionConfirmation.id == conf_id,
                AssistantActionConfirmation.visitor_id == visitor_id,
            )
            .with_for_update()
        )
        if row is not None and row.status == ActionConfirmationStatus.PENDING.value:
            row.status = status
            row.resolved_at = utcnow()
        _audit_action(
            audit_event,
            visitor_id=visitor_id,
            company_id=company_id,
            target_type="assistant_action_confirmation",
            target_id=conf_id,
            detail=detail,
        )
        db.session.commit()


def confirm_action(
    visitor: Visitor, raw_token: str | None, *, response_language: str = "en"
) -> tuple[dict[str, object], int]:
    """Atomically confirm and execute one pending visitor action confirmation."""
    if not raw_token or len(raw_token) > 256:
        return {"error": "Action confirmation not found."}, 404

    now = utcnow()
    visitor_id = visitor.id
    token_digest = hash_token(raw_token)

    with visitor_context(visitor_id):
        conf = db.session.scalar(
            select(AssistantActionConfirmation)
            .where(
                AssistantActionConfirmation.token_hash == token_digest,
                AssistantActionConfirmation.visitor_id == visitor_id,
            )
            .with_for_update()
        )
        if conf is None:
            return {"error": "Action confirmation not found."}, 404

        if conf.status == ActionConfirmationStatus.EXPIRED.value or (
            conf.status == ActionConfirmationStatus.PENDING.value and conf.expires_at <= now
        ):
            if conf.status == ActionConfirmationStatus.PENDING.value:
                conf.status = ActionConfirmationStatus.EXPIRED.value
                conf.resolved_at = now
                _audit_action(
                    "assistant.action_expired",
                    visitor_id=visitor_id,
                    company_id=conf.company_id,
                    target_type="assistant_action_confirmation",
                    target_id=conf.id,
                    detail={"action_name": conf.action_name},
                )
                db.session.commit()
            return {
                "error": "This confirmation has expired (15-minute limit). Ask the assistant again."
            }, 409

        if conf.status != ActionConfirmationStatus.PENDING.value:
            return {"error": "This action confirmation has already been used or cancelled."}, 409

        conf_id = conf.id
        action_name = conf.action_name
        company_id = conf.company_id
        target_appt_id = conf.appointment_id
        expected_hash = conf.target_state_hash
        payload = json.loads(conf.payload_json)

        company = db.session.get(Company, company_id)
        if not appointments.is_company_appointment_eligible(company):
            conf.status = ActionConfirmationStatus.EXPIRED.value
            conf.resolved_at = now
            _audit_action(
                "assistant.action_rejected",
                visitor_id=visitor_id,
                company_id=company_id,
                target_type="assistant_action_confirmation",
                target_id=conf_id,
                detail={"action_name": action_name, "reason": "company_ineligible"},
            )
            db.session.commit()
            return {"error": "That company is no longer active for visitor appointments."}, 409

        if action_name == "request_appointment":
            dept_id = parse_uuid(payload.get("department_id"))
            if dept_id is None:
                conf.status = ActionConfirmationStatus.EXPIRED.value
                conf.resolved_at = now
                db.session.commit()
                return {"error": "Invalid department target."}, 409
            current_hash = _request_state_hash(
                company.id, dept_id, payload["date"], payload["slot_time"]
            )
            if not secrets.compare_digest(expected_hash, current_hash):
                conf.status = ActionConfirmationStatus.EXPIRED.value
                conf.resolved_at = now
                _audit_action(
                    "assistant.action_rejected",
                    visitor_id=visitor_id,
                    company_id=company_id,
                    target_type="assistant_action_confirmation",
                    target_id=conf_id,
                    detail={"action_name": action_name, "reason": "state_mismatch"},
                )
                db.session.commit()
                return {"error": "Action parameters changed. Ask the assistant again."}, 409

            with tenant_context(company.id):
                dept, slot_info, pre_errors = appointments._validate_and_lock_slot(
                    company, dept_id, payload["date"], payload["slot_time"]
                )
                purpose_clean, purpose_err = appointments._clean_text(
                    payload.get("purpose"), 300, "Purpose of visit", required=True
                )
                if purpose_err:
                    pre_errors["purpose"] = purpose_err
                elif purpose_clean and len(purpose_clean) < 3:
                    pre_errors["purpose"] = (
                        "Enter at least 3 characters describing your visit purpose."
                    )
                if pre_errors or dept is None or slot_info is None:
                    first_err = next(iter(pre_errors.values()), "Could not create appointment.")
                    conf.status = ActionConfirmationStatus.EXPIRED.value
                    conf.resolved_at = now
                    _audit_action(
                        "assistant.action_rejected",
                        visitor_id=visitor_id,
                        company_id=company.id,
                        target_type="assistant_action_confirmation",
                        target_id=conf_id,
                        detail={"action_name": action_name, "reason": "validation_failed"},
                    )
                    db.session.commit()
                    return {"error": first_err}, 409

            conf.status = ActionConfirmationStatus.CONFIRMED.value
            conf.resolved_at = now
            appt, errors = appointments.create_appointment(
                visitor,
                company,
                department_id=dept_id,
                scheduled_date=payload["date"],
                slot_time=payload["slot_time"],
                purpose=payload["purpose"],
            )
            if errors or appt is None:
                db.session.rollback()
                first_err = next(iter(errors.values()), "Could not create appointment.")
                _mark_confirmation_terminal(
                    visitor_id,
                    conf_id,
                    ActionConfirmationStatus.EXPIRED.value,
                    "assistant.action_rejected",
                    company_id=company.id,
                    detail={"action_name": action_name, "reason": "validation_failed"},
                )
                return {"error": first_err}, 409

            conf_row = db.session.get(AssistantActionConfirmation, conf_id)
            if conf_row is not None:
                conf_row.result_appointment_id = appt.id
            _audit_action(
                "assistant.action_confirmed",
                visitor_id=visitor_id,
                company_id=company.id,
                target_type="appointment",
                target_id=appt.id,
                detail={
                    "confirmation_id": str(conf_id),
                    "action_name": action_name,
                    "reference": appt.reference,
                },
            )
            db.session.commit()
            msg = (
                f"അപ്പോയിന്റ്മെന്റ് അഭ്യർത്ഥന {appt.reference} സമർപ്പിച്ചു ({appt.status})."
                if response_language == "ml"
                else f"Appointment request {appt.reference} submitted ({appt.status})."
            )
            return {
                "status": "confirmed",
                "message": msg,
                "appointment": {
                    "reference": appt.reference,
                    "status": appt.status,
                    "detail_url": (
                        url_for("visitor.appointment_detail", appt_id=appt.id)
                        if has_request_context()
                        else f"/visitor/appointments/{appt.id}"
                    ),
                },
            }, 200

        with tenant_context(company.id):
            appt = db.session.scalar(
                select(Appointment)
                .where(
                    Appointment.id == target_appt_id,
                    Appointment.company_id == company.id,
                    Appointment.visitor_id == visitor_id,
                )
                .with_for_update()
            )
            if appt is None:
                conf.status = ActionConfirmationStatus.EXPIRED.value
                conf.resolved_at = now
                _audit_action(
                    "assistant.action_rejected",
                    visitor_id=visitor_id,
                    company_id=company.id,
                    target_type="assistant_action_confirmation",
                    target_id=conf_id,
                    detail={"action_name": action_name, "reason": "appointment_missing"},
                )
                db.session.commit()
                return {"error": "Appointment not found."}, 409

            current_hash = _appointment_state_hash(action_name, appt)
            if not secrets.compare_digest(expected_hash, current_hash):
                conf.status = ActionConfirmationStatus.EXPIRED.value
                conf.resolved_at = now
                _audit_action(
                    "assistant.action_rejected",
                    visitor_id=visitor_id,
                    company_id=company.id,
                    target_type="assistant_action_confirmation",
                    target_id=conf_id,
                    detail={"action_name": action_name, "reason": "state_changed"},
                )
                db.session.commit()
                return {
                    "error": "This appointment changed before confirmation. Ask the assistant again to review the latest status."
                }, 409

            if appointments._expire_if_due(appt, company, now_utc=now):
                conf.status = ActionConfirmationStatus.EXPIRED.value
                conf.resolved_at = now
                _audit_action(
                    "assistant.action_rejected",
                    visitor_id=visitor_id,
                    company_id=company.id,
                    target_type="assistant_action_confirmation",
                    target_id=conf_id,
                    detail={"action_name": action_name, "reason": "appointment_expired"},
                )
                db.session.commit()
                return {
                    "error": "This appointment request expired before you confirmed and can no longer be modified."
                }, 409

            if appt.status not in _ELIGIBLE_VISITOR_STATUSES or appointments._has_visit(
                company.id, appt.id
            ):
                conf.status = ActionConfirmationStatus.EXPIRED.value
                conf.resolved_at = now
                _audit_action(
                    "assistant.action_rejected",
                    visitor_id=visitor_id,
                    company_id=company.id,
                    target_type="assistant_action_confirmation",
                    target_id=conf_id,
                    detail={"action_name": action_name, "reason": "already_checked_in_or_ineligible"},
                )
                db.session.commit()
                return {"error": "Checked-in or inactive appointments cannot be modified."}, 409

            if action_name == "reschedule_appointment":
                dept_id = parse_uuid(payload.get("department_id")) or appt.department_id
                dept, slot_info, pre_errors = appointments._validate_and_lock_slot(
                    company,
                    dept_id,
                    payload["date"],
                    payload["slot_time"],
                    exclude_appointment_id=appt.id,
                )
                if pre_errors or dept is None or slot_info is None:
                    first_err = next(iter(pre_errors.values()), "Could not reschedule appointment.")
                    conf.status = ActionConfirmationStatus.EXPIRED.value
                    conf.resolved_at = now
                    _audit_action(
                        "assistant.action_rejected",
                        visitor_id=visitor_id,
                        company_id=company.id,
                        target_type="assistant_action_confirmation",
                        target_id=conf_id,
                        detail={"action_name": action_name, "reason": "validation_failed"},
                    )
                    db.session.commit()
                    return {"error": first_err}, 409

                conf.status = ActionConfirmationStatus.CONFIRMED.value
                conf.resolved_at = now
                errors = appointments.reschedule_by_visitor(
                    visitor,
                    appt,
                    company,
                    department_id=dept_id,
                    scheduled_date=payload["date"],
                    slot_time=payload["slot_time"],
                    commit_on_expiry=False,
                )
                if errors:
                    first_err = next(iter(errors.values()), "Could not reschedule appointment.")
                    expired_during_service = (
                        appt.status == AppointmentStatus.CANCELLED.value
                        and appt.decision_reason == "Cancelled (expired)"
                    )
                    if expired_during_service:
                        conf.status = ActionConfirmationStatus.EXPIRED.value
                        conf.resolved_at = utcnow()
                        _audit_action(
                            "assistant.action_rejected",
                            visitor_id=visitor_id,
                            company_id=company.id,
                            target_type="assistant_action_confirmation",
                            target_id=conf_id,
                            detail={"action_name": action_name, "reason": "appointment_expired"},
                        )
                        db.session.commit()
                    else:
                        db.session.rollback()
                        _mark_confirmation_terminal(
                            visitor_id,
                            conf_id,
                            ActionConfirmationStatus.EXPIRED.value,
                            "assistant.action_rejected",
                            company_id=company.id,
                            detail={"action_name": action_name, "reason": "validation_failed"},
                        )
                    return {"error": first_err}, 409
                msg = (
                    f"{appt.reference} അപ്പോയിന്റ്മെന്റ് അപ്ഡേറ്റ് ചെയ്തു ({appt.status})."
                    if response_language == "ml"
                    else f"Appointment {appt.reference} updated ({appt.status})."
                )

            else:  # cancel_appointment
                conf.status = ActionConfirmationStatus.CONFIRMED.value
                conf.resolved_at = now
                err = appointments.cancel_by_visitor(
                    visitor,
                    appt,
                    company,
                    commit_on_expiry=False,
                )
                if err:
                    expired_during_service = (
                        appt.status == AppointmentStatus.CANCELLED.value
                        and appt.decision_reason == "Cancelled (expired)"
                    )
                    if expired_during_service:
                        conf.status = ActionConfirmationStatus.EXPIRED.value
                        conf.resolved_at = utcnow()
                        _audit_action(
                            "assistant.action_rejected",
                            visitor_id=visitor_id,
                            company_id=company.id,
                            target_type="assistant_action_confirmation",
                            target_id=conf_id,
                            detail={"action_name": action_name, "reason": "appointment_expired"},
                        )
                        db.session.commit()
                    else:
                        db.session.rollback()
                        _mark_confirmation_terminal(
                            visitor_id,
                            conf_id,
                            ActionConfirmationStatus.EXPIRED.value,
                            "assistant.action_rejected",
                            company_id=company.id,
                            detail={"action_name": action_name, "reason": "cancel_failed"},
                        )
                    return {"error": err}, 409
                msg = (
                    f"{appt.reference} അപ്പോയിന്റ്മെന്റ് റദ്ദാക്കി."
                    if response_language == "ml"
                    else f"Appointment {appt.reference} cancelled."
                )

            conf_row = db.session.get(AssistantActionConfirmation, conf_id)
            if conf_row is not None:
                conf_row.result_appointment_id = appt.id
            _audit_action(
                "assistant.action_confirmed",
                visitor_id=visitor_id,
                company_id=company.id,
                target_type="appointment",
                target_id=appt.id,
                detail={
                    "confirmation_id": str(conf_id),
                    "action_name": action_name,
                    "reference": appt.reference,
                },
            )
            db.session.commit()
            return {
                "status": "confirmed",
                "message": msg,
                "appointment": {
                    "reference": appt.reference,
                    "status": appt.status,
                    "detail_url": (
                        url_for("visitor.appointment_detail", appt_id=appt.id)
                        if has_request_context()
                        else f"/visitor/appointments/{appt.id}"
                    ),
                },
            }, 200


def cancel_action(
    visitor: Visitor, raw_token: str | None, *, response_language: str = "en"
) -> tuple[dict[str, object], int]:
    """Cancel one pending visitor action confirmation without changing appointments."""
    if not raw_token or len(raw_token) > 256:
        return {"error": "Action confirmation not found."}, 404

    now = utcnow()
    token_digest = hash_token(raw_token)
    with visitor_context(visitor.id):
        conf = db.session.scalar(
            select(AssistantActionConfirmation)
            .where(
                AssistantActionConfirmation.token_hash == token_digest,
                AssistantActionConfirmation.visitor_id == visitor.id,
            )
            .with_for_update()
        )
        if conf is None:
            return {"error": "Action confirmation not found."}, 404
        if conf.status == ActionConfirmationStatus.EXPIRED.value or (
            conf.status == ActionConfirmationStatus.PENDING.value and conf.expires_at <= now
        ):
            if conf.status == ActionConfirmationStatus.PENDING.value:
                conf.status = ActionConfirmationStatus.EXPIRED.value
                conf.resolved_at = now
                _audit_action(
                    "assistant.action_expired",
                    visitor_id=visitor.id,
                    company_id=conf.company_id,
                    target_type="assistant_action_confirmation",
                    target_id=conf.id,
                    detail={"action_name": conf.action_name},
                )
                db.session.commit()
            return {"error": "This action confirmation has already expired."}, 409
        if conf.status != ActionConfirmationStatus.PENDING.value:
            return {"error": "This action confirmation has already been resolved."}, 409

        conf.status = ActionConfirmationStatus.CANCELLED.value
        conf.resolved_at = now
        _audit_action(
            "assistant.action_cancelled",
            visitor_id=visitor.id,
            company_id=conf.company_id,
            target_type="assistant_action_confirmation",
            target_id=conf.id,
            detail={"action_name": conf.action_name},
        )
        db.session.commit()
        cancel_msg = (
            "പ്രവർത്തനം റദ്ദാക്കി. നിങ്ങളുടെ അപ്പോയിന്റ്മെന്റുകളിൽ മാറ്റമൊന്നും വരുത്തിയിട്ടില്ല."
            if response_language == "ml"
            else "Action cancelled. No changes were made to your appointments."
        )
        return {
            "status": "cancelled",
            "message": cancel_msg,
        }, 200
