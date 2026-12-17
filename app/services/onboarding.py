"""Company onboarding rules. Step 2 only needs the status a company's login page must show."""
from sqlalchemy import select

from app.extensions import db
from app.models.company import (
    ApplicationReview,
    ApplicationStatus,
    Company,
    CompanyApplication,
    CompanyStatus,
    ReviewAction,
)


def _latest_message(application: CompanyApplication, action: ReviewAction) -> str | None:
    review = db.session.execute(
        select(ApplicationReview)
        .where(
            ApplicationReview.application_id == application.id,
            ApplicationReview.action == action.value,
        )
        .order_by(ApplicationReview.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    return review.message if review else None


def status_summary(company: Company) -> dict | None:
    """What the company's login page should tell a visitor. None means sign-in is open."""
    if company.status == CompanyStatus.ACTIVE.value:
        return None
    if company.status == CompanyStatus.SUSPENDED.value:
        return {
            "tone": "error",
            "title": "This company is suspended",
            "message": "Sign-in is paused. Contact the Hostly platform team for details.",
        }
    if company.status == CompanyStatus.CANCELLED.value:
        return {
            "tone": "error",
            "title": "This company account is closed",
            "message": "Sign-in is no longer available.",
        }
    application = company.application
    if application is None:
        return {"tone": "info", "title": "Not active yet", "message": "This company has not been approved."}
    status = application.status
    reference = application.reference
    if status == ApplicationStatus.REJECTED.value:
        return {
            "tone": "error",
            "title": "This application was not approved",
            "message": f"Application {reference}. You cannot sign in. The reason from the reviewer:",
            "reason": _latest_message(application, ReviewAction.REJECTED),
        }
    if status == ApplicationStatus.INFORMATION_REQUESTED.value:
        return {
            "tone": "info",
            "title": "More information is needed",
            "message": f"Application {reference}. The reviewer asked for:",
            "reason": _latest_message(application, ReviewAction.INFORMATION_REQUESTED),
        }
    if status == ApplicationStatus.CANCELLED.value:
        return {"tone": "error", "title": "This application was cancelled", "message": f"Application {reference}."}
    label = "is being reviewed" if status == ApplicationStatus.UNDER_REVIEW.value else "is waiting for review"
    return {
        "tone": "info",
        "title": "Your application " + label,
        "message": f"Application {reference}. Sign-in opens once the platform team approves it.",
    }