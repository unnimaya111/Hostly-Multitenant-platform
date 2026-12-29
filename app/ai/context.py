"""Strict server-side assistant context resolver and signed conversation token binding."""
from dataclasses import dataclass

from flask import abort, current_app, g, has_request_context, session, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.exc import SQLAlchemyError

from app.models.accounts import PlatformManager, StaffRole, StaffUser, Visitor
from app.models.assistant import AssistantScope, KnowledgeVisibility
from app.models.company import Company, CompanyStatus
from app.security.permissions import get_platform_manager, get_staff_user, get_visitor
from app.security.tenancy import resolve_company
from app.services import appointments

CONVERSATION_TOKEN_SALT = "hostly-assistant-conversation"
CONVERSATION_TOKEN_MAX_AGE_SECONDS = 90 * 24 * 3600


@dataclass(frozen=True)
class AssistantContext:
    scope: str
    role: str
    role_label: str
    audience_key: str
    company_id: object | None
    company_slug: str | None
    company_name: str | None
    visitor_id: object | None
    staff_user_id: object | None
    platform_manager_id: object | None
    can_manage_recruitment: bool
    allowed_visibilities: tuple[str, ...]
    persist_history: bool
    retention_days: int
    context_tag: str
    can_access: tuple[str, ...]
    cannot_access: tuple[str, ...]
    quick_prompts: tuple[str, ...]
    endpoint: str
    greeting: str
    human_options: tuple[dict[str, str], ...] = ()
    conversations_feed_url: str = ""
    unread_url: str = ""
    unread_messages_count: int = 0
    contact_companies: tuple[dict[str, str], ...] = ()
    selected_company: dict[str, str] | None = None


def _serializer() -> URLSafeTimedSerializer:
    secret = current_app.config.get("SECRET_KEY") or "dev-only-not-for-production"
    return URLSafeTimedSerializer(secret_key=secret, salt=CONVERSATION_TOKEN_SALT)


def sign_conversation_token(
    ctx: AssistantContext,
    conversation_id,
    *,
    response_language: str | None = None,
) -> str:
    owner = str(ctx.visitor_id or ctx.staff_user_id or ctx.platform_manager_id or "")
    payload = {
        "cid": str(conversation_id),
        "scope": ctx.scope,
        "owner": owner,
        "company": str(ctx.company_id) if ctx.company_id else "",
    }
    if response_language in ("en", "ml"):
        payload["lang"] = response_language
    return _serializer().dumps(payload)


def extract_conversation_token_meta(
    ctx: AssistantContext, token: str | None
) -> tuple[str | None, str | None]:
    """Validate token signature/scope/owner/company and return (cid, prior_response_language)."""
    if not token:
        return None, None
    try:
        data = _serializer().loads(token, max_age=CONVERSATION_TOKEN_MAX_AGE_SECONDS)
    except (BadSignature, SignatureExpired) as exc:
        raise ValueError("Invalid or expired conversation token.") from exc

    owner = str(ctx.visitor_id or ctx.staff_user_id or ctx.platform_manager_id or "")
    company = str(ctx.company_id) if ctx.company_id else ""
    if (
        not isinstance(data, dict)
        or data.get("scope") != ctx.scope
        or data.get("owner") != owner
        or data.get("company") != company
        or not data.get("cid")
    ):
        raise ValueError("Conversation token does not match the verified session context.")
    lang = data.get("lang") if data.get("lang") in ("en", "ml") else None
    return str(data["cid"]), lang


def verify_conversation_token(ctx: AssistantContext, token: str | None) -> str | None:
    """Validate signature, expiry, scope, owner, and company binding. Raises ValueError on tamper."""
    cid, _lang = extract_conversation_token_meta(ctx, token)
    return cid


def _resolve_active_public_company(slug: str | None) -> Company:
    if not slug:
        abort(404)
    company = resolve_company(slug)
    if company.status != CompanyStatus.ACTIVE.value or not appointments.is_company_appointment_eligible(
        company
    ):
        abort(404)
    return company


def resolve_assistant_context(
    expected_scope: str,
    *,
    company_slug: str | None = None,
) -> AssistantContext:
    """Resolve the assistant context strictly from verified server session and route scope."""
    if expected_scope == AssistantScope.PUBLIC_SITE.value:
        return AssistantContext(
            scope=AssistantScope.PUBLIC_SITE.value,
            role="public",
            role_label="Public visitor",
            audience_key="public",
            company_id=None,
            company_slug=None,
            company_name=None,
            visitor_id=None,
            staff_user_id=None,
            platform_manager_id=None,
            can_manage_recruitment=False,
            allowed_visibilities=(),
            persist_history=False,
            retention_days=0,
            context_tag="Public · Hostly guide",
            can_access=("Hostly product guide", "Public website pages"),
            cannot_access=("Any company records", "Any personal data or CVs"),
            quick_prompts=(
                "What does Hostly do?",
                "How do I register my company?",
                "Are there open jobs?",
            ),
            endpoint=url_for("public.assistant_message"),
            unread_url=url_for("public.assistant_unread"),
            greeting="Hi, I'm the Hostly AI Assistant. I can explain Hostly and help you find the right page.",
            human_options=(
                {
                    "id": "human_signin",
                    "label": "Contact Receptionist / Sign in for Human Help",
                    "kind": "link",
                    "href": url_for("public.access", tab="visitor"),
                    "channel": "visitor_reception",
                },
            ),
        )

    if expected_scope == AssistantScope.PUBLIC_COMPANY.value:
        company = _resolve_active_public_company(company_slug)
        return AssistantContext(
            scope=AssistantScope.PUBLIC_COMPANY.value,
            role="public",
            role_label="Public visitor",
            audience_key="public",
            company_id=company.id,
            company_slug=company.slug,
            company_name=company.display_name,
            visitor_id=None,
            staff_user_id=None,
            platform_manager_id=None,
            can_manage_recruitment=False,
            allowed_visibilities=(KnowledgeVisibility.PUBLIC.value,),
            persist_history=False,
            retention_days=0,
            context_tag=f"Public · {company.display_name}",
            can_access=(f"{company.display_name} public knowledge", "Hostly guide"),
            cannot_access=("Visitor-only or staff-only items", "Other companies", "Personal data or CVs"),
            quick_prompts=(
                "What are your opening hours?",
                "Are there vacancies?",
                "Where do visitors park?",
            ),
            endpoint=url_for("public.company_assistant_message", slug=company.slug),
            unread_url=url_for("public.assistant_unread"),
            greeting=f"Hi, I can answer questions about {company.display_name} using its approved public information.",
            human_options=(
                {
                    "id": "human_signin",
                    "label": "Contact Receptionist / Get Human Help",
                    "kind": "link",
                    "href": url_for("visitor.login", next=url_for("visitor.messages_inbox", company=company.slug)),
                    "channel": "visitor_reception",
                },
            ),
        )

    if expected_scope == AssistantScope.VISITOR.value:
        visitor: Visitor | None = getattr(g, "visitor", None) or get_visitor()
        if visitor is None:
            abort(401)
        company = _resolve_active_public_company(company_slug) if company_slug else None
        visibilities = (
            (KnowledgeVisibility.PUBLIC.value, KnowledgeVisibility.VISITOR.value)
            if company is not None
            else ()
        )
        tag = f"Visitor · {company.display_name}" if company is not None else "Visitor · Hostly"
        endpoint = (
            url_for("visitor.company_assistant_message", slug=company.slug)
            if company is not None
            else url_for("visitor.assistant_message")
        )
        can_access = (
            (
                f"{company.display_name} Public & Visitor knowledge",
                "Your appointments & slots (confirmed before any change)",
                "Hostly visitor guide",
            )
            if company is not None
            else (
                "Your own appointments & booking requests (confirmed before any change)",
                "Hostly visitor guide",
                "Public company discovery",
            )
        )
        unread_cnt = 0
        contact_companies_list: list[dict[str, str]] = []
        selected_company_dict: dict[str, str] | None = None
        if has_request_context():
            try:
                from app.services import communication

                feed = communication.build_conversations_feed(
                    "visitor", visitor=visitor, seen_map=session.get("seen_threads")
                )
                unread_cnt = int(feed.get("unread_count") or 0)
                ctx_cid = company.id if company is not None else None
                resolved_cid, allowed_cos = communication.resolve_contact_company(
                    visitor, context_company_id=ctx_cid
                )
                contact_companies_list = [
                    {"id": str(c.id), "slug": c.slug, "display_name": c.display_name}
                    for c in allowed_cos
                ]
                if resolved_cid is not None:
                    matched_c = next((c for c in allowed_cos if c.id == resolved_cid), None)
                    if matched_c is not None:
                        selected_company_dict = {
                            "id": str(matched_c.id),
                            "slug": matched_c.slug,
                            "display_name": matched_c.display_name,
                        }
            except (SQLAlchemyError, RuntimeError, ValueError, LookupError):
                unread_cnt = 0
        return AssistantContext(
            scope=AssistantScope.VISITOR.value,
            role="visitor",
            role_label="Visitor",
            audience_key="visitor",
            company_id=company.id if company else None,
            company_slug=company.slug if company else None,
            company_name=company.display_name if company else None,
            visitor_id=visitor.id,
            staff_user_id=None,
            platform_manager_id=None,
            can_manage_recruitment=False,
            allowed_visibilities=visibilities,
            persist_history=True,
            retention_days=int(current_app.config.get("ASSISTANT_VISITOR_RETENTION_DAYS") or 30),
            context_tag=tag,
            can_access=can_access,
            cannot_access=("Other visitors or applicants", "CV files or CV text", "Staff-only items"),
            quick_prompts=(
                "List my appointments",
                "How do I book an appointment?",
                "Are vacancies open?",
            ),
            endpoint=endpoint,
            greeting=(
                f"Hi {visitor.full_name}, I can help with {company.display_name} visitor information and Hostly guidance."
                if company is not None
                else f"Hi {visitor.full_name}, I can help you use your Hostly visitor dashboard and understand bookings or vacancies."
            ),
            conversations_feed_url=url_for("visitor.messages_feed") if has_request_context() else "",
            unread_url=url_for("visitor.messages_unread") if has_request_context() else "",
            unread_messages_count=unread_cnt,
            contact_companies=tuple(contact_companies_list),
            selected_company=selected_company_dict,
            human_options=(
                {
                    "id": "human_visitor_reception",
                    "label": "Contact Receptionist / Get Human Help",
                    "kind": "drawer",
                    "channel": "visitor_reception",
                    "start_url": url_for("visitor.messages_start"),
                    "history_url": "",
                    "company_slug": "",
                    "company_name": "",
                },
            ),
        )

    if expected_scope == AssistantScope.STAFF.value:
        staff_user: StaffUser | None = getattr(g, "staff_user", None) or get_staff_user()
        company: Company | None = getattr(g, "company", None)
        if staff_user is None or company is None or company.status != CompanyStatus.ACTIVE.value:
            abort(403)
        is_admin = staff_user.role == StaffRole.COMPANY_ADMIN.value
        can_recruit = bool(staff_user.has_recruitment_access)
        cannot = ["Other companies", "CV files or CV text sent to AI"]
        if not can_recruit:
            cannot.append("Applicant hiring and CV records (permission not granted)")
        if not is_admin:
            cannot.append("Company Admin staffing and company settings")

        prompts = (
            (
                "How do I manage vacancies?",
                "Contact Platform Admin",
                "Contact Receptionist",
            )
            if is_admin
            else (
                "How do I check in a visitor?",
                "Contact Company Admin",
                "Can I open a CV?",
            )
        )
        human_opts = (
            (
                {
                    "id": "human_admin_reception",
                    "label": "Contact Receptionist",
                    "kind": "drawer",
                    "channel": "reception_admin",
                },
                {
                    "id": "human_admin_platform",
                    "label": "Contact Platform Admin",
                    "kind": "drawer",
                    "channel": "company_platform",
                },
            )
            if is_admin
            else (
                {
                    "id": "human_rec_admin",
                    "label": "Contact Company Admin",
                    "kind": "drawer",
                    "channel": "reception_admin",
                },
                {
                    "id": "human_rec_visitors",
                    "label": "Visitor Handover Queue",
                    "kind": "drawer",
                    "channel": "visitor_reception",
                },
            )
        )
        unread_cnt = 0
        if has_request_context():
            try:
                from app.services import communication

                feed = communication.build_conversations_feed(
                    staff_user.role,
                    staff_user=staff_user,
                    company=company,
                    seen_map=session.get("seen_threads"),
                )
                unread_cnt = int(feed.get("unread_count") or 0)
            except (SQLAlchemyError, RuntimeError, ValueError, LookupError):
                unread_cnt = 0
        return AssistantContext(
            scope=AssistantScope.STAFF.value,
            role=staff_user.role,
            role_label=staff_user.role_label,
            audience_key="staff",
            company_id=company.id,
            company_slug=company.slug,
            company_name=company.display_name,
            visitor_id=None,
            staff_user_id=staff_user.id,
            platform_manager_id=None,
            can_manage_recruitment=can_recruit,
            allowed_visibilities=(
                KnowledgeVisibility.PUBLIC.value,
                KnowledgeVisibility.VISITOR.value,
                KnowledgeVisibility.STAFF_ONLY.value,
            ),
            persist_history=True,
            retention_days=int(current_app.config.get("ASSISTANT_STAFF_RETENTION_DAYS") or 90),
            context_tag=f"{staff_user.role_label} · {company.display_name}",
            can_access=(
                f"{company.display_name} Public, Visitor & Staff-only knowledge",
                f"Hostly guide ({staff_user.role_label})",
            ),
            cannot_access=tuple(cannot),
            quick_prompts=prompts,
            endpoint=url_for("company.assistant_message", slug=company.slug),
            greeting=f"Hi {staff_user.full_name}, I can help with Hostly workflows and {company.display_name}'s approved staff knowledge.",
            conversations_feed_url=url_for("company.messages_feed", slug=company.slug) if has_request_context() else "",
            unread_url=url_for("company.messages_unread", slug=company.slug) if has_request_context() else "",
            unread_messages_count=unread_cnt,
            human_options=human_opts,
        )

    if expected_scope == AssistantScope.PLATFORM.value:
        manager: PlatformManager | None = getattr(g, "platform_manager", None) or get_platform_manager()
        if manager is None:
            abort(403)
        unread_cnt = 0
        if has_request_context():
            try:
                from app.services import communication

                feed = communication.build_conversations_feed(
                    "platform_manager",
                    platform_manager=manager,
                    seen_map=session.get("seen_threads"),
                )
                unread_cnt = int(feed.get("unread_count") or 0)
            except (SQLAlchemyError, RuntimeError, ValueError, LookupError):
                unread_cnt = 0
        return AssistantContext(
            scope=AssistantScope.PLATFORM.value,
            role=manager.role,
            role_label=manager.role_label,
            audience_key="platform",
            company_id=None,
            company_slug=None,
            company_name=None,
            visitor_id=None,
            staff_user_id=None,
            platform_manager_id=manager.id,
            can_manage_recruitment=False,
            allowed_visibilities=(),
            persist_history=True,
            retention_days=int(current_app.config.get("ASSISTANT_PLATFORM_RETENTION_DAYS") or 90),
            context_tag="Platform Manager",
            can_access=("Hostly Platform Manager guide",),
            cannot_access=(
                "Company visitors, appointments, or CVs",
                "Company staff-only knowledge",
            ),
            quick_prompts=(
                "How does company approval work?",
                "How does tenant isolation work?",
                "Show a company's visitors",
            ),
            endpoint=url_for("platform.assistant_message"),
            greeting=f"Hi {manager.full_name}, I can help with Hostly platform administration workflows.",
            conversations_feed_url=url_for("platform.messages_feed") if has_request_context() else "",
            unread_url=url_for("platform.messages_unread") if has_request_context() else "",
            unread_messages_count=unread_cnt,
            human_options=(
                {
                    "id": "human_platform_company",
                    "label": "Contact Company Admin",
                    "kind": "drawer",
                    "channel": "company_platform",
                },
            ),
        )

    abort(400)
