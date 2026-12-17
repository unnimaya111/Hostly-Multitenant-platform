import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import exc, select

from app.extensions import db
from app.models import ApplicationDocument, AuditLog, Company, PlatformManager, StaffUser
from app.security.tenancy import platform_context


def test_database_is_postgresql(app, _schema):
    with app.app_context():
        assert db.engine.dialect.name == "postgresql"
        assert "PostgreSQL" in db.session.execute(db.text("select version()")).scalar()


def test_migrations_match_the_models(app, _schema):
    """If a model changes without a migration, this fails."""
    with app.app_context(), db.engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert compare_metadata(context, db.metadata) == []


def test_company_slug_format_is_enforced(seed):
    for bad in ("A", "-acme", "Acme", "has space", "x"):
        with pytest.raises(exc.IntegrityError):
            seed.company(slug=bad)


def test_company_status_is_limited_to_known_values(seed):
    with pytest.raises(exc.IntegrityError):
        seed.company(slug="acme", status="approved")  # that is an application status, not a company one


def test_staff_roles_exclude_employee(seed):
    company = seed.company()
    with pytest.raises(exc.IntegrityError):
        seed.staff(company, "x@acme.test", role="employee")


def test_staff_email_is_unique_per_company_ignoring_case(seed):
    a, b = seed.company("acme-a"), seed.company("acme-b")
    seed.staff(a, "Sam@acme.test")
    seed.staff(b, "sam@acme.test")  # same address in another company is fine
    with pytest.raises(exc.IntegrityError):
        seed.staff(a, "SAM@ACME.TEST")


def test_platform_manager_role_is_only_super_admin(seed, app):
    with pytest.raises(exc.IntegrityError), app.app_context():
        db.session.add(PlatformManager(email="x@y.test", full_name="X", password_hash="h", role="admin"))
        db.session.commit()


def test_platform_manager_emails_are_unique_ignoring_case(seed):
    seed.manager("Boss@hostly.test")
    with pytest.raises(exc.IntegrityError):
        seed.manager("boss@hostly.test")


def test_rejection_and_information_request_need_a_message(seed):
    company = seed.company("acme")
    application = seed.application(company, "rejected")
    for action in ("rejected", "information_requested"):
        for empty in (None, "", "   "):
            with pytest.raises(exc.IntegrityError):
                seed.review(company, application, action, empty)
    seed.review(company, application, "approved")  # other actions need no message


def test_application_belongs_to_one_company_once(seed):
    company = seed.company("acme")
    seed.application(company)
    with pytest.raises(exc.IntegrityError):
        seed.application(company)


def test_company_application_and_reviews_relationship(seed):
    company = seed.company("acme")
    application = seed.application(company, "rejected", reference="HST-REL001")
    seed.review(company, application, "submitted")
    seed.review(company, application, "rejected", "Registration certificate is unreadable.")

    def check():
        loaded = db.session.get(Company, company)
        assert loaded.application.reference == "HST-REL001"
        assert [r.action for r in loaded.application.reviews] == ["submitted", "rejected"]

    seed.read(check)


def test_document_cannot_point_at_another_companys_application(seed, app):
    a, b = seed.company("acme-a"), seed.company("acme-b")
    seed.application(a)
    app_b = seed.application(b)
    with pytest.raises(exc.IntegrityError):
        with app.app_context(), platform_context():
            db.session.add(
                ApplicationDocument(
                    company_id=a,
                    application_id=app_b,
                    doc_type="certificate",
                    original_filename="x.pdf",
                    stored_name="abc123",
                    content_type="application/pdf",
                    size_bytes=10,
                    sha256="0" * 64,
                )
            )
            db.session.commit()


def test_audit_log_cannot_be_changed_or_deleted(seed, app):
    with app.app_context(), platform_context():
        db.session.add(AuditLog(action="test.event"))
        db.session.commit()
        # No policy allows UPDATE or DELETE, so these statements touch zero rows.
        assert db.session.execute(db.text("UPDATE audit_logs SET action = 'changed'")).rowcount == 0
        assert db.session.execute(db.text("DELETE FROM audit_logs")).rowcount == 0
        db.session.commit()
        assert db.session.scalar(select(AuditLog.action)) == "test.event"


def test_review_history_is_append_only(seed, app):
    company = seed.company("acme")
    application = seed.application(company)
    seed.review(company, application, "submitted")
    with app.app_context(), platform_context():
        with pytest.raises(exc.DBAPIError, match="append-only"):
            db.session.execute(db.text("UPDATE application_reviews SET message = 'edited'"))
        db.session.rollback()
        with pytest.raises(exc.DBAPIError, match="append-only"):
            db.session.execute(db.text("DELETE FROM application_reviews"))
        db.session.rollback()


def test_staff_user_passwords_are_never_plaintext(seed):
    company = seed.company()
    seed.staff(company, "a@acme.test")
    hashed = seed.read(lambda: db.session.scalar(select(StaffUser.password_hash)))
    assert hashed.startswith("scrypt:") and "correct horse" not in hashed