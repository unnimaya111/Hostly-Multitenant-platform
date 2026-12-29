
import uuid

import pytest
from flask import g
from flask_migrate import upgrade
from sqlalchemy import text

from app import create_app
from app.config import TestingConfig
from app.extensions import db, limiter
from app.models import (
    ApplicationReview,
    Company,
    CompanyApplication,
    Department,
    Employee,
    PlatformManager,
    StaffUser,
    Visitor,
)
from app.models.base import utcnow
from app.security.auth import hash_password
from app.security.tenancy import platform_context, tenant_context, visitor_context

PASSWORD = "correct horse battery staple"
ALL_TABLES = (
    "audit_logs, communication_messages, communication_threads, "
    "assistant_action_confirmations, assistant_messages, "
    "assistant_conversations, assistant_usage, company_knowledge_items, "
    "job_application_updates, job_application_files, job_applications, job_vacancies, "
    "visits, visitor_notifications, appointment_history, "
    "appointments, application_response_tokens, application_reviews, application_documents, "
    "company_applications, company_holidays, company_hours, employees, departments, "
    "staff_tokens, staff_users, visitors, auth_sessions, platform_managers, companies"
)

@pytest.fixture()
def app(tmp_path):
    application = create_app("testing")
    application.config["UPLOAD_FOLDER"] = str(tmp_path / "uploads")
    return application

@pytest.fixture()
def client(app):
    return app.test_client()

@pytest.fixture(scope="session")
def _schema():
    """Build the test database from the real migrations, so migration problems fail the tests."""
    app = create_app("testing")
    with app.app_context():
        # Safety: this fixture drops every table, so it only ever runs on a database whose name
        # ends in "_test". The development database "hostly" can never be touched from here.
        database_name = db.engine.url.database or ""
        if not database_name.endswith("_test"):
            raise RuntimeError(f"Refusing to rebuild {database_name!r}: not a test database.")

        db.session.execute(text("DROP SCHEMA public CASCADE"))
        db.session.execute(text("CREATE SCHEMA public"))
        db.session.commit()
        upgrade(directory="migrations")
        db.session.remove()
        db.engine.dispose()
    yield

@pytest.fixture(scope="session")
def password_hash():
    return hash_password(PASSWORD)

class Seed:
    """Creates test records. Each call uses its own app context and returns plain ids."""

    def __init__(self, app, password_hash):
        self.app = app
        self.password_hash = password_hash
        self._owners = {}
        self._companies = []

    def _save(self, obj):
        company_id = getattr(obj, "company_id", None)
        ctx = tenant_context(company_id) if company_id is not None else platform_context()
        with self.app.app_context(), ctx:
            db.session.add(obj)
            db.session.flush()
            new_id = obj.id
            if company_id is not None:
                self._owners[new_id] = company_id
            db.session.commit()
        return new_id

    def company(self, slug="acme", status="active", name="Acme Ltd"):
        cid = self._save(Company(slug=slug, legal_name=name, display_name=name, status=status))
        self._companies.append(cid)
        return cid

    def application(self, company_id, status="pending", reference=None):
        return self._save(
            CompanyApplication(
                company_id=company_id,
                reference=reference or f"HST-{uuid.uuid4().hex[:8].upper()}",
                status=status,
                company_type="Private limited",
                industry="Software",
                business_email="office@example.test",
                country="India",
                city="Kochi",
                address="1 Example Road",
                rep_name="Asha Rep",
                rep_designation="Director",
                rep_email="asha@example.test",
                submitted_at=utcnow(),
            )
        )

    def review(self, company_id, application_id, action, message=None):
        return self._save(
            ApplicationReview(
                company_id=company_id,
                application_id=application_id,
                action=action,
                message=message,
                created_at=utcnow(),
            )
        )

    def staff(
        self,
        company_id,
        email=None,
        role="company_admin",
        status="active",
        name="Test Person",
        *,
        login_id=None,
        must_change_password=False,
    ):
        if role == "receptionist" and login_id is None:
            raw = (email.split("@", 1)[0] if email else "desk").lower()
            cleaned = "".join(ch if ch in "abcdefghijklmnopqrstuvwxyz0123456789._-" else "-" for ch in raw)
            login_id = (cleaned + "000")[:32] if len(cleaned) < 3 else cleaned[:32]
        return self._save(
            StaffUser(
                company_id=company_id,
                email=email,
                login_id=login_id,
                full_name=name,
                password_hash=self.password_hash,
                role=role,
                status=status,
                must_change_password=must_change_password,
            )
        )

    def department(self, company_id, name="Sales", active=True, description=None):
        return self._save(
            Department(company_id=company_id, name=name, is_active=active, description=description)
        )

    def employee(self, company_id, department_id, name="Eve Employee", active=True, **fields):
        return self._save(
            Employee(
                company_id=company_id,
                department_id=department_id,
                full_name=name,
                is_active=active,
                **fields,
            )
        )

    def set_active(self, model, record_id, active):
        """Change a department or employee status directly (as a maintenance task would)."""
        company_id = self._owners[record_id]
        with self.app.app_context(), tenant_context(company_id):
            db.session.get(model, record_id).is_active = active
            db.session.commit()

    def manager(self, email="pm@hostly.test"):
        return self._save(
            PlatformManager(email=email, full_name="Pat Manager", password_hash=self.password_hash)
        )

    def visitor(self, email="visitor@hostly.test", full_name="Vera Visitor", phone="+91-9000000000", status="active"):
        return self._save(
            Visitor(
                email=email,
                full_name=full_name,
                phone=phone,
                password_hash=self.password_hash,
                status=status,
            )
        )

    def read(self, fn, company_id=None, *, visitor_id=None):
        """Run a read in a specific tenant/visitor context, or platform context when both are None."""
        if company_id is not None:
            ctx = tenant_context(company_id)
        elif visitor_id is not None:
            ctx = visitor_context(visitor_id)
        else:
            ctx = platform_context()
        with self.app.app_context(), ctx:
            if company_id is not None and visitor_id is not None:
                with visitor_context(visitor_id):
                    return fn()
            return fn()

def _wipe(app):
    """Empty every table (the tables stay). Safe to call at any time on the test database."""
    with app.app_context():
        g.platform_access = True
        db.session.rollback()
        db.session.execute(text(f"TRUNCATE {ALL_TABLES} CASCADE"))
        db.session.commit()
        db.session.remove()

@pytest.fixture()
def seed(app, _schema, password_hash):
    # Clean before the test as well as after it, so one failed test (or a crashed earlier run)
    # can never leave records behind that break every test after it.
    _wipe(app)
    try:
        yield Seed(app, password_hash)
    finally:
        _wipe(app)

@pytest.fixture()
def strict_app(monkeypatch, _schema):
    """An app with rate limiting switched on (it is off in other tests). Create `seed` first."""
    monkeypatch.setattr(TestingConfig, "RATELIMIT_ENABLED", True)
    app = create_app("testing")
    limiter.reset()
    yield app
    limiter.reset()

def login_platform(client, email="pm@hostly.test", password=PASSWORD):
    return client.post("/platform/login", data={"email": email, "password": password})

def login_staff(
    client,
    slug,
    email=None,
    password=PASSWORD,
    *,
    login_id=None,
    login_role=None,
    company_code=None,
):
    data = {"password": password}
    if email is not None:
        data["email"] = email
    if login_id is not None:
        data["login_id"] = login_id
    if login_role is not None:
        data["login_role"] = login_role
    if company_code is not None:
        data["company_code"] = company_code
    return client.post(f"/c/{slug}/login", data=data)


def login_visitor(client, email="visitor@hostly.test", password=PASSWORD):
    return client.post("/visitor/login", data={"email": email, "password": password})