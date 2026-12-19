import re

import pytest
from sqlalchemy import select

from app.cli import create_demo_company, create_platform_manager
from app.config import Config, DevelopmentConfig, ProductionConfig, TestingConfig
from app.extensions import db
from app.models import AuditLog, Company, PlatformManager, StaffUser
from app.security.tenancy import platform_context, tenant_context
from app.services import audit
from tests.conftest import login_staff

STRONG = "a long safe passphrase 42"


def _run(app, text):
    return app.test_cli_runner().invoke(create_platform_manager, input=text)


def test_creates_the_manager_with_a_hashed_password(app, seed):
    result = _run(app, f"Boss@Hostly.test\nPat Manager\n{STRONG}\n{STRONG}\n")
    assert result.exit_code == 0, result.output
    assert STRONG not in result.output
    with app.app_context(), platform_context():
        manager = db.session.scalars(select(PlatformManager)).one()
        assert manager.email == "boss@hostly.test"
        assert manager.role == "super_admin" and manager.role_label == "Platform Manager"
        assert manager.password_hash.startswith("scrypt:") and STRONG not in manager.password_hash
        assert db.session.scalar(select(AuditLog.action)) == "platform.manager_created"


def test_refuses_a_second_manager(app, seed):
    assert _run(app, f"one@hostly.test\nOne\n{STRONG}\n{STRONG}\n").exit_code == 0
    again = _run(app, f"two@hostly.test\nTwo\n{STRONG}\n{STRONG}\n")
    assert again.exit_code == 1 and "already exists" in again.output
    with app.app_context():
        assert len(db.session.scalars(select(PlatformManager)).all()) == 1


def test_rejects_a_weak_password_and_a_bad_email(app, seed):
    weak = _run(app, "a@hostly.test\nA\nshort\nshort\n")
    assert weak.exit_code == 1 and "at least 12" in weak.output
    bad = _run(app, "not-an-email\nA\n")
    assert bad.exit_code == 1 and "valid email" in bad.output
    with app.app_context():
        assert db.session.scalars(select(PlatformManager)).first() is None


# ---- create-demo-company (development only) ----

def _demo(app, *args):
    return app.test_cli_runner().invoke(create_demo_company, list(args))


def _passwords(output):
    """Read the temporary passwords the command prints: {email: password}."""
    if "Temporary development passwords" not in output:
        return {}
    shown = output.split("Temporary development passwords", 1)[1]
    return dict(re.findall(r"(\S+@demo-company\.test)\s+(\S+)", shown))


def test_demo_company_has_one_admin_and_one_receptionist_with_hashed_passwords(app, seed):
    result = _demo(app)
    assert result.exit_code == 0, result.output
    passwords = _passwords(result.output)
    assert set(passwords) == {"admin@demo-company.test", "reception@demo-company.test"}
    with app.app_context(), platform_context():
        company = db.session.scalars(select(Company)).one()
        assert company.slug == "demo-company" and company.status == "active"
        assert "development only" in company.legal_name
        logged = " ".join(str(row.detail) + row.action for row in db.session.scalars(select(AuditLog)))
        assert all(password not in logged for password in passwords.values())
    with app.app_context(), tenant_context(company.id):
        staff = {s.email: s for s in db.session.scalars(select(StaffUser))}
        assert staff["admin@demo-company.test"].role == "company_admin"
        assert staff["reception@demo-company.test"].role == "receptionist"
        assert staff["reception@demo-company.test"].login_id == "reception"
        for email, account in staff.items():
            assert account.status == "active" and account.company_id == company.id
            assert account.password_hash.startswith("scrypt:")
            assert passwords[email] not in account.password_hash


def test_demo_accounts_can_sign_in_and_land_in_their_own_workspace(app, seed):
    passwords = _passwords(_demo(app).output)
    admin = app.test_client()
    response = login_staff(admin, "demo-company", "admin@demo-company.test", passwords["admin@demo-company.test"])
    assert response.headers["Location"].endswith("/c/demo-company/app/overview")
    assert admin.get("/c/demo-company/app/overview").status_code == 200
    assert admin.get("/c/demo-company/app/today").status_code == 403  # admin is not a receptionist
    desk = app.test_client()
    response = login_staff(
        desk,
        "demo-company",
        login_id="reception",
        password=passwords["reception@demo-company.test"],
        login_role="receptionist",
    )
    assert response.headers["Location"].endswith("/c/demo-company/app/today")
    assert desk.get("/c/demo-company/app/overview").status_code == 403  # receptionist is not an admin


def test_running_it_twice_creates_no_duplicates_and_keeps_passwords(app, seed):
    first = _passwords(_demo(app).output)
    again = _demo(app)
    assert again.exit_code == 0 and "already exists" in again.output
    assert _passwords(again.output) == {}  # nothing new is shown
    with app.app_context(), platform_context():
        companies = db.session.scalars(select(Company)).all()
        assert len(companies) == 1
    with app.app_context(), tenant_context(companies[0].id):
        assert len(db.session.scalars(select(StaffUser)).all()) == 2
    client = app.test_client()
    ok = login_staff(client, "demo-company", "admin@demo-company.test", first["admin@demo-company.test"])
    assert ok.status_code == 302  # the first password still works


def test_reset_passwords_replaces_only_the_demo_passwords(app, seed):
    old = _passwords(_demo(app).output)
    new = _passwords(_demo(app, "--reset-passwords").output)
    assert set(new) == set(old) and all(new[email] != old[email] for email in old)
    with app.app_context(), platform_context():
        company_id = db.session.scalars(select(Company.id)).one()
    with app.app_context(), tenant_context(company_id):
        assert len(db.session.scalars(select(StaffUser)).all()) == 2
    assert login_staff(app.test_client(), "demo-company", "admin@demo-company.test", old["admin@demo-company.test"]).status_code == 401
    assert login_staff(app.test_client(), "demo-company", "admin@demo-company.test", new["admin@demo-company.test"]).status_code == 302


def test_each_environment_is_named_explicitly_and_an_unlabelled_config_has_no_name():
    assert DevelopmentConfig.ENVIRONMENT == "development"
    assert TestingConfig.ENVIRONMENT == "testing"
    assert ProductionConfig.ENVIRONMENT == "production"
    assert not hasattr(Config, "ENVIRONMENT")  # a new config must name itself to be trusted


@pytest.mark.parametrize("environment", ["production", "staging", "Development", "", None])
def test_demo_company_command_fails_closed_unless_development_or_testing(app, seed, environment):
    if environment is None:
        app.config.pop("ENVIRONMENT", None)  # missing marker
    else:
        app.config["ENVIRONMENT"] = environment
    result = _demo(app)
    assert result.exit_code == 1 and "only runs in development" in result.output
    with app.app_context(), platform_context():
        assert db.session.scalars(select(Company)).first() is None


def test_demo_company_command_runs_when_the_configuration_says_development(app, seed):
    app.config["ENVIRONMENT"] = "development"
    assert _demo(app).exit_code == 0


def test_a_failure_part_way_saves_nothing_at_all(app, seed, monkeypatch):
    real_record = audit.record

    def fail_on_first_account(action, **kwargs):
        if action == "dev.demo_account_created":
            raise RuntimeError("simulated failure after the company was already written")
        return real_record(action, **kwargs)

    monkeypatch.setattr(audit, "record", fail_on_first_account)
    result = _demo(app)
    assert result.exit_code == 1 and "Nothing was changed" in result.output
    assert "simulated" not in result.output and "Temporary development passwords" not in result.output
    with app.app_context(), platform_context():
        assert db.session.scalars(select(Company)).first() is None
        assert db.session.scalars(select(StaffUser)).first() is None
        assert db.session.scalars(select(AuditLog)).first() is None
    monkeypatch.undo()
    assert _demo(app).exit_code == 0  # a clean run still works afterwards


def test_demo_company_command_never_touches_a_real_company_with_the_same_address(app, seed):
    seed.company("demo-company", name="A Real Business Ltd")
    result = _demo(app)
    assert result.exit_code == 1 and "not the demo company" in result.output
    with app.app_context(), platform_context():
        assert db.session.scalars(select(StaffUser)).first() is None