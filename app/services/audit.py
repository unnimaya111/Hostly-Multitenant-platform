"""Write audit log entries and map internal action codes to plain human sentences."""
from flask import has_request_context, request

from app.extensions import db
from app.models.system import AuditLog

AUDIT_ACTION_LABELS: dict[str, str] = {
    # Authentication & accounts
    "platform.login_succeeded": "Platform admin signed in",
    "platform.login_failed": "Platform admin sign-in failed",
    "platform.logout": "Platform admin signed out",
    "platform.password_changed": "Platform admin password changed",
    "staff.login_succeeded": "Staff signed in",
    "staff.login_failed": "Staff sign-in failed",
    "staff.login_blocked": "Staff sign-in blocked",
    "staff.logout": "Staff signed out",
    "staff.password_changed": "Staff password changed",
    "staff.admin_invited": "Company Admin invitation sent",
    "staff.invite_accepted": "Company Admin invitation accepted",
    "staff.invitation_activated": "Company Admin invitation accepted",
    "staff.invitation_revoked": "Company Admin invitation revoked",
    "staff.account_disabled": "Staff account disabled",
    "staff.account_enabled": "Staff account enabled",
    "staff.receptionist_created": "Receptionist account created",
    "staff.receptionist_disabled": "Receptionist account disabled",
    "staff.receptionist_enabled": "Receptionist account enabled",
    "staff.receptionist_reset_issued": "Receptionist password reset issued",
    "staff.receptionist_password_reset": "Receptionist password reset issued",
    "staff.password_reset_completed": "Staff password reset completed",
    "staff.recruitment_permission_updated": "Receptionist recruitment permission updated",
    "visitor.registered": "Visitor account created",
    "visitor.login_succeeded": "Visitor signed in",
    "visitor.login_failed": "Visitor sign-in failed",
    "visitor.logout": "Visitor signed out",
    "visitor.profile_updated": "Visitor profile updated",
    "visitor.password_changed": "Visitor password changed",
    "auth.cross_tenant_denied": "Cross-company access blocked",
    "auth.forbidden": "Unauthorised access blocked",
    # Company onboarding & status
    "company.initial_registered": "Company initial registration started",
    "application.submitted": "Company application submitted",
    "application.review_started": "Company application review started",
    "application.approved": "Company application approved",
    "application.rejected": "Company application rejected",
    "application.information_requested": "Additional information requested from company",
    "application.information_provided": "Additional company information submitted",
    "application.cancelled": "Company application cancelled",
    "application.document_downloaded": "Application document downloaded",
    "application.document_previewed": "Application document previewed",
    "company.application_submitted": "Company registration submitted for approval",
    "company.application_approved": "Company application approved",
    "company.application_rejected": "Company application rejected",
    "company.application_review_started": "Company application review started",
    "company.information_requested": "Additional information requested from company",
    "company.information_provided": "Additional company information submitted",
    "company.application_cancelled": "Company application cancelled",
    "company.suspended": "Company suspended",
    "company.reactivated": "Company reactivated",
    "company.hours_updated": "Operating hours updated",
    "company.holiday_added": "Company holiday added",
    "company.holiday_removed": "Company holiday removed",
    "company.knowledge_created": "Company knowledge item added",
    "company.knowledge_updated": "Company knowledge item updated",
    "company.knowledge_toggled": "Company knowledge item status changed",
    "knowledge.item_created": "Company knowledge item added",
    "knowledge.item_updated": "Company knowledge item updated",
    "knowledge.item_toggled": "Company knowledge item status changed",
    "company.staffing_updated": "Department staffing updated",
    "platform.manager_created": "Platform admin account created",
    "platform.manager_recovered": "Platform admin account recovered",
    "dev.demo_company_created": "Demo company seeded",
    # Directory
    "department.created": "Department added",
    "department.updated": "Department updated",
    "department.deactivated": "Department deactivated",
    "department.activated": "Department activated",
    "employee.created": "Employee record added",
    "employee.updated": "Employee details updated",
    "employee.deactivated": "Employee deactivated",
    "employee.activated": "Employee activated",
    # Appointments & visits
    "appointment.requested": "Appointment request submitted",
    "appointment.approved": "Appointment approved",
    "appointment.rejected": "Appointment rejected",
    "appointment.reschedule_requested": "Appointment reschedule requested",
    "appointment.rescheduled_by_visitor": "Appointment rescheduled by visitor",
    "appointment.cancelled_by_visitor": "Appointment cancelled by visitor",
    "appointment.not_attended": "Appointment marked not attended",
    "appointment.expired": "Pending appointment expired",
    "visit.checked_in": "Visitor checked in at reception",
    "visit.meeting_started": "Visitor meeting started",
    "visit.checked_out": "Visit completed and checked out",
    "visit.walk_in_created": "Walk-in visitor registered",
    # Recruitment
    "recruitment.vacancy_created": "Job vacancy created",
    "recruitment.vacancy_updated": "Job vacancy updated",
    "recruitment.application_submitted": "Job application received",
    "recruitment.general_cv_submitted": "General interest CV received",
    "recruitment.application_status_updated": "Application review status updated",
    "recruitment.applicant_message_sent": "Message sent to job applicant",
    "recruitment.cv_downloaded": "Applicant CV opened by authorised staff",
    "recruitment.cv_purged": "Closed CV purged after retention period",
    "recruitment.general_cv_setting_updated": "General interest CV setting updated",
    "recruitment.offer_accepted": "Recruitment offer accepted and hired",
    "recruitment.offer_declined": "Recruitment offer rejected",
    "recruitment.employee_hired": "Applicant hired into company directory",
    "recruitment.candidate_hired": "Applicant hired into company directory",
    # Communication & Assistant
    "communication.thread_started": "Human conversation started",
    "communication.message_sent": "Conversation message sent",
    "communication.thread_closed": "Conversation closed",
    "assistant.message_processed": "Assistant message handled",
    "assistant.rate_limited": "Assistant rate limit reached",
    "assistant.token_rejected": "Invalid assistant session blocked",
    "assistant.provider_disabled": "Assistant provider disabled",
    "assistant.provider_unavailable": "Assistant provider unavailable",
    "assistant.provider_error": "Assistant provider error",
    "assistant.action_proposed": "Assistant action confirmation created",
    "assistant.action_confirmed": "Assistant action confirmed",
    "assistant.action_cancelled": "Assistant action cancelled",
}

_DOMAIN_WORDS: dict[str, str] = {
    "platform": "Platform admin",
    "staff": "Staff",
    "visitor": "Visitor",
    "company": "Company",
    "department": "Department",
    "employee": "Employee",
    "appointment": "Appointment",
    "visit": "Visit",
    "recruitment": "Recruitment",
    "communication": "Conversation",
    "assistant": "Assistant",
    "auth": "Access check",
}


def humanize_audit_action(action: str | None) -> str:
    """Translate an internal dot/underscore audit action code into plain English words."""
    code = (action or "").strip()
    if not code:
        return "System event"
    mapped = AUDIT_ACTION_LABELS.get(code)
    if mapped:
        return mapped
    if "." in code:
        domain, rest = code.split(".", 1)
        domain_lbl = _DOMAIN_WORDS.get(domain.lower(), domain.replace("_", " ").capitalize())
        verb_lbl = rest.replace(".", " ").replace("_", " ").strip()
        if verb_lbl:
            return f"{domain_lbl}: {verb_lbl}"
        return domain_lbl
    cleaned = code.replace("_", " ").strip()
    return cleaned[:1].upper() + cleaned[1:]


def record(
    action: str,
    *,
    actor_audience: str | None = None,
    actor_id=None,
    company_id=None,
    target_type: str | None = None,
    target_id=None,
    detail: dict | None = None,
) -> None:
    db.session.add(
        AuditLog(
            action=action,
            actor_audience=actor_audience,
            actor_id=actor_id,
            company_id=company_id,
            target_type=target_type,
            target_id=str(target_id) if target_id else None,
            detail=detail or {},
            ip_address=request.remote_addr if has_request_context() else None,
        )
    )