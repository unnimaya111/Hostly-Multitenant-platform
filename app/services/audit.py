"""Write audit log entries. Callers commit. Never pass passwords, tokens or message text in detail."""
from flask import has_request_context, request

from app.extensions import db
from app.models.system import AuditLog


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