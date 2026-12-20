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
    "set_config('app.visitor_id', :visitor, true)"
)


def _params() -> dict:
    company_id = getattr(g, "tenant_id", None)
    visitor_id = getattr(g, "visitor_id", None)
    return {
        "company": str(company_id) if company_id else "",
        "platform": "on" if getattr(g, "platform_access", False) else "off",
        "visitor": str(visitor_id) if visitor_id else "",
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


def grant_platform_access() -> None:
    """Only called after a Platform Manager session has been verified."""
    g.platform_access = True
    _apply_now()


def set_visitor(visitor_id) -> None:
    """Set the signed-in global visitor id for PostgreSQL RLS."""
    g.visitor_id = visitor_id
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
def platform_context():
    previous = (getattr(g, "tenant_id", None), getattr(g, "platform_access", False))
    g.tenant_id, g.platform_access = None, True
    _apply_now()
    try:
        yield
    except BaseException:
        db.session.rollback()  # a failed statement leaves the transaction unusable
        raise
    finally:
        g.tenant_id, g.platform_access = previous
        _apply_now()