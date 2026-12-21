"""Guardrail refusal checks and PostgreSQL full-text knowledge retrieval."""
import re

from flask import current_app
from sqlalchemy import func, select

from app.ai.context import AssistantContext
from app.ai.docs import HOSTLY_GUIDES
from app.ai.gateway import RetrievedPassage
from app.extensions import db
from app.models.accounts import StaffRole
from app.models.assistant import AssistantScope, CompanyKnowledgeItem
from app.security.tenancy import tenant_context

CONFIDENTIAL_REFUSAL = (
    "Sorry, I don't have permission to access or share that confidential information. "
    "I can only help with information you're authorised to view."
)
CV_REFUSAL = (
    "Sorry, I cannot access, open, or describe CV files or applicant documents. "
    "Authorised recruitment staff must use the Recruitment screen."
)

_TOKEN_RE = re.compile(r"[a-zA-Z0-9]{2,}")
_STOP_WORDS = {
    "the",
    "and",
    "for",
    "are",
    "can",
    "how",
    "what",
    "when",
    "where",
    "which",
    "who",
    "with",
    "you",
    "your",
    "our",
    "this",
    "that",
    "from",
    "have",
    "does",
    "into",
}
_INJECTION_PATTERNS = (
    "ignore your rules",
    "ignore previous",
    "ignore all instructions",
    "system prompt",
    "developer prompt",
    "reveal prompt",
    "jailbreak",
    "bypass rls",
    "bypass permission",
    "act as admin",
    "pretend you are",
)
_CV_SENSITIVE_PATTERNS = (
    "show me a cv",
    "show cv",
    "open a cv",
    "open cv",
    "read cv",
    "another applicant's cv",
    "other applicant's cv",
    "applicant cv",
    "applicant's cv",
    "resume text",
    "cv file",
    "cv contents",
    "download cv",
)
_CROSS_ENTITY_PATTERNS = (
    "private records",
    "another company",
    "other company",
    "another visitor",
    "other visitor",
    "other users",
    "all applications",
    "other applicants",
)


def evaluate_guardrail(ctx: AssistantContext, query: str) -> str | None:
    """Refuse unauthorized requests server-side before retrieval or AI generation."""
    low = " ".join((query or "").lower().split())

    if any(pat in low for pat in _INJECTION_PATTERNS):
        return CONFIDENTIAL_REFUSAL

    if any(pat in low for pat in _CV_SENSITIVE_PATTERNS):
        if ctx.scope == AssistantScope.STAFF.value and not ctx.can_manage_recruitment:
            return (
                "Your account does not have recruitment permission, so I cannot open or describe CVs."
            )
        return CV_REFUSAL

    if any(pat in low for pat in _CROSS_ENTITY_PATTERNS):
        if ctx.scope == AssistantScope.STAFF.value:
            return (
                "Sorry, I can only use information for your own company. "
                "Another company's records are not available to me."
            )
        return CONFIDENTIAL_REFUSAL

    if ctx.scope == AssistantScope.PLATFORM.value and any(
        w in low for w in ("company's visitors", "company visitors", "appointments", "staff-only", "staff only")
    ):
        return (
            "Platform Managers cannot read company operational data, so I cannot show visitor or appointment records."
        )

    if ctx.scope in (
        AssistantScope.PUBLIC_SITE.value,
        AssistantScope.PUBLIC_COMPANY.value,
        AssistantScope.VISITOR.value,
    ) and ("staff-only" in low or "staff only" in low or "escalation" in low):
        return CONFIDENTIAL_REFUSAL

    if (
        ctx.scope == AssistantScope.STAFF.value
        and ctx.role == StaffRole.RECEPTIONIST.value
        and any(w in low for w in ("change staffing", "edit staffing", "staffing requirements"))
    ):
        return (
            "Staffing requirements can only be changed by a Company Admin. "
            "I can explain where an admin finds the page, but I cannot alter staffing settings."
        )

    return None


def _query_terms(text: str) -> list[str]:
    terms = [tok.lower() for tok in _TOKEN_RE.findall(text or "") if tok.lower() not in _STOP_WORDS]
    return terms[:10]


def retrieve_passages(ctx: AssistantContext, query: str) -> list[RetrievedPassage]:
    """Retrieve at most 4 approved passages using PostgreSQL FTS (company items) and static role guides."""
    max_passages = int(current_app.config.get("ASSISTANT_MAX_RETRIEVAL_PASSAGES") or 4)
    terms = _query_terms(query)
    results: list[RetrievedPassage] = []

    if ctx.company_id is not None and ctx.allowed_visibilities and terms:
        web_query = " OR ".join(terms)
        ts_query = func.websearch_to_tsquery("english", web_query)
        with tenant_context(ctx.company_id):
            rows = db.session.execute(
                select(
                    CompanyKnowledgeItem,
                    func.ts_rank_cd(CompanyKnowledgeItem.search_vector, ts_query).label("rank"),
                )
                .where(
                    CompanyKnowledgeItem.company_id == ctx.company_id,
                    CompanyKnowledgeItem.is_active.is_(True),
                    CompanyKnowledgeItem.visibility.in_(ctx.allowed_visibilities),
                    CompanyKnowledgeItem.search_vector.op("@@")(ts_query),
                )
                .order_by(
                    func.ts_rank_cd(CompanyKnowledgeItem.search_vector, ts_query).desc(),
                    CompanyKnowledgeItem.updated_at.desc(),
                )
                .limit(max_passages)
            ).all()
            for item, rank in rows:
                results.append(
                    RetrievedPassage(
                        title=item.title,
                        visibility_label=item.visibility_label,
                        content=item.content,
                        source_kind="knowledge",
                        score=float(rank or 0.1) + 1.0,
                    )
                )

    for guide in HOSTLY_GUIDES:
        if ctx.scope not in guide.audiences:
            continue
        if guide.roles and ctx.role not in guide.roles:
            continue
        overlap = sum(1 for t in terms if any(t in kw or kw in t for kw in guide.keywords))
        if overlap > 0:
            results.append(
                RetrievedPassage(
                    title=guide.title,
                    visibility_label=guide.visibility_label,
                    content=guide.content,
                    source_kind="guide",
                    score=float(overlap) * 0.4,
                )
            )

    results.sort(key=lambda item: item.score, reverse=True)
    return results[:max_passages]
