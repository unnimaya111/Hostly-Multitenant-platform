"""Hostly application factory."""
import os

from flask import Flask, abort, request

from app.config import CONFIGS
from app.extensions import csrf, db, limiter, migrate

CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


def create_app(config_name: str | None = None) -> Flask:
    app = Flask(__name__)
    config_name = config_name or os.environ.get("APP_ENV", "development")
    config = CONFIGS[config_name]
    app.config.from_object(config)
    config.validate()

    @app.before_request
    def apply_route_content_limit():
        endpoint = request.endpoint or ""
        route_limits = app.config.get("ROUTE_MAX_CONTENT_LENGTHS") or {}
        limit = route_limits.get(endpoint, app.config.get("MAX_CONTENT_LENGTH"))
        request.max_content_length = limit
        if limit is not None and request.content_length is not None and request.content_length > limit:
            abort(413)

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    limiter.init_app(app)

    from app import cli, models  # noqa: F401  (models register tables with SQLAlchemy)
    from app.security import tenancy  # noqa: F401  (registers the tenant context hook)
    from app.web import company_portal, directory, errors, platform, public, visitor

    app.register_blueprint(public.bp)
    app.register_blueprint(platform.bp)
    app.register_blueprint(company_portal.bp)
    app.register_blueprint(directory.bp)
    app.register_blueprint(visitor.bp)
    errors.register(app)
    cli.register(app)

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    @app.context_processor
    def inject_assistant_context():
        from flask import g
        from sqlalchemy.exc import SQLAlchemyError

        from app.ai.context import resolve_assistant_context
        from app.models.accounts import AccountStatus
        from app.models.assistant import AssistantScope
        from app.models.company import CompanyStatus
        from app.security.permissions import get_visitor
        from app.services.recruitment import is_company_publicly_eligible

        ep = request.endpoint or ""
        try:
            if request.blueprint == "platform" and getattr(g, "platform_manager", None) is not None:
                return {"assistant_ctx": resolve_assistant_context(AssistantScope.PLATFORM.value)}
            if (
                request.blueprint in ("company", "directory")
                and getattr(g, "staff_user", None) is not None
                and getattr(g, "company", None) is not None
                and g.company.status == CompanyStatus.ACTIVE.value
                and g.staff_user.status == AccountStatus.ACTIVE.value
            ):
                return {"assistant_ctx": resolve_assistant_context(AssistantScope.STAFF.value)}
            if request.blueprint == "visitor" and getattr(g, "visitor", None) is not None:
                comp = getattr(g, "company", None)
                slug = (
                    comp.slug
                    if comp is not None and is_company_publicly_eligible(comp)
                    else None
                )
                return {
                    "assistant_ctx": resolve_assistant_context(
                        AssistantScope.VISITOR.value, company_slug=slug
                    )
                }
            if ep == "public.company_page":
                comp = getattr(g, "company", None)
                if comp is not None and is_company_publicly_eligible(comp):
                    if get_visitor() is not None:
                        return {
                            "assistant_ctx": resolve_assistant_context(
                                AssistantScope.VISITOR.value, company_slug=comp.slug
                            )
                        }
                    return {
                        "assistant_ctx": resolve_assistant_context(
                            AssistantScope.PUBLIC_COMPANY.value, company_slug=comp.slug
                        )
                    }
            if request.blueprint == "public":
                return {"assistant_ctx": resolve_assistant_context(AssistantScope.PUBLIC_SITE.value)}
        except (SQLAlchemyError, RuntimeError, ValueError):
            return {"assistant_ctx": None}
        return {"assistant_ctx": None}

    return app