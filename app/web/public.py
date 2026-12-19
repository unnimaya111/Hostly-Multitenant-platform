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
    url_for,
)
from sqlalchemy import func, or_, select

from app.extensions import db, limiter
from app.models.company import Company, CompanyStatus
from app.security.tenancy import resolve_company
from app.services import onboarding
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


@bp.get("/")
def home():
    return render_template("public/home.html")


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
    """Search active companies by name (2-100 characters, maximum 20 results)."""
    raw_q = request.args.get("q")
    q = " ".join(raw_q.split()) if raw_q is not None else ""
    error = None
    results = []
    searched = False
    if raw_q is not None:
        if len(q) < SEARCH_MIN or len(q) > SEARCH_MAX:
            error = f"Enter between {SEARCH_MIN} and {SEARCH_MAX} characters to search."
        else:
            searched = True
            pattern = like_pattern(q)
            results = db.session.execute(
                select(Company)
                .where(
                    Company.status == CompanyStatus.ACTIVE.value,
                    or_(
                        Company.display_name.ilike(pattern, escape="\\"),
                        Company.legal_name.ilike(pattern, escape="\\"),
                    ),
                )
                .order_by(func.lower(Company.display_name), Company.id)
                .limit(SEARCH_LIMIT)
            ).scalars().all()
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
    return render_template("public/company.html", company=company)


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


@bp.get("/health")
def health():
    return jsonify(status="ok", product=current_app.config["PRODUCT_NAME"])


@bp.get("/_design")
def design_preview():
    """Component gallery for checking the design system. Disabled in production."""
    if not (current_app.debug or current_app.testing):
        abort(404)
    return render_template("dev/design.html")