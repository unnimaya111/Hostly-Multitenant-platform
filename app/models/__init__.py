"""Import every model module here so Alembic and SQLAlchemy can see all tables."""
from app.models.accounts import (  # noqa: F401
    AccountStatus,
    PlatformManager,
    PlatformRole,
    StaffRole,
    StaffToken,
    StaffUser,
    TokenPurpose,
)
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin  # noqa: F401
from app.models.company import (  # noqa: F401
    ApplicationDocument,
    ApplicationResponseToken,
    ApplicationReview,
    ApplicationStatus,
    Company,
    CompanyApplication,
    CompanyStatus,
    ReviewAction,
)
from app.models.directory import Department, Employee  # noqa: F401
from app.models.system import AuditLog, AuthSession  # noqa: F401