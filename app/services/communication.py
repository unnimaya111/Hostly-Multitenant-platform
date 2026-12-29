"""Stage 8 multi-role human communication & handover service with strict participant isolation."""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models.accounts import AccountStatus, PlatformManager, StaffRole, StaffUser, Visitor
from app.models.base import utcnow
from app.models.communication import (
    CommunicationChannel,
    CommunicationMessage,
    CommunicationThread,
    CommunicationThreadStatus,
)
from app.models.company import ApplicationStatus, Company, CompanyApplication, CompanyStatus
from app.security.tenancy import platform_context, staff_context, tenant_context, visitor_context
from app.services import audit
from app.services.directory import CONTROL_CHARS, parse_uuid
from app.services.timefmt import (
    DEFAULT_DISPLAY_TIMEZONE,
    format_datetime_12h,
    format_friendly_datetime,
)

MAX_BODY_CHARS = 2000
MAX_SUBJECT_CHARS = 160

STATUS_LABELS = {
    CommunicationThreadStatus.WAITING.value: "Waiting for reply",
    CommunicationThreadStatus.OPEN.value: "Connected",
    CommunicationThreadStatus.CLOSED.value: "Closed",
}


def _clean_line(raw: str | None, maximum: int) -> str:
    return " ".join(CONTROL_CHARS.sub(" ", raw or "").split())[:maximum]


def _clean_body(raw: str | None, maximum: int = MAX_BODY_CHARS) -> str:
    return CONTROL_CHARS.sub("", (raw or "").replace("\r\n", "\n")).strip()[:maximum]


def _active_approved_companies() -> list[Company]:
    companies = db.session.scalars(
        select(Company)
        .where(Company.status == CompanyStatus.ACTIVE.value)
        .order_by(Company.display_name.asc(), Company.id.asc())
    ).all()
    eligible: list[Company] = []
    for comp in companies:
        with tenant_context(comp.id):
            app_status = db.session.scalar(
                select(CompanyApplication.status).where(CompanyApplication.company_id == comp.id)
            )
        if app_status is None or app_status == ApplicationStatus.APPROVED.value:
            eligible.append(comp)
    return eligible


def companies_for_visitor(
    visitor: Visitor | None,
    *,
    context_company_id=None,
) -> list[Company]:
    """Companies the visitor may contact: companies with appointments/applications/threads,
    plus context_company_id (currently open company page). Falls back to all active approved
    companies only when the visitor has zero prior links and no open company context."""
    active = _active_approved_companies()
    active_by_id = {c.id: c for c in active}
    if visitor is None:
        return [active_by_id[context_company_id]] if context_company_id in active_by_id else []

    from app.models.appointments import Appointment
    from app.models.recruitment import JobApplication

    related_ids: set = set()
    with visitor_context(visitor.id):
        appt_cids = db.session.scalars(
            select(Appointment.company_id).where(Appointment.visitor_id == visitor.id)
        ).all()
        app_cids = db.session.scalars(
            select(JobApplication.company_id).where(JobApplication.visitor_id == visitor.id)
        ).all()
        thr_cids = db.session.scalars(
            select(CommunicationThread.company_id).where(CommunicationThread.visitor_id == visitor.id)
        ).all()
        related_ids.update(appt_cids)
        related_ids.update(app_cids)
        related_ids.update(thr_cids)
    if context_company_id is not None and context_company_id in active_by_id:
        related_ids.add(context_company_id)

    if related_ids:
        return [c for c in active if c.id in related_ids]
    return active


def resolve_contact_company(
    visitor: Visitor | None,
    requested_company_id=None,
    context_company_id=None,
) -> tuple[object | None, list[Company]]:
    """Server-authoritative company resolution for visitor human contact."""
    from flask import abort

    allowed = companies_for_visitor(visitor, context_company_id=context_company_id)
    allowed_ids = {c.id for c in allowed}
    cid = requested_company_id or context_company_id
    if cid is None and len(allowed) == 1:
        cid = allowed[0].id
    if cid is None:
        return None, allowed
    if cid not in allowed_ids:
        abort(403)
    return cid, allowed


def list_visitor_target_companies(visitor: Visitor | None = None, *, context_company_id=None) -> list[dict[str, str]]:
    """Return active approved companies a signed-in visitor may contact for human help."""
    rows = companies_for_visitor(visitor, context_company_id=context_company_id)
    return [{"id": str(c.id), "slug": c.slug, "name": c.display_name} for c in rows]


def list_platform_target_companies() -> list[dict[str, str]]:
    """Return companies Platform Manager may contact (active or onboarding)."""
    rows = db.session.scalars(
        select(Company)
        .where(Company.status.in_((CompanyStatus.ACTIVE.value, CompanyStatus.INACTIVE.value)))
        .order_by(Company.display_name.asc(), Company.id.asc())
    ).all()
    return [{"id": str(c.id), "slug": c.slug, "name": c.display_name, "status": c.status} for c in rows]


def _thread_status_label(thread: CommunicationThread) -> str:
    if thread.status == CommunicationThreadStatus.WAITING.value:
        if thread.channel_type == CommunicationChannel.VISITOR_RECEPTION.value:
            return "Waiting for reception"
        if thread.channel_type == CommunicationChannel.RECEPTION_ADMIN.value:
            return "Waiting for Company Admin" if thread.created_by_role == "receptionist" else "Waiting for Receptionist"
        return "Waiting for Platform Admin" if thread.created_by_role == "company_admin" else "Waiting for Company Admin"
    if thread.status == CommunicationThreadStatus.OPEN.value:
        if thread.channel_type == CommunicationChannel.VISITOR_RECEPTION.value:
            return "Connected with reception"
        return "Connected"
    return "Closed"


def _sender_display_label(msg: CommunicationMessage) -> str:
    return {
        "visitor": "Visitor",
        "receptionist": "Receptionist",
        "company_admin": "Company Admin",
        "platform_manager": "Platform Admin",
    }.get(msg.sender_role, "Participant")


def serialize_thread(
    thread: CommunicationThread,
    *,
    tz_name: str = DEFAULT_DISPLAY_TIMEZONE,
    company_name: str | None = None,
) -> dict:
    return {
        "id": str(thread.id),
        "company_id": str(thread.company_id),
        "company_name": company_name or (thread.company.display_name if thread.company else ""),
        "channel_type": thread.channel_type,
        "status": thread.status,
        "status_label": _thread_status_label(thread),
        "subject": thread.subject,
        "last_message_at": format_datetime_12h(thread.last_message_at, tz_name, include_tz=True),
        "messages": [
            {
                "id": str(m.id),
                "sender_role": m.sender_role,
                "sender_label": _sender_display_label(m),
                "body": m.body,
                "created_at": format_datetime_12h(m.created_at, tz_name, include_tz=True),
            }
            for m in thread.messages
        ],
    }


def _staff_allowed_channels(staff_user: StaffUser | None) -> tuple[str, ...]:
    if staff_user is None or staff_user.status != AccountStatus.ACTIVE.value:
        return ()
    if staff_user.role == StaffRole.RECEPTIONIST.value:
        return (
            CommunicationChannel.VISITOR_RECEPTION.value,
            CommunicationChannel.RECEPTION_ADMIN.value,
        )
    if staff_user.role == StaffRole.COMPANY_ADMIN.value:
        return (
            CommunicationChannel.RECEPTION_ADMIN.value,
            CommunicationChannel.COMPANY_PLATFORM.value,
        )
    return ()


def _verify_staff_channel(staff_user: StaffUser, channel_type: str) -> None:
    if channel_type not in _staff_allowed_channels(staff_user):
        raise PermissionError("You are not authorised to access this communication channel.")


# ---- Visitor <-> Receptionist ----

def start_visitor_reception_thread(
    visitor: Visitor,
    company: Company,
    *,
    message_text: str | None,
    subject: str | None = None,
    assistant_conversation_id=None,
) -> tuple[CommunicationThread | None, str | None]:
    if visitor is None or visitor.status != AccountStatus.ACTIVE.value:
        return None, "An active signed-in visitor account is required."
    if company is None or company.status != CompanyStatus.ACTIVE.value:
        return None, "Select an active approved company to contact reception."

    with tenant_context(company.id):
        app_status = db.session.scalar(
            select(CompanyApplication.status).where(CompanyApplication.company_id == company.id)
        )
    if app_status is not None and app_status != ApplicationStatus.APPROVED.value:
        return None, "This company is not currently accepting visitor messages."

    body = _clean_body(message_text)
    if not body:
        return None, "Enter a message to send to reception."
    clean_subject = _clean_line(subject, MAX_SUBJECT_CHARS) or f"Reception help · {company.display_name}"
    now = utcnow()
    conv_uuid = parse_uuid(assistant_conversation_id) if assistant_conversation_id else None

    with visitor_context(visitor.id):
        existing = db.session.scalar(
            select(CommunicationThread)
            .where(
                CommunicationThread.company_id == company.id,
                CommunicationThread.visitor_id == visitor.id,
                CommunicationThread.channel_type == CommunicationChannel.VISITOR_RECEPTION.value,
                CommunicationThread.status != CommunicationThreadStatus.CLOSED.value,
            )
            .order_by(CommunicationThread.last_message_at.desc())
            .limit(1)
        )
        if existing is None:
            thread = CommunicationThread(
                company_id=company.id,
                channel_type=CommunicationChannel.VISITOR_RECEPTION.value,
                visitor_id=visitor.id,
                created_by_role="visitor",
                status=CommunicationThreadStatus.WAITING.value,
                subject=clean_subject,
                assistant_conversation_id=conv_uuid,
                last_message_at=now,
            )
            db.session.add(thread)
            db.session.flush()
            event_name = "communication.thread_started"
        else:
            thread = existing
            thread.last_message_at = now
            event_name = "communication.message_sent"

        db.session.add(
            CommunicationMessage(
                company_id=company.id,
                thread_id=thread.id,
                sender_role="visitor",
                sender_visitor_id=visitor.id,
                body=body,
                created_at=now,
            )
        )
        tid = thread.id
        audit.record(
            event_name,
            actor_audience="visitor",
            actor_id=visitor.id,
            company_id=company.id,
            target_type="communication_thread",
            target_id=tid,
            detail={"channel_type": thread.channel_type, "status": thread.status},
        )
        db.session.commit()
    return get_visitor_thread(visitor.id, tid), None


def list_visitor_threads(visitor_id) -> list[CommunicationThread]:
    with visitor_context(visitor_id):
        return list(
            db.session.scalars(
                select(CommunicationThread)
                .options(
                    joinedload(CommunicationThread.company),
                    joinedload(CommunicationThread.messages),
                )
                .where(
                    CommunicationThread.visitor_id == visitor_id,
                    CommunicationThread.channel_type == CommunicationChannel.VISITOR_RECEPTION.value,
                )
                .order_by(CommunicationThread.last_message_at.desc())
            )
            .unique()
            .all()
        )


def get_visitor_thread(visitor_id, thread_id) -> CommunicationThread | None:
    tid = parse_uuid(thread_id) if not hasattr(thread_id, "hex") else thread_id
    if tid is None:
        return None
    with visitor_context(visitor_id):
        return db.session.scalars(
            select(CommunicationThread)
            .options(
                joinedload(CommunicationThread.company),
                joinedload(CommunicationThread.messages),
            )
            .where(
                CommunicationThread.id == tid,
                CommunicationThread.visitor_id == visitor_id,
                CommunicationThread.channel_type == CommunicationChannel.VISITOR_RECEPTION.value,
            )
        ).unique().one_or_none()


def reply_as_visitor(visitor: Visitor, thread_id, raw_body: str | None) -> tuple[CommunicationThread | None, str | None]:
    if visitor is None or visitor.status != AccountStatus.ACTIVE.value:
        return None, "An active signed-in visitor account is required."
    thread = get_visitor_thread(visitor.id, thread_id)
    if thread is None:
        return None, "Conversation not found."
    if thread.status == CommunicationThreadStatus.CLOSED.value:
        return None, "This conversation is closed. Start a new request to contact reception."
    body = _clean_body(raw_body)
    if not body:
        return None, "Enter a message before sending."
    now = utcnow()
    with visitor_context(visitor.id):
        db.session.add(
            CommunicationMessage(
                company_id=thread.company_id,
                thread_id=thread.id,
                sender_role="visitor",
                sender_visitor_id=visitor.id,
                body=body,
                created_at=now,
            )
        )
        thread.last_message_at = now
        tid = thread.id
        audit.record(
            "communication.message_sent",
            actor_audience="visitor",
            actor_id=visitor.id,
            company_id=thread.company_id,
            target_type="communication_thread",
            target_id=tid,
            detail={"channel_type": thread.channel_type},
        )
        db.session.commit()
    return get_visitor_thread(visitor.id, tid), None


# ---- Staff (Receptionist <-> Visitor & Receptionist <-> Company Admin & Company Admin <-> Platform) ----

def list_staff_threads(
    company: Company,
    staff_user: StaffUser,
    *,
    channel_type: str | None = None,
) -> list[CommunicationThread]:
    if company is None or staff_user is None or staff_user.company_id != company.id:
        return []
    allowed = _staff_allowed_channels(staff_user)
    if not allowed:
        return []
    if channel_type is not None and channel_type not in allowed:
        return []
    channels = (channel_type,) if channel_type is not None else allowed
    with staff_context(company.id, staff_user.id):
        return list(
            db.session.scalars(
                select(CommunicationThread)
                .options(
                    joinedload(CommunicationThread.visitor),
                    joinedload(CommunicationThread.messages),
                )
                .where(
                    CommunicationThread.company_id == company.id,
                    CommunicationThread.channel_type.in_(channels),
                )
                .order_by(CommunicationThread.last_message_at.desc())
            )
            .unique()
            .all()
        )


def get_staff_thread(company: Company, staff_user: StaffUser, thread_id) -> CommunicationThread | None:
    if company is None or staff_user is None or staff_user.company_id != company.id:
        return None
    tid = parse_uuid(thread_id) if not hasattr(thread_id, "hex") else thread_id
    if tid is None:
        return None
    allowed = _staff_allowed_channels(staff_user)
    if not allowed:
        return None
    with staff_context(company.id, staff_user.id):
        thread = db.session.scalars(
            select(CommunicationThread)
            .options(
                joinedload(CommunicationThread.visitor),
                joinedload(CommunicationThread.messages),
            )
            .where(
                CommunicationThread.id == tid,
                CommunicationThread.company_id == company.id,
            )
        ).unique().one_or_none()
    if thread is None or thread.channel_type not in allowed:
        return None
    return thread


def start_staff_thread(
    company: Company,
    staff_user: StaffUser,
    *,
    channel_type: str,
    message_text: str | None,
    subject: str | None = None,
) -> tuple[CommunicationThread | None, str | None]:
    if (
        company is None
        or staff_user is None
        or staff_user.company_id != company.id
        or staff_user.status != AccountStatus.ACTIVE.value
    ):
        return None, "Authorised company account required."
    try:
        _verify_staff_channel(staff_user, channel_type)
    except PermissionError as exc:
        return None, str(exc)

    if channel_type == CommunicationChannel.VISITOR_RECEPTION.value:
        return None, "Visitors start visitor support conversations from their chat panel or portal."

    body = _clean_body(message_text)
    if not body:
        return None, "Enter a message before sending."

    default_subj = (
        f"Reception ↔ Admin · {company.display_name}"
        if channel_type == CommunicationChannel.RECEPTION_ADMIN.value
        else f"Company ↔ Platform Support · {company.display_name}"
    )
    clean_subject = _clean_line(subject, MAX_SUBJECT_CHARS) or default_subj
    now = utcnow()
    with staff_context(company.id, staff_user.id):
        thread = db.session.scalar(
            select(CommunicationThread)
            .where(
                CommunicationThread.company_id == company.id,
                CommunicationThread.channel_type == channel_type,
                CommunicationThread.status != CommunicationThreadStatus.CLOSED.value,
            )
            .order_by(CommunicationThread.last_message_at.desc())
            .limit(1)
        )
        if thread is None:
            thread = CommunicationThread(
                company_id=company.id,
                channel_type=channel_type,
                visitor_id=None,
                created_by_role=staff_user.role,
                status=CommunicationThreadStatus.WAITING.value,
                subject=clean_subject,
                last_message_at=now,
            )
            db.session.add(thread)
            db.session.flush()
            event_name = "communication.thread_started"
        else:
            if thread.created_by_role != staff_user.role:
                thread.status = CommunicationThreadStatus.OPEN.value
            thread.last_message_at = now
            event_name = "communication.message_sent"

        db.session.add(
            CommunicationMessage(
                company_id=company.id,
                thread_id=thread.id,
                sender_role=staff_user.role,
                sender_staff_user_id=staff_user.id,
                body=body,
                created_at=now,
            )
        )
        tid = thread.id
        audit.record(
            event_name,
            actor_audience="staff",
            actor_id=staff_user.id,
            company_id=company.id,
            target_type="communication_thread",
            target_id=tid,
            detail={"channel_type": channel_type, "status": thread.status},
        )
        db.session.commit()
    return get_staff_thread(company, staff_user, tid), None


def reply_as_staff(
    company: Company,
    staff_user: StaffUser,
    thread_id,
    raw_body: str | None,
) -> tuple[CommunicationThread | None, str | None]:
    thread = get_staff_thread(company, staff_user, thread_id)
    if thread is None:
        return None, "Conversation not found or not accessible for your role."
    if thread.status == CommunicationThreadStatus.CLOSED.value:
        return None, "This conversation is closed."
    body = _clean_body(raw_body)
    if not body:
        return None, "Enter a message before sending."
    now = utcnow()
    with staff_context(company.id, staff_user.id):
        db.session.add(
            CommunicationMessage(
                company_id=company.id,
                thread_id=thread.id,
                sender_role=staff_user.role,
                sender_staff_user_id=staff_user.id,
                body=body,
                created_at=now,
            )
        )
        if (
            (thread.status == CommunicationThreadStatus.WAITING.value and thread.created_by_role != staff_user.role)
            or (
                thread.channel_type == CommunicationChannel.VISITOR_RECEPTION.value
                and staff_user.role == StaffRole.RECEPTIONIST.value
            )
        ):
            thread.status = CommunicationThreadStatus.OPEN.value
        thread.last_message_at = now
        tid = thread.id
        audit.record(
            "communication.message_sent",
            actor_audience="staff",
            actor_id=staff_user.id,
            company_id=company.id,
            target_type="communication_thread",
            target_id=tid,
            detail={"channel_type": thread.channel_type, "status": thread.status},
        )
        db.session.commit()
    return get_staff_thread(company, staff_user, tid), None


def close_staff_thread(company: Company, staff_user: StaffUser, thread_id) -> tuple[bool, str | None]:
    thread = get_staff_thread(company, staff_user, thread_id)
    if thread is None:
        return False, "Conversation not found."
    with staff_context(company.id, staff_user.id):
        thread.status = CommunicationThreadStatus.CLOSED.value
        thread.last_message_at = utcnow()
        audit.record(
            "communication.thread_closed",
            actor_audience="staff",
            actor_id=staff_user.id,
            company_id=company.id,
            target_type="communication_thread",
            target_id=thread.id,
            detail={"channel_type": thread.channel_type},
        )
        db.session.commit()
    return True, None


# ---- Platform Admin <-> Company Admin (ONLY company_platform channel) ----

def list_platform_threads(manager: PlatformManager) -> list[CommunicationThread]:
    if manager is None or manager.status != AccountStatus.ACTIVE.value:
        return []
    with platform_context(manager.id):
        return list(
            db.session.scalars(
                select(CommunicationThread)
                .options(
                    joinedload(CommunicationThread.company),
                    joinedload(CommunicationThread.messages),
                )
                .where(CommunicationThread.channel_type == CommunicationChannel.COMPANY_PLATFORM.value)
                .order_by(CommunicationThread.last_message_at.desc())
            )
            .unique()
            .all()
        )


def get_platform_thread(manager: PlatformManager, thread_id) -> CommunicationThread | None:
    if manager is None or manager.status != AccountStatus.ACTIVE.value:
        return None
    tid = parse_uuid(thread_id) if not hasattr(thread_id, "hex") else thread_id
    if tid is None:
        return None
    with platform_context(manager.id):
        return db.session.scalars(
            select(CommunicationThread)
            .options(
                joinedload(CommunicationThread.company),
                joinedload(CommunicationThread.messages),
            )
            .where(
                CommunicationThread.id == tid,
                CommunicationThread.channel_type == CommunicationChannel.COMPANY_PLATFORM.value,
            )
        ).unique().one_or_none()


def start_platform_thread(
    manager: PlatformManager,
    company: Company,
    *,
    message_text: str | None,
    subject: str | None = None,
) -> tuple[CommunicationThread | None, str | None]:
    if manager is None or manager.status != AccountStatus.ACTIVE.value:
        return None, "Active Platform Manager account required."
    if company is None or company.status not in (CompanyStatus.ACTIVE.value, CompanyStatus.INACTIVE.value):
        return None, "Choose an active or onboarding company."
    body = _clean_body(message_text)
    if not body:
        return None, "Enter a message before sending."
    clean_subject = _clean_line(subject, MAX_SUBJECT_CHARS) or f"Platform ↔ {company.display_name}"
    now = utcnow()
    with platform_context(manager.id):
        thread = db.session.scalar(
            select(CommunicationThread)
            .where(
                CommunicationThread.company_id == company.id,
                CommunicationThread.channel_type == CommunicationChannel.COMPANY_PLATFORM.value,
                CommunicationThread.status != CommunicationThreadStatus.CLOSED.value,
            )
            .order_by(CommunicationThread.last_message_at.desc())
            .limit(1)
        )
        if thread is None:
            thread = CommunicationThread(
                company_id=company.id,
                channel_type=CommunicationChannel.COMPANY_PLATFORM.value,
                visitor_id=None,
                created_by_role="platform_manager",
                status=CommunicationThreadStatus.WAITING.value,
                subject=clean_subject,
                last_message_at=now,
            )
            db.session.add(thread)
            db.session.flush()
            event_name = "communication.thread_started"
        else:
            if thread.created_by_role != "platform_manager":
                thread.status = CommunicationThreadStatus.OPEN.value
            thread.last_message_at = now
            event_name = "communication.message_sent"

        db.session.add(
            CommunicationMessage(
                company_id=company.id,
                thread_id=thread.id,
                sender_role="platform_manager",
                sender_platform_manager_id=manager.id,
                body=body,
                created_at=now,
            )
        )
        tid = thread.id
        audit.record(
            event_name,
            actor_audience="platform",
            actor_id=manager.id,
            company_id=company.id,
            target_type="communication_thread",
            target_id=tid,
            detail={"channel_type": CommunicationChannel.COMPANY_PLATFORM.value},
        )
        db.session.commit()
    return get_platform_thread(manager, tid), None


def reply_as_platform(
    manager: PlatformManager,
    thread_id,
    raw_body: str | None,
) -> tuple[CommunicationThread | None, str | None]:
    thread = get_platform_thread(manager, thread_id)
    if thread is None:
        return None, "Conversation not found."
    if thread.status == CommunicationThreadStatus.CLOSED.value:
        return None, "This conversation is closed."
    body = _clean_body(raw_body)
    if not body:
        return None, "Enter a message before sending."
    now = utcnow()
    with platform_context(manager.id):
        db.session.add(
            CommunicationMessage(
                company_id=thread.company_id,
                thread_id=thread.id,
                sender_role="platform_manager",
                sender_platform_manager_id=manager.id,
                body=body,
                created_at=now,
            )
        )
        if thread.status == CommunicationThreadStatus.WAITING.value and thread.created_by_role != "platform_manager":
            thread.status = CommunicationThreadStatus.OPEN.value
        thread.last_message_at = now
        tid = thread.id
        audit.record(
            "communication.message_sent",
            actor_audience="platform",
            actor_id=manager.id,
            company_id=thread.company_id,
            target_type="communication_thread",
            target_id=tid,
            detail={"channel_type": CommunicationChannel.COMPANY_PLATFORM.value},
        )
        db.session.commit()
    return get_platform_thread(manager, tid), None


# ---- Unified Assistant Conversations tab & live unread helpers ----


def is_thread_unread(
    thread: CommunicationThread,
    *,
    viewer_role: str,
    seen_map: dict | None = None,
) -> bool:
    """Return True when the latest message came from another party and has not been opened since."""
    if thread.status == CommunicationThreadStatus.CLOSED.value:
        return False
    msgs = getattr(thread, "messages", None) or []
    if not msgs:
        return thread.status == CommunicationThreadStatus.WAITING.value and thread.created_by_role != viewer_role
    last_msg = msgs[-1]
    if last_msg.sender_role == viewer_role:
        return False
    if isinstance(seen_map, dict):
        seen_raw = seen_map.get(f"{viewer_role}:{thread.id}") if viewer_role else seen_map.get(str(thread.id))
        if isinstance(seen_raw, str) and seen_raw:
            try:
                seen_dt = datetime.fromisoformat(seen_raw)
                if thread.last_message_at and thread.last_message_at <= seen_dt:
                    return False
            except ValueError:
                pass
    return True


def mark_thread_seen_in_map(
    seen_map: dict | None,
    thread: CommunicationThread | None,
    *,
    viewer_role: str | None = None,
) -> dict:
    updated = dict(seen_map) if isinstance(seen_map, dict) else {}
    if thread is not None and thread.last_message_at is not None:
        key = f"{viewer_role}:{thread.id}" if viewer_role else str(thread.id)
        updated[key] = thread.last_message_at.isoformat()
        if len(updated) > 60:
            oldest_keys = list(updated.keys())[:-40]
            for k in oldest_keys:
                updated.pop(k, None)
    return updated


def _channel_label(channel_type: str, viewer_role: str) -> str:
    if channel_type == CommunicationChannel.VISITOR_RECEPTION.value:
        return "Visitor <-> Receptionist" if viewer_role == "receptionist" else "Receptionist"
    if channel_type == CommunicationChannel.RECEPTION_ADMIN.value:
        return "Receptionist <-> Company Admin"
    return "Company Admin <-> Platform Admin"


def _serialize_feed_thread(
    thread: CommunicationThread,
    *,
    viewer_role: str,
    tz_name: str,
    seen_map: dict | None,
    detail_url: str,
    reply_url: str,
    close_url: str | None,
    history_url: str,
    allow_reply: bool = True,
) -> dict:
    msgs = getattr(thread, "messages", None) or []
    last_msg = msgs[-1] if msgs else None
    comp_name = thread.company.display_name if thread.company else ""
    comp_slug = thread.company.slug if thread.company else ""
    if viewer_role == "visitor":
        title = f"Receptionist · {comp_name}" if comp_name else "Receptionist"
        subtitle = thread.subject
    elif thread.channel_type == CommunicationChannel.VISITOR_RECEPTION.value:
        vname = thread.visitor.full_name if thread.visitor else "Visitor"
        title = f"Visitor · {vname}"
        subtitle = (thread.visitor.email if thread.visitor else None) or thread.subject
    elif thread.channel_type == CommunicationChannel.RECEPTION_ADMIN.value:
        if viewer_role == StaffRole.RECEPTIONIST.value:
            title = f"Company Admin · {comp_name}" if comp_name else "Company Admin"
        else:
            title = f"Receptionist · {comp_name}" if comp_name else "Receptionist"
        subtitle = _channel_label(thread.channel_type, viewer_role)
    elif viewer_role == "platform_manager":
        title = f"Company Admin · {comp_name}" if comp_name else "Company Admin"
        subtitle = thread.subject
    else:
        title = "Platform Admin"
        subtitle = _channel_label(thread.channel_type, viewer_role)

    return {
        "id": str(thread.id),
        "channel_type": thread.channel_type,
        "channel_label": _channel_label(thread.channel_type, viewer_role),
        "title": title,
        "subtitle": subtitle,
        "company_name": comp_name,
        "company_slug": comp_slug,
        "status": thread.status,
        "status_label": _thread_status_label(thread),
        "unread": is_thread_unread(thread, viewer_role=viewer_role, seen_map=seen_map),
        "last_message_at": format_friendly_datetime(thread.last_message_at, tz_name, include_tz=False),
        "preview": (last_msg.body[:90] + ("…" if len(last_msg.body) > 90 else "")) if last_msg else "",
        "detail_url": detail_url,
        "reply_url": reply_url if allow_reply and thread.status != CommunicationThreadStatus.CLOSED.value else "",
        "close_url": close_url if close_url and thread.status != CommunicationThreadStatus.CLOSED.value else "",
        "history_url": history_url,
        "messages": [
            {
                "id": str(m.id),
                "sender_role": m.sender_role,
                "sender_label": _sender_display_label(m),
                "is_me": m.sender_role == viewer_role,
                "body": m.body,
                "created_at": format_friendly_datetime(m.created_at, tz_name, include_tz=True),
            }
            for m in msgs
        ],
    }


def build_conversations_feed(
    viewer_role: str,
    *,
    visitor: Visitor | None = None,
    staff_user: StaffUser | None = None,
    company: Company | None = None,
    platform_manager: PlatformManager | None = None,
    seen_map: dict | None = None,
) -> dict:
    """Return allowed human conversations, unread count, and compose channels for the caller."""
    from flask import has_request_context, url_for

    threads_out: list[dict] = []
    channels_out: list[dict] = []
    companies_out: list[dict] = []

    if viewer_role == "visitor" and visitor is not None:
        rows = list_visitor_threads(visitor.id)
        companies_out = list_visitor_target_companies(visitor)
        start_u = url_for("visitor.messages_start") if has_request_context() else "/visitor/messages/start"
        channels_out.append(
            {
                "key": CommunicationChannel.VISITOR_RECEPTION.value,
                "label": "Receptionist",
                "can_start": True,
                "start_url": start_u,
                "needs_company": True,
                "history_url": "",
            }
        )
        for t in rows:
            tz = (t.company.timezone if t.company else None) or DEFAULT_DISPLAY_TIMEZONE
            threads_out.append(
                _serialize_feed_thread(
                    t,
                    viewer_role="visitor",
                    tz_name=tz,
                    seen_map=seen_map,
                    detail_url=url_for("visitor.messages_thread", thread_id=t.id) if has_request_context() else f"/visitor/messages/{t.id}",
                    reply_url=url_for("visitor.messages_reply", thread_id=t.id) if has_request_context() else f"/visitor/messages/{t.id}/reply",
                    close_url=None,
                    history_url="",
                )
            )
    elif viewer_role in (StaffRole.RECEPTIONIST.value, StaffRole.COMPANY_ADMIN.value) and staff_user is not None and company is not None:
        tz = company.timezone or DEFAULT_DISPLAY_TIMEZONE
        start_u = url_for("company.messages_start", slug=company.slug) if has_request_context() else f"/c/{company.slug}/app/messages/start"
        if viewer_role == StaffRole.RECEPTIONIST.value:
            channels_out = [
                {
                    "key": CommunicationChannel.VISITOR_RECEPTION.value,
                    "label": "Visitor handover queue",
                    "can_start": False,
                    "start_url": "",
                    "needs_company": False,
                    "history_url": url_for("company.reception_chats", slug=company.slug, channel="visitor_reception") if has_request_context() else f"/c/{company.slug}/app/reception/chats?channel=visitor_reception",
                },
                {
                    "key": CommunicationChannel.RECEPTION_ADMIN.value,
                    "label": "Company Admin",
                    "can_start": True,
                    "start_url": start_u,
                    "needs_company": False,
                    "history_url": url_for("company.reception_chats", slug=company.slug, channel="reception_admin") if has_request_context() else f"/c/{company.slug}/app/reception/chats?channel=reception_admin",
                },
            ]
        else:
            channels_out = [
                {
                    "key": CommunicationChannel.RECEPTION_ADMIN.value,
                    "label": "Receptionists",
                    "can_start": True,
                    "start_url": start_u,
                    "needs_company": False,
                    "history_url": url_for("company.admin_chats", slug=company.slug, channel="reception_admin") if has_request_context() else f"/c/{company.slug}/app/chats?channel=reception_admin",
                },
                {
                    "key": CommunicationChannel.COMPANY_PLATFORM.value,
                    "label": "Platform Admin",
                    "can_start": True,
                    "start_url": start_u,
                    "needs_company": False,
                    "history_url": url_for("company.admin_chats", slug=company.slug, channel="company_platform") if has_request_context() else f"/c/{company.slug}/app/chats?channel=company_platform",
                },
            ]
        rows = list_staff_threads(company, staff_user)
        for t in rows:
            hist = (
                url_for("company.reception_chats", slug=company.slug, channel=t.channel_type, thread=t.id)
                if viewer_role == StaffRole.RECEPTIONIST.value
                else url_for("company.admin_chats", slug=company.slug, channel=t.channel_type, thread=t.id)
            ) if has_request_context() else ""
            threads_out.append(
                _serialize_feed_thread(
                    t,
                    viewer_role=viewer_role,
                    tz_name=tz,
                    seen_map=seen_map,
                    detail_url=url_for("company.messages_thread", slug=company.slug, thread_id=t.id) if has_request_context() else f"/c/{company.slug}/app/messages/{t.id}",
                    reply_url=url_for("company.messages_reply", slug=company.slug, thread_id=t.id) if has_request_context() else f"/c/{company.slug}/app/messages/{t.id}/reply",
                    close_url=url_for("company.messages_close", slug=company.slug, thread_id=t.id) if has_request_context() else f"/c/{company.slug}/app/messages/{t.id}/close",
                    history_url=hist,
                )
            )
    elif viewer_role == "platform_manager" and platform_manager is not None:
        rows = list_platform_threads(platform_manager)
        companies_out = list_platform_target_companies()
        start_u = url_for("platform.messages_start") if has_request_context() else "/platform/messages/start"
        hist_base = url_for("platform.chats") if has_request_context() else "/platform/chats"
        channels_out.append(
            {
                "key": CommunicationChannel.COMPANY_PLATFORM.value,
                "label": "Company Admin",
                "can_start": True,
                "start_url": start_u,
                "needs_company": True,
                "history_url": hist_base,
            }
        )
        for t in rows:
            tz = (t.company.timezone if t.company else None) or DEFAULT_DISPLAY_TIMEZONE
            threads_out.append(
                _serialize_feed_thread(
                    t,
                    viewer_role="platform_manager",
                    tz_name=tz,
                    seen_map=seen_map,
                    detail_url=url_for("platform.messages_thread", thread_id=t.id) if has_request_context() else f"/platform/messages/{t.id}",
                    reply_url=url_for("platform.messages_reply", thread_id=t.id) if has_request_context() else f"/platform/messages/{t.id}/reply",
                    close_url=None,
                    history_url=url_for("platform.chats", thread=t.id) if has_request_context() else f"/platform/chats?thread={t.id}",
                )
            )

    unread_count = sum(1 for item in threads_out if item["unread"])
    return {
        "viewer_role": viewer_role,
        "unread_count": unread_count,
        "channels": channels_out,
        "threads": threads_out,
        "companies": companies_out,
    }


def count_unread_for_actor(
    viewer_role: str,
    *,
    visitor: Visitor | None = None,
    staff_user: StaffUser | None = None,
    company: Company | None = None,
    platform_manager: PlatformManager | None = None,
    seen_map: dict | None = None,
) -> int:
    feed = build_conversations_feed(
        viewer_role,
        visitor=visitor,
        staff_user=staff_user,
        company=company,
        platform_manager=platform_manager,
        seen_map=seen_map,
    )
    return int(feed.get("unread_count") or 0)
