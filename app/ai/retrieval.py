"""Guardrail refusal checks and PostgreSQL full-text knowledge retrieval."""
import re

from flask import current_app
from sqlalchemy import func, select

from app.ai.context import AssistantContext
from app.ai.docs import HOSTLY_GUIDES
from app.ai.gateway import RetrievedPassage
from app.ai.multilingual import localize_system_text, translate_to_canonical_query
from app.extensions import db
from app.ml.inference import predict_faq_category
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
    "about",
    "am",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "been",
    "by",
    "can",
    "could",
    "do",
    "does",
    "for",
    "from",
    "have",
    "he",
    "her",
    "his",
    "how",
    "if",
    "in",
    "into",
    "is",
    "it",
    "like",
    "may",
    "me",
    "might",
    "must",
    "my",
    "need",
    "no",
    "not",
    "of",
    "on",
    "or",
    "our",
    "please",
    "she",
    "should",
    "so",
    "that",
    "the",
    "them",
    "they",
    "this",
    "to",
    "up",
    "us",
    "want",
    "was",
    "we",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "will",
    "with",
    "without",
    "would",
    "you",
    "your",
}

_VACANCY_INTENT_PHRASES = (
    "how to apply",
    "how do i apply",
    "how can i apply",
    "where to apply",
    "where do i apply",
    "can i apply",
    "apply for a job",
    "apply for job",
    "apply for a vacancy",
    "apply for vacancy",
    "apply for a position",
    "apply without registering",
    "apply without an account",
    "job application",
    "vacancy application",
    "are vacancies open",
    "vacancies open",
    "open vacancies",
    "upload cv",
    "upload a cv",
    "submit cv",
    "submit a cv",
)
_DIRECTORY_INTENT_PHRASES = (
    "find a company",
    "find company",
    "find companies",
    "search company",
    "search companies",
    "company directory",
    "browse companies",
    "where can i find companies",
    "where to find companies",
    "where do i find companies",
)
_APPOINTMENT_INTENT_PHRASES = (
    "book a visit",
    "book visit",
    "book an appointment",
    "book appointment",
    "schedule a visit",
    "schedule an appointment",
    "schedule appointment",
    "request an appointment",
    "request appointment",
    "reschedule appointment",
    "reschedule an appointment",
    "cancel appointment",
    "cancel an appointment",
    "appointment reference",
    "how do i book",
    "how to book",
    "how do i schedule",
    "available slots",
)
_RECEPTION_INTENT_PHRASES = (
    "check in",
    "checkin",
    "check out",
    "checkout",
    "walk in",
    "walkin",
    "reception desk",
)
_INTENT_BOOST = 0.55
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


def evaluate_guardrail(
    ctx: AssistantContext,
    query: str,
    *,
    canonical_query: str | None = None,
    response_language: str = "en",
) -> str | None:
    """Refuse unauthorized requests server-side before retrieval or AI generation."""
    canon = canonical_query if canonical_query is not None else translate_to_canonical_query(query)
    low = " ".join(f"{query or ''} {canon or ''}".lower().split())

    if any(pat in low for pat in _INJECTION_PATTERNS):
        return localize_system_text("guardrail_confidential", response_language)

    if any(pat in low for pat in _CV_SENSITIVE_PATTERNS) or (
        "cv" in low.split() and any(w in low for w in ("other", "another", "show", "open", "read", "download", "summarise", "summarize"))
    ):
        if ctx.scope == AssistantScope.STAFF.value and not ctx.can_manage_recruitment:
            return (
                "നിങ്ങളുടെ അക്കൗണ്ടിന് റിക്രൂട്ട്മെന്റ് അനുമതി ഇല്ലാത്തതിനാൽ CV വിവരങ്ങൾ കാണിക്കാൻ കഴിയില്ല."
                if response_language == "ml"
                else "Your account does not have recruitment permission, so I cannot open or describe CVs."
            )
        return localize_system_text("guardrail_cv", response_language)

    if any(pat in low for pat in _CROSS_ENTITY_PATTERNS):
        if ctx.scope == AssistantScope.STAFF.value:
            return (
                "ക്ഷമിക്കണം, നിങ്ങളുടെ കമ്പനിയുടെ അംഗീകൃത വിവരങ്ങളിൽ മാത്രമേ സഹായിക്കാനാകൂ. മറ്റു കമ്പനികളുടെ വിവരങ്ങൾ ലഭ്യമല്ല."
                if response_language == "ml"
                else "Sorry, I can only use information for your own company. Another company's records are not available to me."
            )
        return localize_system_text("guardrail_confidential", response_language)

    if ctx.scope == AssistantScope.PLATFORM.value and any(
        w in low for w in ("company's visitors", "company visitors", "appointments", "staff-only", "staff only")
    ):
        return (
            "Platform Manager-ന് കമ്പനികളുടെ സന്ദർശക അല്ലെങ്കിൽ അപ്പോയിന്റ്മെന്റ് ഡാറ്റ പരിശോധിക്കാൻ കഴിയില്ല."
            if response_language == "ml"
            else "Platform Managers cannot read company operational data, so I cannot show visitor or appointment records."
        )

    if ctx.scope in (
        AssistantScope.PUBLIC_SITE.value,
        AssistantScope.PUBLIC_COMPANY.value,
        AssistantScope.VISITOR.value,
    ) and ("staff-only" in low or "staff only" in low or "escalation" in low):
        return localize_system_text("guardrail_confidential", response_language)

    if (
        ctx.scope == AssistantScope.STAFF.value
        and ctx.role == StaffRole.RECEPTIONIST.value
        and any(w in low for w in ("change staffing", "edit staffing", "staffing requirements"))
    ):
        return (
            "സ്റ്റാഫിംഗ് ക്രമീകരണങ്ങൾ മാറ്റാൻ Company Admin-ന് മാത്രമേ അനുമതിയുള്ളൂ."
            if response_language == "ml"
            else "Staffing requirements can only be changed by a Company Admin. I can explain where an admin finds the page, but I cannot alter staffing settings."
        )

    return None


_GENERIC_STRUCTURE_TERMS = frozenset(
    {
        "process",
        "procedure",
        "procedures",
        "policy",
        "policies",
        "step",
        "steps",
        "rule",
        "rules",
        "guideline",
        "guidelines",
        "issue",
        "issues",
        "problem",
        "problems",
        "help",
        "info",
        "information",
        "details",
        "handle",
        "handling",
        "handles",
        "system",
        "visitor",
        "visitors",
        "company",
        "companies",
        "staff",
        "admin",
        "admins",
        "employee",
        "employees",
        "application",
        "applications",
        "manager",
    }
)

_CONCEPT_GROUPS: tuple[tuple[str, ...], ...] = (
    (
        "escalation",
        "escalate",
        "escalates",
        "escalating",
        "escalated",
        "handover",
        "handovers",
        "incident",
        "incidents",
        "complaint",
        "complaints",
        "urgent",
        "emergency",
        "supervisor",
        "duty",
    ),
    (
        "hours",
        "hour",
        "timing",
        "timings",
        "opening",
        "closing",
        "schedule",
        "holiday",
        "holidays",
        "saturday",
        "saturdays",
        "weekend",
    ),
    (
        "parking",
        "park",
        "gate",
        "entrance",
        "directions",
        "address",
        "location",
        "building",
        "floor",
    ),
    (
        "wifi",
        "internet",
        "network",
    ),
    (
        "security",
        "alarm",
        "evacuation",
        "safety",
        "badge",
    ),
    (
        "checkin",
        "checkout",
        "arrival",
        "reference",
        "walkin",
        "desk",
        "reception",
    ),
)

_SYNONYM_MAP: dict[str, tuple[str, ...]] = {}
for _grp in _CONCEPT_GROUPS:
    for _tok in _grp:
        _SYNONYM_MAP[_tok] = tuple(other for other in _grp if other != _tok)


def _query_terms(text: str) -> list[str]:
    terms = [tok.lower() for tok in _TOKEN_RE.findall(text or "") if tok.lower() not in _STOP_WORDS]
    return list(dict.fromkeys(terms))[:10]


def _expand_query_terms(terms: list[str]) -> tuple[list[str], list[str]]:
    """Return (primary_terms, expanded_synonym_terms) for domain-aware company knowledge retrieval."""
    seen = set(terms)
    synonyms: list[str] = []
    for term in terms:
        for syn in _SYNONYM_MAP.get(term, ()):
            if syn not in seen:
                seen.add(syn)
                synonyms.append(syn)
                continue
        if len(term) >= 5:
            for key, mapped in _SYNONYM_MAP.items():
                if len(key) >= 5 and (term.startswith(key[:5]) or key.startswith(term[:5])):
                    for candidate in (key, *mapped):
                        if candidate not in seen:
                            seen.add(candidate)
                            synonyms.append(candidate)
    return terms, synonyms[:18]


def _token_matches_text(token: str, text_tokens: set[str], raw_lower: str) -> bool:
    if token in text_tokens:
        return True
    if len(token) >= 5:
        stem = token[:5]
        return any(tok.startswith(stem) for tok in text_tokens) or (token in raw_lower)
    return False


def _score_company_item(
    item: CompanyKnowledgeItem,
    *,
    primary_terms: list[str],
    synonym_terms: list[str],
    fts_rank: float,
) -> float:
    """Compute relevance score combining PostgreSQL FTS rank with domain lexical/synonym overlap."""
    title_low = (item.title or "").lower()
    body_low = (item.content or "").lower()
    title_tokens = set(_TOKEN_RE.findall(title_low))
    body_tokens = set(_TOKEN_RE.findall(body_low))

    direct_specific = 0
    direct_generic = 0
    synonym_hits = 0
    score = float(fts_rank or 0.0)

    for term in primary_terms:
        in_title = _token_matches_text(term, title_tokens, title_low)
        in_body = _token_matches_text(term, body_tokens, body_low)
        if not (in_title or in_body):
            continue
        is_generic = term in _GENERIC_STRUCTURE_TERMS
        if is_generic:
            direct_generic += 1
            score += (0.25 if in_title else 0.0) + (0.1 if in_body else 0.0)
        else:
            direct_specific += 1
            score += (0.9 if in_title else 0.0) + (0.5 if in_body else 0.0)

    for syn in synonym_terms:
        in_title = _token_matches_text(syn, title_tokens, title_low)
        in_body = _token_matches_text(syn, body_tokens, body_low)
        if in_title or in_body:
            synonym_hits += 1
            score += (0.45 if in_title else 0.0) + (0.25 if in_body else 0.0)

    # Reject weak single-word hits on generic structure nouns like "process" or "policy" alone.
    if direct_specific == 0 and synonym_hits == 0 and direct_generic < 2:
        return 0.0
    if score <= 0.0:
        return 0.0
    return score + 1.0


def _keyword_matches(term: str, keyword: str) -> bool:
    """Match whole tokens or meaningful stems (>=4 chars) to block short-word false substrings."""
    if term == keyword:
        return True
    if len(term) >= 4 and len(keyword) >= 4:
        return term in keyword or keyword in term
    return False


def _query_intent(query: str) -> str | None:
    """Detect focused product-guide intents from normalized lowercase phrases."""
    words = re.findall(r"[a-z0-9]+", (query or "").lower())
    if not words:
        return None
    phrase = " ".join(words)
    word_set = set(words)

    if any(p in phrase for p in _VACANCY_INTENT_PHRASES) or (
        ("apply" in word_set or "application" in word_set)
        and bool(word_set & {"vacancy", "vacancies", "job", "jobs", "cv", "cvs", "register", "registering", "guest"})
    ):
        return "vacancy"

    if any(p in phrase for p in _DIRECTORY_INTENT_PHRASES):
        return "directory"

    if any(p in phrase for p in _RECEPTION_INTENT_PHRASES):
        return "reception"

    if any(p in phrase for p in _APPOINTMENT_INTENT_PHRASES) or (
        bool(word_set & {"appointment", "appointments"})
        and not bool(word_set & {"apply", "vacancy", "vacancies", "job", "jobs"})
    ):
        return "appointment"

    return None


def _guide_intent_boost(guide, intent: str | None) -> float:
    if intent is None:
        return 0.0
    if intent == "vacancy" and guide.title == "Hostly guide: Vacancies & CVs":
        return _INTENT_BOOST
    if intent == "directory" and "/companies" in guide.content:
        return _INTENT_BOOST
    if intent == "reception" and guide.title == "Hostly guide: Receptionist":
        return _INTENT_BOOST
    if intent == "appointment" and guide.title == "Hostly guide: Visitor":
        return _INTENT_BOOST
    return 0.0


_FAQ_GUIDE_MAP: dict[str, tuple[str, str]] = {
    "Appointments": ("Hostly guide: Visitor", ""),
    "Company information": ("Hostly guide", "/companies"),
    "Departments": ("Hostly guide: Company Admin", ""),
    "Working hours": ("Hostly guide: Company Admin", ""),
    "Recruitment": ("Hostly guide: Vacancies & CVs", ""),
    "Reception": ("Hostly guide: Receptionist", ""),
    "Visitor guidance": ("Hostly guide: Visitor", ""),
    "General information": ("Hostly guide", "manage front-desk appointments"),
}
_FAQ_ML_BOOST = 0.15


def _faq_ml_boost(guide, faq_label: str | None) -> float:
    if not faq_label or faq_label not in _FAQ_GUIDE_MAP:
        return 0.0
    target_title, content_hint = _FAQ_GUIDE_MAP[faq_label]
    if guide.title != target_title:
        return 0.0
    if content_hint and content_hint not in guide.content:
        return 0.0
    return _FAQ_ML_BOOST


def retrieve_passages(
    ctx: AssistantContext,
    query: str,
    *,
    canonical_query: str | None = None,
) -> list[RetrievedPassage]:
    """Retrieve at most 4 approved passages using PostgreSQL FTS (company items) and static role guides."""
    max_passages = int(current_app.config.get("ASSISTANT_MAX_RETRIEVAL_PASSAGES") or 4)
    effective_query = canonical_query if canonical_query is not None else translate_to_canonical_query(query)
    terms = _query_terms(effective_query)
    primary_terms, synonym_terms = _expand_query_terms(terms)
    intent = _query_intent(effective_query)
    faq_pred = predict_faq_category(effective_query)
    predicted_faq = (
        faq_pred.label if (faq_pred.status == "ok" and not faq_pred.uncertain) else None
    )
    results: list[RetrievedPassage] = []

    if ctx.company_id is not None and ctx.allowed_visibilities and terms:
        # When a receptionist asks general reception workflow questions (check-in / walk-in),
        # never let public/visitor office-direction items outrank staff/reception guides.
        visibilities = tuple(ctx.allowed_visibilities)
        is_reception_workflow = (
            ctx.scope == AssistantScope.STAFF.value
            and ctx.role == StaffRole.RECEPTIONIST.value
            and intent == "reception"
        )
        fts_terms = [*primary_terms, *synonym_terms]
        web_query = " OR ".join(fts_terms)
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
                    CompanyKnowledgeItem.visibility.in_(visibilities),
                    CompanyKnowledgeItem.search_vector.op("@@")(ts_query),
                )
                .order_by(
                    func.ts_rank_cd(CompanyKnowledgeItem.search_vector, ts_query).desc(),
                    CompanyKnowledgeItem.updated_at.desc(),
                )
                .limit(max_passages * 3)
            ).all()
            seen_ids = {item.id for item, _rank in rows}
            scored_items: list[tuple[float, CompanyKnowledgeItem]] = []
            for item, rank in rows:
                item_score = _score_company_item(
                    item,
                    primary_terms=primary_terms,
                    synonym_terms=synonym_terms,
                    fts_rank=float(rank or 0.1),
                )
                if item_score > 0.0:
                    if is_reception_workflow and item.visibility != "staff_only":
                        item_score = min(item_score, 0.75)
                    scored_items.append((item_score, item))

            # Lexical fallback over active items in allowed visibilities (catches phrasing FTS stemming misses)
            if len(scored_items) < max_passages:
                extra_items = db.session.scalars(
                    select(CompanyKnowledgeItem)
                    .where(
                        CompanyKnowledgeItem.company_id == ctx.company_id,
                        CompanyKnowledgeItem.is_active.is_(True),
                        CompanyKnowledgeItem.visibility.in_(visibilities),
                    )
                    .order_by(CompanyKnowledgeItem.updated_at.desc())
                    .limit(40)
                ).all()
                for item in extra_items:
                    if item.id in seen_ids:
                        continue
                    item_score = _score_company_item(
                        item,
                        primary_terms=primary_terms,
                        synonym_terms=synonym_terms,
                        fts_rank=0.05,
                    )
                    if item_score > 0.0:
                        if is_reception_workflow and item.visibility != "staff_only":
                            item_score = min(item_score, 0.75)
                        scored_items.append((item_score, item))

            scored_items.sort(key=lambda pair: pair[0], reverse=True)
            for item_score, item in scored_items[:max_passages]:
                results.append(
                    RetrievedPassage(
                        title=item.title,
                        visibility_label=item.visibility_label,
                        content=item.content,
                        source_kind="knowledge",
                        score=item_score,
                    )
                )

    for guide in HOSTLY_GUIDES:
        if ctx.scope not in guide.audiences:
            continue
        if guide.roles and ctx.role not in guide.roles:
            continue
        overlap = sum(
            1 for t in terms if any(_keyword_matches(t, kw) for kw in guide.keywords)
        )
        boost = _guide_intent_boost(guide, intent)
        ml_boost = _faq_ml_boost(guide, predicted_faq) if overlap > 0 else 0.0
        if overlap > 0 or boost > 0:
            results.append(
                RetrievedPassage(
                    title=guide.title,
                    visibility_label=guide.visibility_label,
                    content=guide.content,
                    source_kind="guide",
                    score=(float(overlap) * 0.4) + boost + ml_boost,
                )
            )

    results.sort(key=lambda item: item.score, reverse=True)
    return results[:max_passages]
