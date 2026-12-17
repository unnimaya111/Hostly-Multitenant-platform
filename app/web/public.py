"""Public website pages, company lookup, health check and the development design preview."""
import re

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import select

from app.extensions import db, limiter
from app.models.company import Company

bp = Blueprint("public", __name__)

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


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


@bp.get("/access")
def access():
    return render_template("public/access.html")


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
    return render_template("public/access.html", company_error=True, slug=slug[:63]), 404


@bp.get("/health")
def health():
    return jsonify(status="ok", product=current_app.config["PRODUCT_NAME"])


@bp.get("/_design")
def design_preview():
    """Component gallery for checking the design system. Disabled in production."""
    if not (current_app.debug or current_app.testing):
        abort(404)
    return render_template("dev/design.html")