"""Tenant context: which company this request may touch.

The tenant comes from the URL slug (checked against the signed-in user's session), never from a
form field. The company id is also handed to PostgreSQL on every transaction, where row level
security policies use it as a second wall behind the query filters in the application code.
"""
from contextlib import contextmanager

from flask import abort, g, has_app_context
from sqlalchemy import event, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.extensions import db
from app.models.company import Company

_SET_CONTEXT = text(
    "SELECT set_config('app.company_id', :company, true), "
    "set_config('app.is_platform', :platform, true), "
    "set_config('app.visitor_id', :visitor, true), "
    "set_config('app.staff_user_id', :staff_user, true), "
    "set_config('app.platform_manager_id', :platform_mgr, true), "
    "set_config('app.assistant_usage', :assistant_usage, true)"
)


def _params() -> dict:
    company_id = getattr(g, "tenant_id", None)
    visitor_id = getattr(g, "visitor_id", None)
    staff_user_id = getattr(g, "staff_user_id", None)
    platform_mgr_id = getattr(g, "platform_manager_id", None)
    return {
        "company": str(company_id) if company_id else "",
        "platform": "on" if getattr(g, "platform_access", False) else "off",
        "visitor": str(visitor_id) if visitor_id else "",
        "staff_user": str(staff_user_id) if staff_user_id else "",
        "platform_mgr": str(platform_mgr_id) if platform_mgr_id else "",
        "assistant_usage": "on" if getattr(g, "assistant_usage_access", False) else "off",
    }


@event.listens_for(Session, "after_begin")
def _apply_on_begin(session, transaction, connection):
    """Every new transaction starts with the current request's tenant context."""
    if has_app_context():
        connection.execute(_SET_CONTEXT, _params())


def _apply_now() -> None:
    try:
        db.session.execute(_SET_CONTEXT, _params())
    except DBAPIError:
        db.session.rollback()  # the transaction was broken by an earlier failed statement
        db.session.execute(_SET_CONTEXT, _params())


def set_tenant(company: Company) -> None:
    g.company = company
    g.tenant_id = company.id
    _apply_now()


def grant_platform_access(manager_id=None) -> None:
    """Only called after a Platform Manager session has been verified."""
    g.platform_access = True
    if manager_id is not None:
        g.platform_manager_id = manager_id
    _apply_now()


def set_visitor(visitor_id) -> None:
    """Set the signed-in global visitor id for PostgreSQL RLS."""
    g.visitor_id = visitor_id
    _apply_now()


def set_staff_user(staff_user_id) -> None:
    """Set the verified company staff user id for PostgreSQL RLS."""
    g.staff_user_id = staff_user_id
    _apply_now()


@contextmanager
def staff_context(company_id, staff_user_id):
    """Run a block as one verified company staff user under forced RLS."""
    previous = (
        getattr(g, "tenant_id", None),
        getattr(g, "platform_access", False),
        getattr(g, "staff_user_id", None),
        getattr(g, "platform_manager_id", None),
    )
    g.tenant_id, g.platform_access, g.staff_user_id, g.platform_manager_id = (
        company_id,
        False,
        staff_user_id,
        None,
    )
    _apply_now()
    try:
        yield
    except BaseException:
        db.session.rollback()
        raise
    finally:
        g.tenant_id, g.platform_access, g.staff_user_id, g.platform_manager_id = previous
        _apply_now()


@contextmanager
def assistant_usage_context():
    """Run atomic rate-limit / spending counter updates inside forced RLS."""
    previous = getattr(g, "assistant_usage_access", False)
    g.assistant_usage_access = True
    _apply_now()
    try:
        yield
    except BaseException:
        db.session.rollback()
        raise
    finally:
        g.assistant_usage_access = previous
        _apply_now()


@contextmanager
def visitor_context(visitor_id):
    """Run a block as one signed-in visitor (preserving existing tenant/platform state cleanly)."""
    previous = (
        getattr(g, "tenant_id", None),
        getattr(g, "platform_access", False),
        getattr(g, "visitor_id", None),
    )
    g.visitor_id = visitor_id
    _apply_now()
    try:
        yield
    except BaseException:
        db.session.rollback()
        raise
    finally:
        g.tenant_id, g.platform_access, g.visitor_id = previous
        _apply_now()


def resolve_company(slug: str) -> Company:
    company = db.session.execute(select(Company).where(Company.slug == slug)).scalar_one_or_none()
    if company is None:
        abort(404)
    set_tenant(company)
    return company


@contextmanager
def tenant_context(company_id):
    """Run a block as one company (used by tests and background work)."""
    previous = (getattr(g, "tenant_id", None), getattr(g, "platform_access", False))
    g.tenant_id, g.platform_access = company_id, False
    _apply_now()
    try:
        yield
    except BaseException:
        db.session.rollback()  # a failed statement leaves the transaction unusable
        raise
    finally:
        g.tenant_id, g.platform_access = previous
        _apply_now()


@contextmanager
def platform_context(manager_id=None):
    previous = (
        getattr(g, "tenant_id", None),
        getattr(g, "platform_access", False),
        getattr(g, "platform_manager_id", None),
    )
    g.tenant_id, g.platform_access = None, True
    if manager_id is not None:
        g.platform_manager_id = manager_id
    else:
        g.platform_manager_id = None
    _apply_now()
    try:
        yield
    except BaseException:
        db.session.rollback()  # a failed statement leaves the transaction unusable
        raise
    finally:
        g.tenant_id, g.platform_access, g.platform_manager_id = previous
        _apply_now()