"""Import every model module here so Alembic and SQLAlchemy can see all tables."""
from app.models.accounts import (  # noqa: F401
    AccountStatus,
    PlatformManager,
    PlatformRole,
    StaffRole,
    StaffToken,
    StaffUser,
    TokenPurpose,
    Visitor,
)
from app.models.appointments import (  # noqa: F401
    Appointment,
    AppointmentHistory,
    AppointmentStatus,
    VisitorNotification,
)
from app.models.assistant import (  # noqa: F401
    ActionConfirmationStatus,
    AssistantActionConfirmation,
    AssistantConversation,
    AssistantMessage,
    AssistantMessageRole,
    AssistantScope,
    AssistantUsage,
    CompanyKnowledgeItem,
    KnowledgeVisibility,
)
from app.models.base import TenantMixin, TimestampMixin, UUIDMixin  # noqa: F401
from app.models.communication import (  # noqa: F401
    CommunicationChannel,
    CommunicationMessage,
    CommunicationThread,
    CommunicationThreadStatus,
)
from app.models.company import (  # noqa: F401
    ApplicationDocument,
    ApplicationResponseToken,
    ApplicationReview,
    ApplicationStatus,
    Company,
    CompanyApplication,
    CompanyHoliday,
    CompanyHour,
    CompanyStatus,
    ReviewAction,
)
from app.models.directory import Department, Employee  # noqa: F401
from app.models.recruitment import (  # noqa: F401
    JobApplication,
    JobApplicationFile,
    JobApplicationUpdate,
    JobVacancy,
    RecruitmentApplicationStatus,
    RecruitmentUpdateKind,
    VacancyStatus,
)
from app.models.system import AuditLog, AuthSession  # noqa: F401
from app.models.visits import (  # noqa: F401
    Visit,
    VisitStatus,
    VisitType,
)
