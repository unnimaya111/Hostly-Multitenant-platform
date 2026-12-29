"""Command line tools. The Platform Manager account is created here, never through the website."""
import re
import secrets

import click
from flask import Flask, current_app
from flask.cli import with_appcontext
from sqlalchemy import select

from app.extensions import db
from app.models.accounts import AccountStatus, PlatformManager, PlatformRole, StaffRole, StaffUser
from app.models.company import Company, CompanyStatus
from app.security.auth import hash_password, password_problem, revoke_subject_sessions
from app.security.tenancy import tenant_context
from app.services import audit

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@click.command("create-platform-manager")
@with_appcontext
def create_platform_manager() -> None:
    """Create the one Platform Manager (internal role super_admin). Asks for a hidden password."""
    if db.session.query(PlatformManager).first() is not None:
        click.echo("A Platform Manager account already exists. Nothing was changed.")
        raise SystemExit(1)
    email = click.prompt("Platform Manager email").strip().lower()
    if not EMAIL_PATTERN.match(email) or len(email) > 254:
        click.echo("That does not look like a valid email address.")
        raise SystemExit(1)
    full_name = click.prompt("Full name").strip()
    password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    problem = password_problem(password, email)
    if problem:
        click.echo(problem)
        raise SystemExit(1)
    manager = PlatformManager(
        email=email,
        full_name=full_name,
        password_hash=hash_password(password),
        role=PlatformRole.SUPER_ADMIN.value,
    )
    db.session.add(manager)
    db.session.flush()
    audit.record(
        "platform.manager_created",
        actor_audience="system",
        target_type="platform_manager",
        target_id=manager.id,
    )
    db.session.commit()
    click.echo(f"Platform Manager created for {email}. You can now sign in at /platform/login.")


@click.command("recover-platform-manager")
@with_appcontext
def recover_platform_manager() -> None:
    """Server CLI recovery: reset the Platform Manager password and revoke active sessions."""
    email = click.prompt("Platform Manager email").strip().lower()
    manager = db.session.execute(
        select(PlatformManager).where(PlatformManager.email == email)
    ).scalar_one_or_none()
    if manager is None:
        click.echo("No Platform Manager exists with that email address.")
        raise SystemExit(1)
    password = click.prompt("New password", hide_input=True, confirmation_prompt=True)
    problem = password_problem(password, email)
    if problem:
        click.echo(problem)
        raise SystemExit(1)
    manager.password_hash = hash_password(password)
    manager.failed_attempts = 0
    manager.locked_until = None
    revoked = revoke_subject_sessions("platform", manager.id)
    audit.record(
        "platform.manager_recovered",
        actor_audience="system",
        target_type="platform_manager",
        target_id=manager.id,
        detail={"sessions_revoked": revoked},
    )
    db.session.commit()
    click.echo(f"Password updated for {email}. Any active platform sessions were revoked.")


DEMO_SLUG = "demo-company"
DEMO_LEGAL_NAME = "Demo Company (development only)"
DEMO_ALLOWED_ENVIRONMENTS = ("development", "testing")
DEMO_ACCOUNTS = (
    ("admin@demo-company.test", "Demo Admin", StaffRole.COMPANY_ADMIN),
    ("reception@demo-company.test", "Demo Receptionist", StaffRole.RECEPTIONIST),
)


@click.command("create-demo-company")
@click.option(
    "--reset-passwords",
    is_flag=True,
    help="Give the two demo accounts new temporary passwords (use if you lost them).",
)
@with_appcontext
def create_demo_company(reset_passwords: bool) -> None:
    """Development only: create one demo company with a Company Admin and a Receptionist.

    Safe to run again. Nothing is duplicated, and existing passwords are kept
    unless --reset-passwords is given. Everything is saved in one step, or not at all.
    """
    # Fails closed: the app's own configuration must say "development" or "testing".
    # A missing, empty, unknown or "production" value is refused.
    if current_app.config.get("ENVIRONMENT") not in DEMO_ALLOWED_ENVIRONMENTS:
        click.echo("This command only runs in development. Nothing was changed.")
        raise SystemExit(1)

    lines: list[str] = []
    shown: list[tuple[str, str, str]] = []
    try:
        company = db.session.execute(
            select(Company).where(Company.slug == DEMO_SLUG)
        ).scalar_one_or_none()
        if company is not None and company.legal_name != DEMO_LEGAL_NAME:
            click.echo(f"A company with the address '{DEMO_SLUG}' already exists and is not the demo company.")
            click.echo("Nothing was changed.")
            raise SystemExit(1)
        if company is None:
            company = Company(
                slug=DEMO_SLUG,
                legal_name=DEMO_LEGAL_NAME,
                display_name="Demo Company",
                status=CompanyStatus.ACTIVE.value,
            )
            db.session.add(company)
            db.session.flush()
            audit.record("dev.demo_company_created", actor_audience="system", company_id=company.id)
            lines.append("Created the demo company.")
        else:
            lines.append("The demo company already exists.")

        # Staff rows are protected by row level security, so work inside this company's own context.
        with tenant_context(company.id):
            for email, full_name, role in DEMO_ACCOUNTS:
                account = db.session.execute(
                    select(StaffUser).where(
                        StaffUser.company_id == company.id, StaffUser.email == email
                    )
                ).scalar_one_or_none()
                if account is not None and not reset_passwords:
                    lines.append(f"  {role.value}: {email} already exists (password unchanged).")
                    continue
                password = secrets.token_urlsafe(12)
                if password_problem(password, email):  # extremely unlikely; one rule, one place
                    password = secrets.token_urlsafe(18)
                if account is None:
                    account = StaffUser(
                        company_id=company.id,
                        email=email,
                        login_id="reception" if role == StaffRole.RECEPTIONIST else None,
                        full_name=full_name,
                        password_hash=hash_password(password),
                        role=role.value,
                        status=AccountStatus.ACTIVE.value,
                    )
                    db.session.add(account)
                    action = "dev.demo_account_created"
                else:
                    if role == StaffRole.RECEPTIONIST and not account.login_id:
                        account.login_id = "reception"
                    account.password_hash = hash_password(password)
                    account.status = AccountStatus.ACTIVE.value
                    account.failed_attempts = 0
                    account.locked_until = None
                    action = "dev.demo_password_reset"
                db.session.flush()
                audit.record(
                    action,
                    actor_audience="system",
                    company_id=company.id,
                    target_type="staff_user",
                    target_id=account.id,
                )
                shown.append((role.value, email, password))
            db.session.flush()  # write everything while this company's context is still set
        db.session.commit()  # the only commit: all of it is saved together, or none of it
    except Exception as error:
        db.session.rollback()
        click.echo(f"The demo data could not be saved ({type(error).__name__}). Nothing was changed.")
        raise SystemExit(1) from error

    for line in lines:
        click.echo(line)
    if shown:
        click.echo("")
        click.echo("Temporary development passwords (shown only now, not saved anywhere):")
        for role, email, password in shown:
            click.echo(f"  {role:<14} {email}   {password}")
    click.echo("")
    click.echo(f"Sign in at /c/{DEMO_SLUG}/login")


@click.command("expire-appointments")
@with_appcontext
def expire_appointments() -> None:
    """Idempotently cancel overdue Pending appointments past each company's expiry window."""
    from app.services import appointments

    count = appointments.expire_pending_appointments()
    click.echo(f"Expired {count} overdue pending appointment(s).")


@click.command("purge-expired-cvs")
@with_appcontext
def purge_expired_cvs() -> None:
    """Idempotently delete closed CV files past the approved 90-day post-closure retention window."""
    from app.services import recruitment

    count = recruitment.purge_expired_cvs()
    click.echo(f"Purged {count} expired CV file(s).")


@click.command("backfill-receptionist-employees")
@with_appcontext
def backfill_receptionist_employees() -> None:
    """Idempotently create or link Employee directory records for existing Receptionist accounts."""
    from app.services import staff_accounts

    created, synced = staff_accounts.backfill_receptionist_employees()
    click.echo(f"Backfilled receptionist employees: {created} created, {synced} already linked/synced.")


@click.command("train-models")
@click.option(
    "--task",
    "tasks",
    multiple=True,
    help="Optional specific task name(s); defaults to all four Stage 8.5 ML tasks.",
)
@with_appcontext
def train_models(tasks: tuple[str, ...]) -> None:
    """Train, cross-validate, evaluate, and save verified scikit-learn pipelines and model cards."""
    from app.ml import clear_model_cache, train_all_tasks

    selected_tasks = tasks if tasks else None
    results = train_all_tasks(tasks=selected_tasks)
    clear_model_cache()

    failures = 0
    for item in results:
        if not item.success:
            failures += 1
            click.echo(f"[FAILED] {item.task}: {item.error}")
            continue
        click.echo(
            f"[OK] {item.task} ({item.version}): algo={item.selected_algorithm} "
            f"rows={item.dataset_size} classes={item.num_classes} "
            f"test_acc={item.test_accuracy:.4f} test_f1_macro={item.test_f1_macro:.4f} "
            f"sha256={item.model_sha256}"
        )

    if failures:
        click.echo(f"Training completed with {failures} failed task(s).")
        raise SystemExit(1)
    click.echo(f"Trained and verified {len(results)} ML task(s).")


def register(app: Flask) -> None:
    app.cli.add_command(create_platform_manager)
    app.cli.add_command(recover_platform_manager)
    app.cli.add_command(create_demo_company)
    app.cli.add_command(expire_appointments)
    app.cli.add_command(purge_expired_cvs)
    app.cli.add_command(backfill_receptionist_employees)
    app.cli.add_command(train_models)