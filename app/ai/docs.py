"""Static versioned Hostly product and role guides (non-tenant documentation)."""
from dataclasses import dataclass


@dataclass(frozen=True)
class GuideEntry:
    title: str
    visibility_label: str
    audiences: tuple[str, ...]
    roles: tuple[str, ...]
    keywords: tuple[str, ...]
    content: str


HOSTLY_GUIDES: tuple[GuideEntry, ...] = (
    GuideEntry(
        title="Hostly guide",
        visibility_label="Public",
        audiences=("public_site", "public_company", "visitor", "staff", "platform"),
        roles=(),
        keywords=("hostly", "what", "does", "do", "platform", "overview", "reception", "features"),
        content=(
            "Hostly helps companies manage front-desk appointments, reception check-ins, "
            "recruitment vacancies, and visit records with strict company isolation."
        ),
    ),
    GuideEntry(
        title="Hostly guide",
        visibility_label="Public",
        audiences=("public_site", "public_company"),
        roles=(),
        keywords=("register", "company", "join", "application", "onboarding", "sign", "up"),
        content=(
            "Open the Access Portal, choose Company Login, and select Register your company. "
            "Submit your details, supporting document, and password; a Platform Manager reviews "
            "the application and posts the decision on your company status page."
        ),
    ),
    GuideEntry(
        title="Hostly guide",
        visibility_label="Public",
        audiences=("public_site", "public_company", "visitor"),
        roles=(),
        keywords=("find", "search", "directory", "companies", "visitor", "account", "portal"),
        content=(
            "Use Find a company on the home page or /companies to browse approved active companies, "
            "or open Jobs (/jobs) to view published vacancies without signing in."
        ),
    ),
    GuideEntry(
        title="Hostly guide: Visitor",
        visibility_label="Visitor",
        audiences=("visitor",),
        roles=(),
        keywords=("appointment", "book", "visit", "slot", "reschedule", "cancel", "reference", "check-in"),
        content=(
            "Choose Book a visit on your Visitor Dashboard, pick an approved company, department, and "
            "available slot. Present your APT- appointment reference at reception after approval."
        ),
    ),
    GuideEntry(
        title="Hostly guide: Vacancies & CVs",
        visibility_label="Visitor",
        audiences=("public_site", "public_company", "visitor"),
        roles=(),
        keywords=("vacancy", "vacancies", "job", "jobs", "apply", "application", "general"),
        content=(
            "To apply for a vacancy: open Jobs, browse the published vacancies, select a vacancy and click View "
            "to read its details. Click Apply on the vacancy page. You must sign in to your visitor account or "
            "register as a visitor before applying; guest applications are not allowed. Upload your CV as a PDF "
            "or DOCX file no larger than 5 MB, then submit your application. You can browse published vacancies "
            "without signing in. Companies handle submitted CVs privately, and the AI assistant cannot access CV contents."
        ),
    ),
    GuideEntry(
        title="Hostly guide: Company Admin",
        visibility_label="Role guide",
        audiences=("staff",),
        roles=("company_admin",),
        keywords=("vacancy", "vacancies", "recruitment", "manage", "knowledge", "hours", "holidays", "receptionist", "staffing"),
        content=(
            "As Company Admin you can manage Departments, Employees, Staffing, Receptionists "
            "(including granting recruitment access), Operating hours & holidays, Company knowledge items, "
            "and Vacancies in Recruitment."
        ),
    ),
    GuideEntry(
        title="Hostly guide: Receptionist",
        visibility_label="Role guide",
        audiences=("staff",),
        roles=("receptionist",),
        keywords=("check-in", "checkin", "walk-in", "walkin", "visitor", "desk", "appointment", "approve", "reject", "today"),
        content=(
            "Open Today or Reception desk, look up the visitor's APT- reference for approved appointments "
            "to confirm check-in, or register an independent walk-in visitor. Check-in, meeting start, and check-out are manual."
        ),
    ),
    GuideEntry(
        title="Hostly guide: Platform Manager",
        visibility_label="Role guide",
        audiences=("platform",),
        roles=("super_admin",),
        keywords=("approve", "approval", "reject", "review", "application", "applications", "company", "companies", "suspend", "models", "assistant"),
        content=(
            "Open Applications to review registration details and supporting documents, then Approve, "
            "Request information, or Reject with a mandatory reason. Company operational records remain isolated from platform views."
        ),
    ),
)
