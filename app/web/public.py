"""Public website pages, company lookup, health check and the development design preview."""
import re

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from sqlalchemy import func, or_, select

from app.ai.context import resolve_assistant_context
from app.ai.service import handle_assistant_request
from app.extensions import db, limiter
from app.models.assistant import AssistantScope
from app.models.company import ApplicationStatus, Company, CompanyApplication, CompanyStatus
from app.security.permissions import get_visitor
from app.security.tenancy import resolve_company, tenant_context
from app.services import locations, onboarding, recruitment
from app.services.directory import like_pattern
from app.services.staff_accounts import no_store

bp = Blueprint("public", __name__)

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
SUGGEST_PREFIX_PATTERN = re.compile(r"^[a-z0-9-]+$")
SEARCH_MIN = 2
SEARCH_MAX = 100
SEARCH_LIMIT = 20
SUGGEST_MIN = 2
SUGGEST_MAX = 40
SUGGEST_LIMIT = 8


def _public_logo_url(company: Company) -> str | None:
    if (
        company.status == CompanyStatus.ACTIVE.value
        and company.logo_stored_name
        and company.logo_content_type
        and onboarding.resolve_stored_file(company.logo_stored_name) is not None
    ):
        return url_for("public.company_logo", slug=company.slug)
    return None


def _public_company_cards(query_text: str | None = None, limit: int = SEARCH_LIMIT) -> list[dict]:
    """Return active eligible companies for public discovery, reading only safe public metadata."""
    stmt = select(Company).where(Company.status == CompanyStatus.ACTIVE.value)
    if query_text:
        pattern = like_pattern(query_text)
        stmt = stmt.where(
            or_(
                Company.display_name.ilike(pattern, escape="\\"),
                Company.legal_name.ilike(pattern, escape="\\"),
            )
        )
    companies_rows = db.session.execute(
        stmt.order_by(func.lower(Company.display_name), Company.id).limit(limit)
    ).scalars().all()

    cards: list[dict] = []
    for company in companies_rows:
        location = None
        approval_label = "Active"
        with tenant_context(company.id):
            app_row = db.session.execute(
                select(
                    CompanyApplication.status,
                    CompanyApplication.city,
                    CompanyApplication.country,
                ).where(CompanyApplication.company_id == company.id)
            ).first()
        if app_row is not None:
            app_status, city, country = app_row
            if app_status != ApplicationStatus.APPROVED.value:
                continue
            approval_label = "Approved"
            parts = [part.strip() for part in (city, country) if part and part.strip()]
            location = ", ".join(parts) if parts else None
        cards.append(
            {
                "slug": company.slug,
                "name": company.display_name,
                "legal_name": company.legal_name if company.legal_name != company.display_name else "",
                "initials": company.display_name[:2].upper(),
                "logo_url": _public_logo_url(company),
                "location": location,
                "status_label": approval_label,
                "url": url_for("public.company_page", slug=company.slug),
            }
        )
    return cards


@bp.get("/")
def home():
    companies_list = _public_company_cards(limit=SEARCH_LIMIT)
    return render_template("public/home.html", companies=companies_list)


@bp.get("/about")
def about():
    return render_template("public/about.html")


@bp.get("/features")
def features():
    return render_template("public/features.html")


@bp.get("/how-it-works")
def how_it_works():
    return render_template("public/how_it_works.html")


@bp.get("/contact")
def contact():
    fields = (
        ("Email", current_app.config.get("CONTACT_EMAIL")),
        ("Phone", current_app.config.get("CONTACT_PHONE")),
        ("Hours", current_app.config.get("CONTACT_HOURS")),
        ("Address", current_app.config.get("CONTACT_ADDRESS")),
    )
    items = [(label, value.strip()) for label, value in fields if isinstance(value, str) and value.strip()]
    return render_template("public/contact.html", contact_items=items)


@bp.get("/companies")
@limiter.limit("20 per minute")
def companies():
    """Search active companies by name (2-100 characters, maximum 20 results), or list active ones."""
    raw_q = request.args.get("q")
    q = " ".join(raw_q.split()) if raw_q is not None else ""
    error = None
    results = []
    searched = False
    if raw_q is not None and len(q) > 0:
        if len(q) < SEARCH_MIN or len(q) > SEARCH_MAX:
            error = f"Enter between {SEARCH_MIN} and {SEARCH_MAX} characters to search."
        else:
            searched = True
            results = _public_company_cards(query_text=q, limit=SEARCH_LIMIT)
    else:
        results = _public_company_cards(limit=SEARCH_LIMIT)
    return render_template(
        "public/companies.html",
        q=q,
        error=error,
        results=results,
        searched=searched,
    )


@bp.get("/c/<slug>")
def company_page(slug):
    """Public landing page for an active company only."""
    company = resolve_company(slug)
    if company.status != CompanyStatus.ACTIVE.value:
        abort(404)
    vacancies = recruitment.list_company_public_vacancies(company)
    return render_template(
        "public/company.html",
        company=company,
        logo_url=_public_logo_url(company),
        visitor=get_visitor(),
        vacancies=vacancies,
    )


@bp.get("/jobs")
@limiter.limit("30 per minute")
def jobs():
    """Public job listings displaying published vacancies belonging only to active companies."""
    raw_q = request.args.get("q")
    q = " ".join(raw_q.split())[:100] if raw_q is not None else ""
    company_slug = (request.args.get("company") or "").strip().lower()[:63]
    vacancies = recruitment.list_public_vacancies(
        query_text=q or None,
        company_slug=company_slug or None,
    )
    visitor = get_visitor()
    applied_map = (
        recruitment.visitor_applied_vacancies_map(visitor.id)
        if visitor is not None
        else {}
    )
    extra_ctx: dict = {"is_visitor_shell": False}
    if visitor is not None:
        from flask import g

        from app.security.tenancy import set_visitor
        from app.web.visitor import _visitor_workspace_context

        g.visitor = visitor
        set_visitor(visitor.id)
        extra_ctx = {"is_visitor_shell": True, **_visitor_workspace_context("jobs")}
    return render_template(
        "public/jobs.html",
        q=q,
        company_slug=company_slug,
        vacancies=vacancies,
        visitor=visitor,
        applied_map=applied_map,
        **extra_ctx,
    )


@bp.get("/jobs/<uuid:vacancy_id>")
def job_detail(vacancy_id):
    """Public vacancy detail page; applying enforces global visitor authentication."""
    company, vacancy = recruitment.get_public_vacancy(vacancy_id)
    if company is None or vacancy is None:
        abort(404)
    visitor = get_visitor()
    active_application = (
        recruitment.visitor_vacancy_application(company.id, vacancy.id, visitor.id)
        if visitor is not None
        else None
    )
    capacity = recruitment.vacancy_capacity_summary(company.id, vacancy)
    extra_ctx: dict = {"is_visitor_shell": False}
    if visitor is not None:
        from flask import g

        from app.security.tenancy import set_visitor
        from app.web.visitor import _visitor_workspace_context

        g.visitor = visitor
        set_visitor(visitor.id)
        extra_ctx = {"is_visitor_shell": True, **_visitor_workspace_context("jobs")}
    return render_template(
        "public/job_detail.html",
        company=company,
        vacancy=vacancy,
        visitor=visitor,
        active_application=active_application,
        capacity=capacity,
        **extra_ctx,
    )


@bp.get("/c/<slug>/branding/logo")
def company_logo(slug):
    """Serve an active company's uploaded logo cleanly to the public website."""
    company = resolve_company(slug)
    if company.status != CompanyStatus.ACTIVE.value:
        abort(404)
    if not company.logo_stored_name or not company.logo_content_type:
        abort(404)
    path = onboarding.resolve_stored_file(company.logo_stored_name)
    if path is None:
        abort(404)
    response = make_response(
        send_file(path, mimetype=company.logo_content_type, as_attachment=False, conditional=True)
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


@bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def register():
    """Initial company registration (Company Name, Company Code, Admin Email, Password)."""
    form = {}
    errors = {}
    submitted = None
    status_code = 200
    if request.method == "POST":
        form = {
            "company_name": request.form.get("company_name", ""),
            "company_code": request.form.get("company_code", ""),
            "admin_email": request.form.get("admin_email", ""),
        }
        submitted, errors = onboarding.register_initial_company(request.form)
        if errors:
            status_code = 422
    response = make_response(
        render_template(
            "public/register.html",
            form=form,
            errors=errors,
            submitted=submitted,
        ),
        status_code,
    )
    if request.method == "POST":
        no_store(response)
    return response


@bp.get("/locations/options")
@limiter.limit("60 per minute")
def location_options():
    """Return dependent states and cities from the curated geographical catalog."""
    raw_country = request.args.get("country", "")
    raw_state = request.args.get("state", "")
    clean_country = raw_country.strip()
    clean_state = raw_state.strip()
    if not clean_country:
        return jsonify({"country": "", "states": [], "cities": []})
    if clean_country not in locations.LOCATION_HIERARCHY:
        return jsonify({"error": "Selected country could not be found."}), 400
    states = locations.states_for_country(clean_country)
    cities = locations.cities_for_state(clean_country, clean_state) if clean_state else []
    if clean_state and clean_state not in states:
        return jsonify({"error": "Selected state does not belong to the chosen country."}), 400
    return jsonify({"country": clean_country, "states": states, "cities": cities})


@bp.route("/register/respond/<token>", methods=["GET", "POST"])
@limiter.limit("20 per hour", methods=["POST"])
def respond_info_request(token: str):
    """Private, single-use (168h) response link for additional application information."""
    if request.method == "GET":
        valid = onboarding.lookup_response_token(token) is not None
        response = make_response(
            render_template(
                "public/register_respond.html",
                token=token,
                invalid_token=not valid,
                completed=False,
                form={},
                errors={},
            ),
            200 if valid else 404,
        )
        return no_store(response)

    ok, errors = onboarding.submit_information_response(
        token,
        request.form.get("reference"),
        request.form.get("rep_email"),
        request.form.get("message"),
        request.files.get("document"),
    )
    if ok:
        return no_store(
            make_response(
                render_template(
                    "public/register_respond.html",
                    token=token,
                    invalid_token=False,
                    completed=True,
                    form={},
                    errors={},
                )
            )
        )
    return no_store(
        make_response(
            render_template(
                "public/register_respond.html",
                token=token,
                invalid_token=False,
                completed=False,
                form=dict(request.form),
                errors=errors,
            ),
            422,
        )
    )


@bp.get("/access")
def access():
    tab = request.args.get("tab", "platform")
    if tab not in ("platform", "company", "visitor"):
        tab = "platform"
    return render_template("public/access.html", active_tab=tab)


@bp.get("/access/company")
@limiter.limit("20 per minute")
def find_company():
    """Send staff to their own company's sign-in page, or say that no company has that address."""
    slug = request.args.get("slug", "").strip().lower()
    company = None
    if SLUG_PATTERN.match(slug):
        company = db.session.execute(select(Company).where(Company.slug == slug)).scalar_one_or_none()
    if company is not None:
        return redirect(url_for("company.login", slug=company.slug))
    return render_template("public/access.html", company_error=True, slug=slug[:63], active_tab="company"), 404


@bp.get("/api/companies/suggest")
@limiter.limit("60 per minute")
def company_suggest():
    """Return active company code/name prefix suggestions (2..40 chars) for the Access Portal."""
    prefix = (request.args.get("q") or "").strip().lower()
    if len(prefix) < SUGGEST_MIN or len(prefix) > SUGGEST_MAX or not SUGGEST_PREFIX_PATTERN.match(prefix):
        resp = make_response(jsonify(companies=[]))
        resp.headers["Cache-Control"] = "no-store"
        return resp
    rows = db.session.execute(
        select(Company.slug, Company.display_name)
        .where(
            Company.status == CompanyStatus.ACTIVE.value,
            Company.slug.startswith(prefix),
        )
        .order_by(Company.slug.asc())
        .limit(SUGGEST_LIMIT)
    ).all()
    resp = make_response(
        jsonify(companies=[{"code": row.slug, "name": row.display_name} for row in rows])
    )
    resp.headers["Cache-Control"] = "private, max-age=30"
    return resp


@bp.get("/api/companies/search")
@limiter.limit("60 per minute")
def company_search_api():
    """Return active eligible companies matching a name query (or all active companies when empty)."""
    raw_q = request.args.get("q") or ""
    q = " ".join(raw_q.split())[:SEARCH_MAX]
    results = _public_company_cards(query_text=q or None, limit=SEARCH_LIMIT)
    resp = make_response(jsonify(query=q, companies=results))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/health")
def health():
    return jsonify(status="ok", product=current_app.config["PRODUCT_NAME"])


@bp.get("/_design")
def design_preview():
    """Component gallery for checking the design system. Disabled in production."""
    if not (current_app.debug or current_app.testing):
        abort(404)
    return render_template("dev/design.html")


@bp.get("/assistant/unread")
def assistant_unread():
    """Return unread message count for any active signed-in session (0 for anonymous)."""
    from app.security.permissions import get_platform_manager, get_staff_user, get_visitor
    from app.services import communication

    visitor = get_visitor()
    if visitor is not None:
        unread = communication.count_unread_for_actor(
            "visitor", visitor=visitor, seen_map=session.get("seen_threads")
        )
        return jsonify(unread=unread), 200
    staff = get_staff_user()
    if staff is not None and getattr(staff, "company", None) is not None:
        unread = communication.count_unread_for_actor(
            staff.role, staff_user=staff, company=staff.company, seen_map=session.get("seen_threads")
        )
        return jsonify(unread=unread), 200
    pm = get_platform_manager()
    if pm is not None:
        unread = communication.count_unread_for_actor(
            "platform_manager", platform_manager=pm, seen_map=session.get("seen_threads")
        )
        return jsonify(unread=unread), 200
    return jsonify(unread=0), 200


@bp.post("/assistant/message")
def assistant_message():
    """Stateless public-site assistant endpoint (no stored conversation)."""
    ctx = resolve_assistant_context(AssistantScope.PUBLIC_SITE.value)
    return handle_assistant_request(ctx)


@bp.post("/c/<slug>/public/assistant/message")
def company_assistant_message(slug: str):
    """Stateless public company page assistant endpoint (Public items only)."""
    ctx = resolve_assistant_context(AssistantScope.PUBLIC_COMPANY.value, company_slug=slug)
    return handle_assistant_request(ctx)