"""Configuration classes. Secrets and database URLs come from environment variables only.

Hostly uses PostgreSQL in every environment. There is no SQLite fallback.
"""
import os

from dotenv import load_dotenv

# Load .env before any class below reads the environment.
load_dotenv()

POSTGRES_DRIVER_PREFIX = "postgresql+psycopg://"


def normalise_database_url(url: str | None) -> str | None:
    """Return a SQLAlchemy URL that uses the psycopg 3 driver, or None if empty."""
    url = (url or "").strip()
    if not url:
        return None
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return POSTGRES_DRIVER_PREFIX + url[len(prefix):]
    return url


class Config:
    PRODUCT_NAME = "Hostly"
    SECRET_KEY = os.environ.get("SECRET_KEY")
    SQLALCHEMY_DATABASE_URI = normalise_database_url(os.environ.get("DATABASE_URL"))
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}  # noqa: RUF012
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024
    MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
    MAX_IMAGE_BYTES = 2 * 1024 * 1024
    MAX_CV_BYTES = 5 * 1024 * 1024
    ROUTE_MAX_CONTENT_LENGTHS = {  # noqa: RUF012
        "company.onboarding_complete": 15 * 1024 * 1024,
        "public.respond_info_request": 11 * 1024 * 1024,
        "visitor.apply_vacancy": 6 * 1024 * 1024,
        "visitor.apply_general": 6 * 1024 * 1024,
    }
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    RATELIMIT_STORAGE_URI = "memory://"
    ASSISTANT_PROVIDER = (os.environ.get("ASSISTANT_PROVIDER") or "fake").strip().lower()
    GEMINI_LIVE_ENABLED = (
        os.environ.get("GEMINI_LIVE_ENABLED") or "false"
    ).strip().lower() in ("1", "true", "yes", "on")
    GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip() or None
    GEMINI_MODEL = (os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
    GEMINI_TIMEOUT_SECONDS = float(os.environ.get("GEMINI_TIMEOUT_SECONDS") or 15.0)
    ASSISTANT_USER_HOURLY_LIMIT = 20
    ASSISTANT_USER_DAILY_LIMIT = 100
    ASSISTANT_COMPANY_DAILY_LIMIT = 1000
    ASSISTANT_MONTHLY_BUDGET_INR = 500.0
    # Conservative rate above Dec 2026 spot (~92.29-93.00 INR/USD) + 25% safety buffer
    ASSISTANT_USD_TO_INR = float(os.environ.get("ASSISTANT_USD_TO_INR") or 95.0)
    ASSISTANT_COST_SAFETY_MARGIN = float(os.environ.get("ASSISTANT_COST_SAFETY_MARGIN") or 1.25)
    ASSISTANT_MAX_INPUT_TOKENS = 6000
    ASSISTANT_MAX_OUTPUT_TOKENS = 500
    ASSISTANT_MAX_HISTORY_TURNS = 6
    ASSISTANT_MAX_RETRIEVAL_PASSAGES = 4
    ASSISTANT_VISITOR_RETENTION_DAYS = 30
    ASSISTANT_STAFF_RETENTION_DAYS = 90
    ASSISTANT_PLATFORM_RETENTION_DAYS = 90
    CONTACT_EMAIL = (os.environ.get("CONTACT_EMAIL") or "").strip() or None
    CONTACT_PHONE = (os.environ.get("CONTACT_PHONE") or "").strip() or None
    CONTACT_HOURS = (os.environ.get("CONTACT_HOURS") or "").strip() or None
    CONTACT_ADDRESS = (os.environ.get("CONTACT_ADDRESS") or "").strip() or None
    UPLOAD_FOLDER = (os.environ.get("UPLOAD_FOLDER") or "").strip() or None
    ML_DATA_ROOT = os.environ.get("ML_DATA_ROOT") or "data/ml"
    ML_ARTEFACT_ROOT = os.environ.get("ML_ARTEFACT_ROOT") or "ml_artefacts"
    ML_CONFIDENCE_THRESHOLD = float(os.environ.get("ML_CONFIDENCE_THRESHOLD") or 0.35)

    @classmethod
    def validate(cls) -> None:
        uri = cls.SQLALCHEMY_DATABASE_URI
        if not uri:
            raise RuntimeError(
                "DATABASE_URL is not set. Copy .env.example to .env and point it at PostgreSQL."
            )
        if not uri.startswith(POSTGRES_DRIVER_PREFIX):
            raise RuntimeError("Hostly requires PostgreSQL (postgresql+psycopg://).")


class DevelopmentConfig(Config):
    ENVIRONMENT = "development"
    DEBUG = True
    TEMPLATES_AUTO_RELOAD = True
    SEND_FILE_MAX_AGE_DEFAULT = 0
    SECRET_KEY = os.environ.get("SECRET_KEY") or "dev-only-not-for-production"


class TestingConfig(Config):
    ENVIRONMENT = "testing"
    TESTING = True
    SECRET_KEY = "test-secret"
    # A separate PostgreSQL database, so tests can never touch development data.
    SQLALCHEMY_DATABASE_URI = normalise_database_url(
        os.environ.get("TEST_DATABASE_URL")
    ) or "postgresql+psycopg://hostly_test:hostly_test@localhost:5432/hostly_test"
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False
    ASSISTANT_PROVIDER = "fake"
    GEMINI_LIVE_ENABLED = False
    GEMINI_API_KEY = None

    @classmethod
    def validate(cls) -> None:
        super().validate()
        if cls.SQLALCHEMY_DATABASE_URI == normalise_database_url(os.environ.get("DATABASE_URL")):
            raise RuntimeError("TEST_DATABASE_URL must not be the same as DATABASE_URL.")


class ProductionConfig(Config):
    ENVIRONMENT = "production"
    SESSION_COOKIE_SECURE = True
    PREFERRED_URL_SCHEME = "https"

    @classmethod
    def validate(cls) -> None:
        if not os.environ.get("SECRET_KEY"):
            raise RuntimeError("SECRET_KEY must be set in production.")
        if not os.environ.get("DATABASE_URL"):
            raise RuntimeError("DATABASE_URL must be set in production.")
        super().validate()


CONFIGS = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}