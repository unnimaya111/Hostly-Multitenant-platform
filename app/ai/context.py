"""Strict server-side assistant context resolver and signed conversation token binding."""
from dataclasses import dataclass

from flask import abort, current_app, g, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.models.accounts import PlatformManager, StaffRole, StaffUser, Visitor
from app.models.assistant import AssistantScope, KnowledgeVisibility
from app.models.company import Company, CompanyStatus
from app.security.permissions import get_platform_manager, get_staff_user, get_visitor
from app.security.tenancy import resolve_company
from app.services import recruitment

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


def _serializer() -> URLSafeTimedSerializer:
    secret = current_app.config.get("SECRET_KEY") or "dev-only-not-for-production"
    return URLSafeTimedSerializer(secret_key=secret, salt=CONVERSATION_TOKEN_SALT)


def sign_conversation_token(ctx: AssistantContext, conversation_id) -> str:
    owner = str(ctx.visitor_id or ctx.staff_user_id or ctx.platform_manager_id or "")
    return _serializer().dumps(
        {
            "cid": str(conversation_id),
            "scope": ctx.scope,
            "owner": owner,
            "company": str(ctx.company_id) if ctx.company_id else "",
        }
    )


def verify_conversation_token(ctx: AssistantContext, token: str | None) -> str | None:
    """Validate signature, expiry, scope, owner, and company binding. Raises ValueError on tamper."""
    if not token:
        return None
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
    return str(data["cid"])


def _resolve_active_public_company(slug: str | None) -> Company:
    if not slug:
        abort(404)
    company = resolve_company(slug)
    if company.status != CompanyStatus.ACTIVE.value or not recruitment.is_company_publicly_eligible(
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
                "Show me a company's private records",
            ),
            endpoint=url_for("public.assistant_message"),
            greeting="Hi, I'm the Hostly AI Assistant. I can explain Hostly and help you find the right page.",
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
            greeting=f"Hi, I can answer questions about {company.display_name} using its approved public information.",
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
                "Hostly visitor guide",
            )
            if company is not None
            else ("Hostly visitor guide", "Public company discovery")
        )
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
                "How do I book an appointment?",
                "Are vacancies open?",
                "Show me another applicant's CV",
            ),
            endpoint=endpoint,
            greeting=(
                f"Hi {visitor.full_name}, I can help with {company.display_name} visitor information and Hostly guidance."
                if company is not None
                else f"Hi {visitor.full_name}, I can help you use your Hostly visitor dashboard and understand bookings or vacancies."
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
                "What is our escalation process?",
                "Show another company's appointments",
            )
            if is_admin
            else (
                "How do I check in a visitor?",
                "Can I open a CV?",
                "Change staffing requirements",
            )
        )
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
        )

    if expected_scope == AssistantScope.PLATFORM.value:
        manager: PlatformManager | None = getattr(g, "platform_manager", None) or get_platform_manager()
        if manager is None:
            abort(403)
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
        )

    abort(400)
