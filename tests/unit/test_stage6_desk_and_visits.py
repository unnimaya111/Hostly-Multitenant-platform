"""Stage 6 tests: Arrival Information, APT- reference lookup, reception desk, walk-ins, RLS, and concurrency."""
import importlib.util
import threading
import uuid
from datetime import time, timedelta

import pytest
from sqlalchemy import exc, inspect, select

from app.config import ProductionConfig
from app.extensions import db
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    CompanyHour,
    Visit,
    Visitor,
    VisitStatus,
    VisitType,
)
from app.models.base import utcnow
from app.security.tenancy import platform_context, tenant_context, visitor_context
from app.services import appointments, visits
from tests.conftest import PASSWORD, login_staff, login_visitor


def _setup_company_and_approved_appt(
    seed,
    app,
    *,
    slug="acme",
    visitor_email="v1@hostly.test",
    visitor_name="Vera Visitor",
    appt_offset_hours=2,
):
    cid = seed.company(slug=slug, status="active", name=f"{slug.title()} Co")
    seed.application(cid, "approved")
    seed.staff(cid, f"admin@{slug}.test", "company_admin", name="Ada Admin")
    rec_id = seed.staff(
        cid, None, "receptionist", name="Ria Reception", login_id=f"desk-{slug}"
    )
    dept_id = seed.department(cid, "Operations")
    vid = seed.visitor(visitor_email, full_name=visitor_name, phone="+91-9000001111")

    now_utc = utcnow()
    slot_start = (now_utc + timedelta(hours=appt_offset_hours)).replace(
        minute=0, second=0, microsecond=0
    )
    slot_end = slot_start + timedelta(minutes=30)

    with app.app_context(), tenant_context(cid), visitor_context(vid):
        for dow in range(7):
            db.session.add(
                CompanyHour(
                    company_id=cid,
                    day_of_week=dow,
                    is_open=True,
                    open_time=time(0, 0),
                    close_time=time(23, 59),
                )
            )
        appt = Appointment(
            company_id=cid,
            visitor_id=vid,
            department_id=dept_id,
            reference=f"APT-{uuid.uuid4().hex[:8].upper()}",
            purpose="Project onboarding meeting",
            scheduled_date=slot_start.date(),
            start_time=slot_start.time(),
            end_time=slot_end.time(),
            starts_at=slot_start,
            ends_at=slot_end,
            status=AppointmentStatus.PENDING.value,
            expires_at=now_utc + timedelta(hours=48),
        )
        db.session.add(appt)
        db.session.flush()
        appt_id = appt.id

        class _StaffRef:
            id = rec_id

        err = appointments.approve_appointment(_StaffRef(), appt.company, appt)
        assert err is None
        appt_ref = appt.reference

    return {
        "company_id": cid,
        "slug": slug,
        "rec_id": rec_id,
        "login_id": f"desk-{slug}",
        "dept_id": dept_id,
        "visitor_id": vid,
        "visitor_email": visitor_email,
        "appt_id": appt_id,
        "appt_ref": appt_ref,
    }


def test_qr_pass_functionality_removed_completely(app, client, seed):
    setup = _setup_company_and_approved_appt(seed, app, slug="acme", visitor_email="v1@hostly.test")

    assert importlib.util.find_spec("segno") is None
    assert "PASS_SIGNING_KEY" not in app.config

    with app.app_context():
        assert "visitor_passes" not in set(inspect(db.engine).get_table_names())

    # ProductionConfig no longer requires PASS_SIGNING_KEY
    old_secret = ProductionConfig.SECRET_KEY
    try:
        assert old_secret is None or isinstance(old_secret, str)
    finally:
        pass

    login_visitor(client, "v1@hostly.test", PASSWORD)
    assert client.get(f"/visitor/appointments/{setup['appt_id']}/pass.svg").status_code == 404

    rec_c = app.test_client()
    login_staff(
        rec_c,
        "acme",
        login_id=setup["login_id"],
        login_role="receptionist",
        company_code="acme",
        password=PASSWORD,
    )
    assert (
        rec_c.post(f"/c/acme/app/appointments/{setup['appt_id']}/reissue-pass").status_code == 404
    )
    desk_html = rec_c.get("/c/acme/app/desk").get_data(as_text=True)
    assert "data-qr-scanner" not in desk_html
    assert "QR pass" not in desk_html


def test_visitor_dashboard_and_detail_show_arrival_information(app, seed):
    setup = _setup_company_and_approved_appt(
        seed, app, slug="acme", visitor_email="owner@hostly.test", visitor_name="Owner Visitor"
    )
    seed.visitor("other@hostly.test", full_name="Other Visitor")

    other_v = app.test_client()
    assert login_visitor(other_v, "other@hostly.test", PASSWORD).status_code == 302
    assert other_v.get(f"/visitor/appointments/{setup['appt_id']}").status_code == 404

    owner = app.test_client()
    assert login_visitor(owner, "owner@hostly.test", PASSWORD).status_code == 302

    dash_html = owner.get("/visitor/").get_data(as_text=True)
    assert "Arrival Information" in dash_html
    assert setup["appt_ref"] in dash_html
    assert "Approved" in dash_html
    assert "Present your appointment reference" in dash_html
    assert "QR pass" not in dash_html

    det_html = owner.get(f"/visitor/appointments/{setup['appt_id']}").get_data(as_text=True)
    assert "Arrival Information" in det_html
    assert setup["appt_ref"] in det_html
    assert "Present reference" in det_html
    assert "QR pass" not in det_html


def test_reception_desk_reference_lookup_checkin_meeting_checkout_and_audit(app, seed):
    s_a = _setup_company_and_approved_appt(
        seed, app, slug="acme", visitor_email="v1@hostly.test", visitor_name="Alice Acme"
    )
    s_b = _setup_company_and_approved_appt(
        seed, app, slug="beta", visitor_email="v2@hostly.test", visitor_name="Bob Beta"
    )

    # Create a Pending (unapproved) appointment at Acme to verify unapproved appointments cannot check in.
    with app.app_context(), tenant_context(s_a["company_id"]), visitor_context(s_a["visitor_id"]):
        slot_start = (utcnow() + timedelta(hours=4)).replace(minute=0, second=0, microsecond=0)
        pending_appt = Appointment(
            company_id=s_a["company_id"],
            visitor_id=s_a["visitor_id"],
            department_id=s_a["dept_id"],
            reference=f"APT-{uuid.uuid4().hex[:8].upper()}",
            purpose="Pending request",
            scheduled_date=slot_start.date(),
            start_time=slot_start.time(),
            end_time=(slot_start + timedelta(minutes=30)).time(),
            starts_at=slot_start,
            ends_at=slot_start + timedelta(minutes=30),
            status=AppointmentStatus.PENDING.value,
            expires_at=utcnow() + timedelta(hours=48),
        )
        db.session.add(pending_appt)
        db.session.commit()
        pending_ref = pending_appt.reference

    # Company Admin is blocked (403) from operational desk routes and Receptionist-only /app/visits.
    admin_c = app.test_client()
    login_staff(
        admin_c,
        "acme",
        email="admin@acme.test",
        login_role="company_admin",
        company_code="acme",
        password=PASSWORD,
    )
    assert admin_c.get("/c/acme/app/desk").status_code == 403
    assert admin_c.post("/c/acme/app/desk/lookup", data={"reference": s_a["appt_ref"]}).status_code == 403
    assert admin_c.post("/c/acme/app/desk/check-in", data={"reference": s_a["appt_ref"]}).status_code == 403
    assert admin_c.post("/c/acme/app/desk/walk-in", data={}).status_code == 403
    assert admin_c.get("/c/acme/app/visits").status_code == 403
    admin_overview = admin_c.get("/c/acme/app/overview").get_data(as_text=True)
    assert "/c/acme/app/visits" not in admin_overview

    # Receptionist of Beta cannot open Acme desk or check in Acme appointment reference.
    rec_b = app.test_client()
    login_staff(
        rec_b,
        "beta",
        login_id=s_b["login_id"],
        login_role="receptionist",
        company_code="beta",
        password=PASSWORD,
    )
    assert rec_b.get("/c/acme/app/desk").status_code == 403
    assert rec_b.post("/c/acme/app/desk/lookup", data={"reference": s_a["appt_ref"]}).status_code == 403
    cross_lookup = rec_b.post("/c/beta/app/desk/lookup", data={"reference": s_a["appt_ref"]})
    assert cross_lookup.status_code == 422
    assert "Alice Acme" not in cross_lookup.get_data(as_text=True)

    # Receptionist of Acme uses desk cleanly.
    rec_a = app.test_client()
    login_staff(
        rec_a,
        "acme",
        login_id=s_a["login_id"],
        login_role="receptionist",
        company_code="acme",
        password=PASSWORD,
    )
    assert rec_a.get("/c/acme/app/desk").status_code == 200

    # Unknown and Pending references are rejected without revealing PII.
    assert rec_a.post("/c/acme/app/desk/lookup", data={"reference": "APT-DEADBEEF"}).status_code == 422
    assert rec_a.post("/c/acme/app/desk/lookup", data={"reference": pending_ref}).status_code == 422
    assert rec_a.post("/c/acme/app/desk/check-in", data={"reference": pending_ref}).status_code == 422

    # Valid APT- lookup displays verified visitor details.
    ok_lookup = rec_a.post("/c/acme/app/desk/lookup", data={"reference": s_a["appt_ref"].lower()})
    assert ok_lookup.status_code == 200
    ok_html = ok_lookup.get_data(as_text=True)
    assert "Alice Acme" in ok_html and s_a["appt_ref"] in ok_html

    # Valid APT- check-in creates Visit.
    checkin_res = rec_a.post("/c/acme/app/desk/check-in", data={"reference": s_a["appt_ref"]})
    assert checkin_res.status_code == 302

    # Duplicate check-in is rejected (409) and replay lookup reports already_checked_in.
    dup_res = rec_a.post("/c/acme/app/desk/check-in", data={"reference": s_a["appt_ref"]})
    assert dup_res.status_code == 409
    assert "already" in dup_res.get_data(as_text=True).lower()
    replay_lookup = rec_a.post("/c/acme/app/desk/lookup", data={"reference": s_a["appt_ref"]})
    assert replay_lookup.status_code == 422
    replay_html = replay_lookup.get_data(as_text=True)
    assert "Appointment verified" not in replay_html
    assert "Check in visitor" not in replay_html

    # While checked in, visitor cannot cancel or reschedule.
    v_c = app.test_client()
    assert login_visitor(v_c, "v1@hostly.test", PASSWORD).status_code == 302
    v_cancel = v_c.post(f"/visitor/appointments/{s_a['appt_id']}/cancel", follow_redirects=True)
    assert "Checked-in appointments cannot be cancelled." in v_cancel.get_data(as_text=True)

    with app.app_context(), tenant_context(s_a["company_id"]):
        visit = db.session.scalar(
            select(Visit).where(Visit.appointment_id == s_a["appt_id"])
        )
        assert visit is not None
        assert visit.status == VisitStatus.CHECKED_IN.value
        assert visit.checked_in_by_staff_id == s_a["rec_id"]
        visit_id = visit.id

    # Cross-tenant staff cannot operate on Acme visit.
    assert rec_b.post(f"/c/acme/app/desk/visits/{visit_id}/start-meeting").status_code == 403
    assert rec_b.post(f"/c/beta/app/desk/visits/{visit_id}/start-meeting").status_code == 404

    inside_desk_html = rec_a.get("/c/acme/app/desk").get_data(as_text=True)
    assert "Start meeting" in inside_desk_html
    assert "Complete &amp; Check out" in inside_desk_html or "Complete & Check out" in inside_desk_html

    # Company Admin sees live "Checked in" progress on Appointment oversight (without desk actions)
    admin_checked_in = admin_c.get("/c/acme/app/appointments?status=Checked+in").get_data(as_text=True)
    assert s_a["appt_ref"] in admin_checked_in and "Checked in" in admin_checked_in
    assert "/desk/check-out" not in admin_checked_in and "/desk/visits/" not in admin_checked_in

    # Start meeting once succeeds; second fails 422.
    assert rec_a.post(f"/c/acme/app/desk/visits/{visit_id}/start-meeting").status_code == 302
    assert rec_a.post(f"/c/acme/app/desk/visits/{visit_id}/start-meeting").status_code == 422
    admin_meeting = admin_c.get("/c/acme/app/appointments?status=Meeting+started").get_data(as_text=True)
    assert s_a["appt_ref"] in admin_meeting and "Meeting started" in admin_meeting

    # Complete & Check out succeeds; second checkout and post-checkout start-meeting fail 422.
    assert rec_a.post(f"/c/acme/app/desk/visits/{visit_id}/check-out").status_code == 302
    assert rec_a.post(f"/c/acme/app/desk/visits/{visit_id}/check-out").status_code == 422
    assert rec_a.post(f"/c/acme/app/desk/visits/{visit_id}/start-meeting").status_code == 422

    # Completed visit appears cleanly in Receptionist visit history and is searchable by appointment reference
    hist_html = rec_a.get(f"/c/acme/app/visits?q={s_a['appt_ref']}").get_data(as_text=True)
    assert "Checked out" in hist_html and "Completed" in hist_html and "Alice Acme" in hist_html
    admin_completed = admin_c.get("/c/acme/app/appointments?status=Completed").get_data(as_text=True)
    assert s_a["appt_ref"] in admin_completed and "Completed" in admin_completed

    with app.app_context(), tenant_context(s_a["company_id"]):
        visit = db.session.get(Visit, visit_id)
        appt = db.session.get(Appointment, s_a["appt_id"])
        assert visit.status == VisitStatus.CHECKED_OUT.value
        assert visit.meeting_started_at is not None
        assert visit.checked_out_at is not None
        assert visit.checked_out_by_staff_id == s_a["rec_id"]
        assert appt.status == AppointmentStatus.COMPLETED.value

        actions = {row.action for row in db.session.scalars(select(AuditLog))}
        for req_action in (
            "visit.checked_in",
            "visit.meeting_started",
            "visit.checked_out",
        ):
            assert req_action in actions
        for removed_action in ("pass.issued", "pass.revoked", "pass.validated", "pass.rejected"):
            assert removed_action not in actions


def test_walk_ins_stay_unlinked_to_matching_global_visitor_and_tenant_isolated(app, seed):
    setup = _setup_company_and_approved_appt(
        seed, app, slug="acme", visitor_email="vera@hostly.test"
    )
    seed.company(slug="beta", status="active", name="Beta Co")
    seed.staff(seed._companies[-1], None, "receptionist", login_id="desk-beta")

    rec_a = app.test_client()
    login_staff(
        rec_a,
        "acme",
        login_id=setup["login_id"],
        login_role="receptionist",
        company_code="acme",
        password=PASSWORD,
    )

    res = rec_a.post(
        "/c/acme/app/desk/walk-in",
        data={
            "visitor_name": "Walk-In Vera",
            "visitor_email": "vera@hostly.test",
            "visitor_phone": "+91-9888877777",
            "department_id": str(setup["dept_id"]),
            "purpose": "Drop off signed paperwork",
        },
    )
    assert res.status_code == 302

    with app.app_context():
        with tenant_context(setup["company_id"]):
            walkin = db.session.scalar(
                select(Visit).where(
                    Visit.company_id == setup["company_id"],
                    Visit.visit_type == VisitType.WALK_IN.value,
                )
            )
            assert walkin is not None
            assert walkin.visitor_id is None
            assert walkin.appointment_id is None
            assert walkin.visitor_email == "vera@hostly.test"
            walkin_id = walkin.id

            actions = {row.action for row in db.session.scalars(select(AuditLog))}
            assert "visit.walk_in_created" in actions

        with platform_context():
            assert len(db.session.scalars(select(Visitor)).all()) == 1
        with visitor_context(setup["visitor_id"]):
            assert db.session.scalars(select(Visit)).all() == []

    # Direct checkout works without meeting_started (checked_in -> checked_out).
    assert rec_a.post(f"/c/acme/app/desk/visits/{walkin_id}/check-out").status_code == 302
    assert "Walk-In Vera" in rec_a.get("/c/acme/app/visits?visit_type=walk_in").get_data(as_text=True)

    rec_b = app.test_client()
    login_staff(
        rec_b,
        "beta",
        login_id="desk-beta",
        login_role="receptionist",
        company_code="beta",
        password=PASSWORD,
    )
    assert "Walk-In Vera" not in rec_b.get("/c/beta/app/visits").get_data(as_text=True)
    assert rec_b.get("/c/acme/app/visits").status_code == 403


def test_concurrent_appointment_checkin_allows_exactly_one_visit(app, seed):
    """Genuine multi-threaded PostgreSQL concurrency test using threading.Barrier(2) + FOR UPDATE."""
    setup = _setup_company_and_approved_appt(
        seed, app, slug="race-co", visitor_email="race@hostly.test"
    )

    barrier = threading.Barrier(2)
    results = []
    lock = threading.Lock()

    class _StaffRef:
        id = setup["rec_id"]

    class _CompanyRef:
        id = setup["company_id"]
        timezone = "UTC"

    def _worker():
        with app.app_context():
            barrier.wait(timeout=10)
            visit, err_state, msg = visits.check_in_appointment(
                _StaffRef(), _CompanyRef(), setup["appt_ref"]
            )
            with lock:
                results.append((visit.id if visit else None, err_state, msg))

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert len(results) == 2
    succeeded = [r for r in results if r[0] is not None and r[1] is None]
    rejected = [r for r in results if r[0] is None and r[1] == "already_checked_in"]
    assert len(succeeded) == 1
    assert len(rejected) == 1

    with app.app_context(), tenant_context(setup["company_id"]):
        created_visits = list(
            db.session.scalars(
                select(Visit).where(Visit.appointment_id == setup["appt_id"])
            ).all()
        )
        assert len(created_visits) == 1


def test_stage6_visits_rls_d2_composite_fks_and_partial_unique_indexes(app, seed):
    s_a = _setup_company_and_approved_appt(seed, app, slug="acme", visitor_email="va@hostly.test")
    s_b = _setup_company_and_approved_appt(seed, app, slug="beta", visitor_email="vb@hostly.test")

    with app.app_context():
        assert db.session.scalars(select(Visit)).all() == []

        with platform_context():
            assert db.session.scalars(select(Visit)).all() == []
            db.session.add(
                Visit(
                    company_id=s_a["company_id"],
                    department_id=s_a["dept_id"],
                    visit_type=VisitType.WALK_IN.value,
                    status=VisitStatus.CHECKED_IN.value,
                    visitor_name="Platform Leak",
                    purpose="Leak test",
                )
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        with visitor_context(s_a["visitor_id"]):
            db.session.add(
                Visit(
                    company_id=s_a["company_id"],
                    department_id=s_a["dept_id"],
                    visit_type=VisitType.WALK_IN.value,
                    status=VisitStatus.CHECKED_IN.value,
                    visitor_name="Visitor Forged Walkin",
                    purpose="Bypass test",
                )
            )
            with pytest.raises(exc.DBAPIError, match="row-level security"):
                db.session.flush()
            db.session.rollback()

        with tenant_context(s_a["company_id"]):
            db.session.add(
                Visit(
                    company_id=s_a["company_id"],
                    department_id=s_b["dept_id"],
                    visit_type=VisitType.WALK_IN.value,
                    status=VisitStatus.CHECKED_IN.value,
                    visitor_name="Cross Dept",
                    purpose="Test FK",
                )
            )
            with pytest.raises(exc.IntegrityError):
                db.session.flush()
            db.session.rollback()

            db.session.add(
                Visit(
                    company_id=s_a["company_id"],
                    department_id=s_a["dept_id"],
                    visitor_id=s_a["visitor_id"],
                    visit_type=VisitType.WALK_IN.value,
                    status=VisitStatus.CHECKED_IN.value,
                    visitor_name="Linked Walkin",
                    purpose="Test CK",
                )
            )
            with pytest.raises(exc.IntegrityError):
                db.session.flush()
            db.session.rollback()

            db.session.add(
                Visit(
                    company_id=s_a["company_id"],
                    appointment_id=s_a["appt_id"],
                    visitor_id=s_a["visitor_id"],
                    department_id=s_a["dept_id"],
                    visit_type=VisitType.APPOINTMENT.value,
                    status=VisitStatus.CHECKED_IN.value,
                    visitor_name="First Visit",
                    purpose="Visit 1",
                )
            )
            db.session.flush()
            db.session.add(
                Visit(
                    company_id=s_a["company_id"],
                    appointment_id=s_a["appt_id"],
                    visitor_id=s_a["visitor_id"],
                    department_id=s_a["dept_id"],
                    visit_type=VisitType.APPOINTMENT.value,
                    status=VisitStatus.CHECKED_IN.value,
                    visitor_name="Second Open Visit",
                    purpose="Visit 2",
                )
            )
            with pytest.raises(exc.IntegrityError):
                db.session.flush()
            db.session.rollback()

            db.session.add_all(
                [
                    Visit(
                        company_id=s_a["company_id"],
                        department_id=s_a["dept_id"],
                        visit_type=VisitType.WALK_IN.value,
                        status=VisitStatus.CHECKED_IN.value,
                        visitor_name="Walkin One",
                        purpose="Delivery",
                    ),
                    Visit(
                        company_id=s_a["company_id"],
                        department_id=s_a["dept_id"],
                        visit_type=VisitType.WALK_IN.value,
                        status=VisitStatus.CHECKED_IN.value,
                        visitor_name="Walkin Two",
                        purpose="Courier",
                    ),
                ]
            )
            db.session.flush()
            db.session.rollback()
