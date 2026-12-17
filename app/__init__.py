"""Hostly application factory."""
import os

from flask import Flask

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

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    limiter.init_app(app)

    from app import cli, models  # noqa: F401  (models register tables with SQLAlchemy)
    from app.security import tenancy  # noqa: F401  (registers the tenant context hook)
    from app.web import company_portal, directory, errors, platform, public

    app.register_blueprint(public.bp)
    app.register_blueprint(platform.bp)
    app.register_blueprint(company_portal.bp)
    app.register_blueprint(directory.bp)
    errors.register(app)
    cli.register(app)

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    return app