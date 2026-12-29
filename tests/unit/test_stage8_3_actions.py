"""Stage 8.3 controlled visitor AI actions, confirmation persistence, concurrency, and Gemini tool tests."""
import threading
from datetime import date, time, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.ai import actions, gemini_provider
from app.ai.context import AssistantContext
from app.ai.gateway import ActionProposal
from app.extensions import db
from app.models import (
    ActionConfirmationStatus,
    Appointment,
    AppointmentStatus,
    AssistantActionConfirmation,
    AssistantMessage,
    AssistantScope,
    AuditLog,
    CompanyHoliday,
    CompanyHour,
    Department,
)
from app.models.base import utcnow
from app.security.tenancy import platform_context, tenant_context, visitor_context
from tests.conftest import PASSWORD, login_platform, login_staff, login_visitor


def _next_weekday(min_days_ahead: int = 3) -> date:
    d = date.today() + timedelta(days=min_days_ahead)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _setup_schedule(app, company_id, *, slot_capacity: int = 1, holidays=()):
    with app.app_context(), tenant_context(company_id):
        from app.models import Company

        company = db.session.get(Company, company_id)
        company.timezone = "Asia/Kolkata"
        company.slot_duration_minutes = 60
        company.pending_expiry_hours = 48
        for day in range(7):
            is_open = day < 5
            db.session.add(
                CompanyHour(
                    company_id=company_id,
                    day_of_week=day,
                    is_open=is_open,
                    open_time=time(9, 0) if is_open else None,
                    close_time=time(13, 0) if is_open else None,
                )
            )
        for dept in db.session.scalars(
            select(Department).where(Department.company_id == company_id)
        ).all():
            dept.slot_capacity = slot_capacity
        for h_date, h_name in holidays:
            db.session.add(
                CompanyHoliday(company_id=company_id, holiday_date=h_date, name=h_name)
            )
        db.session.commit()


def _csrf_token(client) -> str:
    res = client.get("/visitor/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    marker = 'data-csrf="'
    idx = html.find(marker)
    assert idx != -1
    start = idx + len(marker)
    end = html.find('"', start)
    return html[start:end]


def _extract_token(confirm_url: str) -> str:
    return confirm_url.rstrip("/").split("/")[-2]


def test_action_registry_closed_and_role_scoped(app, seed):
    co = seed.company("harbor", status="active", name="Harbor Co")
    seed.application(co, "approved")
    seed.department(co, "Sales")
    vid = seed.visitor("v_scope@hostly.test", full_name="Vera Scope")
    staff_id = seed.staff(co, "admin@harbor.test", "company_admin", name="Admin")
    pm_id = seed.manager("pm@hostly.test")

    with app.app_context():
        for scope, extra in (
            (AssistantScope.PUBLIC_SITE.value, {}),
            (AssistantScope.PUBLIC_COMPANY.value, {"company_id": co, "company_slug": "harbor", "company_name": "Harbor Co"}),
            (AssistantScope.STAFF.value, {"company_id": co, "company_slug": "harbor", "company_name": "Harbor Co", "staff_user_id": staff_id}),
            (AssistantScope.PLATFORM.value, {"platform_manager_id": pm_id}),
        ):
            ctx = AssistantContext(
                scope=scope,
                role=scope,
                role_label=scope,
                audience_key=scope,
                company_id=extra.get("company_id"),
                company_slug=extra.get("company_slug"),
                company_name=extra.get("company_name"),
                visitor_id=None,
                staff_user_id=extra.get("staff_user_id"),
                platform_manager_id=extra.get("platform_manager_id"),
                can_manage_recruitment=False,
                allowed_visibilities=(),
                persist_history=False,
                retention_days=0,
                context_tag=scope,
                can_access=(),
                cannot_access=(),
                quick_prompts=(),
                endpoint="/assistant/message",
                greeting="Hi",
            )
            assert actions.action_tool_schemas(ctx) == ()
            reply, card, refused, outcome = actions.handle_tool_proposal(
                ctx, ActionProposal(name="list_my_appointments", arguments={})
            )
            assert refused is True and outcome == "refusal" and card is None
            assert "signed-in Visitor" in reply

        v_ctx = AssistantContext(
            scope=AssistantScope.VISITOR.value,
            role="visitor",
            role_label="Visitor",
            audience_key="visitor",
            company_id=co,
            company_slug="harbor",
            company_name="Harbor Co",
            visitor_id=vid,
            staff_user_id=None,
            platform_manager_id=None,
            can_manage_recruitment=False,
            allowed_visibilities=("public", "visitor"),
            persist_history=True,
            retention_days=30,
            context_tag="Visitor · Harbor Co",
            can_access=(),
            cannot_access=(),
            quick_prompts=(),
            endpoint="/visitor/companies/harbor/assistant/message",
            greeting="Hi",
        )
        names = {t["name"] for t in actions.action_tool_schemas(v_ctx)}
        assert names == {
            "check_available_slots",
            "list_my_appointments",
            "request_appointment",
            "reschedule_appointment",
            "cancel_appointment",
        }
        for forbidden in (
            "list_my_applications",
            "approve_appointment",
            "reject_appointment",
            "check_in",
            "walk_in",
            "reset_password",
            "read_cv",
        ):
            _, card, refused, outcome = actions.handle_tool_proposal(
                v_ctx, ActionProposal(name=forbidden, arguments={})
            )
            assert refused is True and outcome == "refusal" and card is None


def test_read_only_actions_and_company_isolation(app, client, seed):
    co_a = seed.company("alpha", status="active", name="Alpha Labs")
    co_b = seed.company("beta-closed", status="suspended", name="Beta Suspended")
    seed.application(co_a, "approved")
    seed.application(co_b, "approved")
    seed.department(co_a, "Reception")
    seed.department(co_b, "Reception")
    book_day = _next_weekday(4)
    _setup_schedule(app, co_a, slot_capacity=2)
    _setup_schedule(app, co_b, slot_capacity=2)

    seed.visitor("v1@hostly.test", full_name="Visitor One")
    assert login_visitor(client, "v1@hostly.test", PASSWORD).status_code == 302
    csrf = _csrf_token(client)

    # Check slots read-only on company-scoped visitor endpoint
    res = client.post(
        "/visitor/companies/alpha/assistant/message",
        json={
            "message": (
                f'action:check_available_slots {{"department_name":"Reception","date":"{book_day.isoformat()}"}}'
            )
        },
        headers={"X-CSRFToken": csrf},
    )
    assert res.status_code == 200
    body = res.get_json()
    assert "action_card" not in body
    assert "09:00 (2 left)" in body["reply"]

    # Company-scoped assistant rejects cross-company slug attempt
    res_cross = client.post(
        "/visitor/companies/alpha/assistant/message",
        json={
            "message": (
                f'action:check_available_slots {{"company_slug":"beta-closed","department_name":"Reception","date":"{book_day.isoformat()}"}}'
            )
        },
        headers={"X-CSRFToken": csrf},
    )
    assert res_cross.status_code == 200
    assert "scoped to Alpha Labs" in res_cross.get_json()["reply"]

    # Global visitor assistant refuses suspended company
    res_susp = client.post(
        "/visitor/assistant/message",
        json={
            "message": (
                f'action:check_available_slots {{"company_slug":"beta-closed","department_name":"Reception","date":"{book_day.isoformat()}"}}'
            )
        },
        headers={"X-CSRFToken": csrf},
    )
    assert res_susp.status_code == 200
    assert "not currently accepting" in res_susp.get_json()["reply"]

    # No appointments or confirmations created during read-only calls
    with app.app_context():
        assert db.session.scalars(select(Appointment)).all() == []
        assert db.session.scalars(select(AssistantActionConfirmation)).all() == []


def test_request_reschedule_cancel_require_confirmation_and_execute_atomically(app, client, seed):
    co = seed.company("harbor", status="active", name="Harbor Works")
    seed.application(co, "approved")
    seed.department(co, "Sales")
    day1 = _next_weekday(5)
    day2 = _next_weekday(8)
    _setup_schedule(app, co, slot_capacity=2)

    vid1 = seed.visitor("v1@hostly.test", full_name="Visitor One")
    vid2 = seed.visitor("v2@hostly.test", full_name="Visitor Two")
    assert login_visitor(client, "v1@hostly.test", PASSWORD).status_code == 302
    csrf = _csrf_token(client)

    # 1. Propose request_appointment -> creates pending confirmation card, NOT an appointment
    res = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day1.isoformat()}","slot_time":"10:00","purpose":"Contract review"}}'
            )
        },
        headers={"X-CSRFToken": csrf},
    )
    assert res.status_code == 200
    data = res.get_json()
    card = data["action_card"]
    assert card["action_name"] == "request_appointment"
    assert card["expires_in_minutes"] == 15
    raw_token = _extract_token(card["confirm_url"])

    with app.app_context(), visitor_context(vid1):
        assert db.session.scalars(select(Appointment)).all() == []
        confs = db.session.scalars(select(AssistantActionConfirmation)).all()
        assert len(confs) == 1
        assert confs[0].status == ActionConfirmationStatus.PENDING.value
        assert raw_token not in confs[0].token_hash
        # Raw confirmation token is never persisted in chat messages or audit details
        msgs = db.session.scalars(select(AssistantMessage)).all()
        assert all(raw_token not in m.content for m in msgs)
        audits = db.session.scalars(select(AuditLog)).all()
        assert all(raw_token not in str(a.detail) for a in audits)

    # CSRF is explicitly enforced when WTF_CSRF_ENABLED is active
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        assert client.post(card["confirm_url"]).status_code == 400
        assert client.post(card["cancel_url"]).status_code == 400
        csrf_live = _csrf_token(client)
        assert (
            client.post(
                card["confirm_url"].replace("confirm", "nonexistent"),
                headers={"X-CSRFToken": csrf_live},
            ).status_code
            == 404
        )
    finally:
        app.config["WTF_CSRF_ENABLED"] = False

    # Cross-user denial: Visitor 2 (separate session) cannot confirm or cancel Visitor 1's token
    client2 = app.test_client()
    assert login_visitor(client2, "v2@hostly.test", PASSWORD).status_code == 302
    csrf2 = _csrf_token(client2)
    assert client2.post(card["confirm_url"], headers={"X-CSRFToken": csrf2}).status_code == 404
    assert client2.post(card["cancel_url"], headers={"X-CSRFToken": csrf2}).status_code == 404

    # Visitor 1 confirms -> creates Pending appointment and marks confirmation confirmed
    confirm_res = client.post(card["confirm_url"], headers={"X-CSRFToken": csrf})
    assert confirm_res.status_code == 200
    c_body = confirm_res.get_json()
    assert c_body["status"] == "confirmed"
    appt_ref = c_body["appointment"]["reference"]

    # Replay fails with 409
    replay_res = client.post(card["confirm_url"], headers={"X-CSRFToken": csrf})
    assert replay_res.status_code == 409

    # List my appointments via FakeAIProvider natural prompt shows the booked appointment
    list_res = client.post(
        "/visitor/assistant/message",
        json={"message": "List my appointments"},
        headers={"X-CSRFToken": csrf},
    )
    assert list_res.status_code == 200
    assert appt_ref in list_res.get_json()["reply"]

    # 2. Reschedule proposal -> confirm
    resched_msg = client.post(
        "/visitor/assistant/message",
        json={
            "message": (
                f'action:reschedule_appointment {{"reference":"{appt_ref}","date":"{day2.isoformat()}","slot_time":"11:00"}}'
            )
        },
        headers={"X-CSRFToken": csrf},
    )
    assert resched_msg.status_code == 200
    rcard = resched_msg.get_json()["action_card"]
    rconf = client.post(rcard["confirm_url"], headers={"X-CSRFToken": csrf})
    assert rconf.status_code == 200

    with app.app_context(), visitor_context(vid1):
        appt = db.session.scalar(select(Appointment).where(Appointment.reference == appt_ref))
        assert appt is not None
        assert appt.scheduled_date == day2
        assert appt.start_time == time(11, 0)

    # 3. Cancel proposal -> clicking Cancel button leaves appointment untouched; Confirm afterwards returns 409
    cancel_msg1 = client.post(
        "/visitor/assistant/message",
        json={"message": f"Cancel appointment {appt_ref}"},
        headers={"X-CSRFToken": csrf},
    )
    ccard1 = cancel_msg1.get_json()["action_card"]
    abort_res = client.post(ccard1["cancel_url"], headers={"X-CSRFToken": csrf})
    assert abort_res.status_code == 200
    assert client.post(ccard1["confirm_url"], headers={"X-CSRFToken": csrf}).status_code == 409

    # 4. Propose cancel again -> confirm cancels the appointment
    cancel_msg2 = client.post(
        "/visitor/assistant/message",
        json={"message": f"Cancel appointment {appt_ref}"},
        headers={"X-CSRFToken": csrf},
    )
    ccard2 = cancel_msg2.get_json()["action_card"]
    exec_cancel = client.post(ccard2["confirm_url"], headers={"X-CSRFToken": csrf})
    assert exec_cancel.status_code == 200

    with app.app_context(), visitor_context(vid1):
        appt = db.session.scalar(select(Appointment).where(Appointment.reference == appt_ref))
        assert appt.status == AppointmentStatus.CANCELLED.value
        assert vid2 is not None


def test_confirmation_expiry_stale_state_and_slot_conflict(app, client, seed):
    co = seed.company("harbor", status="active", name="Harbor")
    seed.application(co, "approved")
    seed.department(co, "Sales")
    day1 = _next_weekday(6)
    day2 = _next_weekday(9)
    _setup_schedule(app, co, slot_capacity=1)

    v1 = seed.visitor("v1@hostly.test", full_name="Visitor One")
    seed.visitor("v2@hostly.test", full_name="Visitor Two")
    assert login_visitor(client, "v1@hostly.test", PASSWORD).status_code == 302
    csrf1 = _csrf_token(client)

    # 1. Expired confirmation returns 409 without executing
    res = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day1.isoformat()}","slot_time":"09:00","purpose":"Demo"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    card_exp = res.get_json()["action_card"]
    with app.app_context(), visitor_context(v1):
        conf = db.session.scalar(
            select(AssistantActionConfirmation).where(
                AssistantActionConfirmation.visitor_id == v1
            )
        )
        past = utcnow() - timedelta(minutes=20)
        conf.created_at = past - timedelta(minutes=15)
        conf.expires_at = past
        db.session.commit()

    exp_res = client.post(card_exp["confirm_url"], headers={"X-CSRFToken": csrf1})
    assert exp_res.status_code == 409
    assert "expired" in exp_res.get_json()["error"].lower()
    with app.app_context(), visitor_context(v1):
        assert db.session.scalars(select(Appointment)).all() == []

    # 2. Slot capacity filled between proposal and confirmation -> fails cleanly with 409
    res_race = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day1.isoformat()}","slot_time":"10:00","purpose":"Meeting"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    card_race = res_race.get_json()["action_card"]

    client2 = app.test_client()
    assert login_visitor(client2, "v2@hostly.test", PASSWORD).status_code == 302
    csrf2 = _csrf_token(client2)
    res_v2 = client2.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day1.isoformat()}","slot_time":"10:00","purpose":"Other"}}'
            )
        },
        headers={"X-CSRFToken": csrf2},
    )
    assert client2.post(res_v2.get_json()["action_card"]["confirm_url"], headers={"X-CSRFToken": csrf2}).status_code == 200

    race_fail = client.post(card_race["confirm_url"], headers={"X-CSRFToken": csrf1})
    assert race_fail.status_code == 409

    # 3. Stale target_state_hash rejected if appointment changed before confirm
    res_book = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day2.isoformat()}","slot_time":"09:00","purpose":"Visit"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    conf_book = client.post(res_book.get_json()["action_card"]["confirm_url"], headers={"X-CSRFToken": csrf1})
    appt_ref = conf_book.get_json()["appointment"]["reference"]

    res_cancel_card = client.post(
        "/visitor/assistant/message",
        json={"message": f"Cancel appointment {appt_ref}"},
        headers={"X-CSRFToken": csrf1},
    )
    stale_card = res_cancel_card.get_json()["action_card"]

    # Mutate appointment status under tenant context before visitor clicks confirm
    with app.app_context(), tenant_context(co):
        appt = db.session.scalar(select(Appointment).where(Appointment.reference == appt_ref))
        appt.status = AppointmentStatus.APPROVED.value
        db.session.commit()

    stale_res = client.post(stale_card["confirm_url"], headers={"X-CSRFToken": csrf1})
    assert stale_res.status_code == 409
    assert "changed before confirmation" in stale_res.get_json()["error"]


def test_concurrent_confirmation_replay_executes_at_most_once(app, client, seed):
    co = seed.company("harbor", status="active", name="Harbor Concurrent")
    seed.application(co, "approved")
    seed.department(co, "Sales")
    day1 = _next_weekday(7)
    # Capacity 2 ensures the FOR UPDATE lock on AssistantActionConfirmation (not slot capacity) stops replay
    _setup_schedule(app, co, slot_capacity=2)

    vid = seed.visitor("v_conc@hostly.test", full_name="Concurrent Visitor")
    assert login_visitor(client, "v_conc@hostly.test", PASSWORD).status_code == 302
    csrf = _csrf_token(client)

    res = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day1.isoformat()}","slot_time":"11:00","purpose":"Parallel check"}}'
            )
        },
        headers={"X-CSRFToken": csrf},
    )
    raw_token = _extract_token(res.get_json()["action_card"]["confirm_url"])

    barrier = threading.Barrier(2)
    results: list[int] = []
    lock = threading.Lock()

    def worker():
        with app.app_context():
            from app.models import Visitor

            v = db.session.get(Visitor, vid)
            barrier.wait(timeout=5)
            _payload, code = actions.confirm_action(v, raw_token)
            with lock:
                results.append(code)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert sorted(results) == [200, 409]
    with app.app_context(), visitor_context(vid):
        appts = db.session.scalars(select(Appointment)).all()
        assert len(appts) == 1


def test_mocked_gemini_tool_proposal_and_non_visitor_tool_rejection(app, client, seed, monkeypatch):
    co = seed.company("harbor", status="active", name="Harbor Gemini")
    seed.application(co, "approved")
    seed.department(co, "Engineering")
    seed.staff(co, "admin@harbor.test", "company_admin", name="Admin")
    seed.manager("pm@hostly.test")
    day1 = _next_weekday(10)
    _setup_schedule(app, co, slot_capacity=2)
    seed.visitor("v_gem@hostly.test", full_name="Gemini Visitor")

    captured_configs = []
    calls = {"count": 0}

    class FakeModels:
        def __init__(self, mode="valid_proposal"):
            self._mode = mode

        def generate_content(self, *, model, contents, config):
            calls["count"] += 1
            captured_configs.append(config)
            usage = SimpleNamespace(
                prompt_token_count=320,
                candidates_token_count=45,
                thoughts_token_count=10,
            )
            if self._mode == "bad_args":
                return SimpleNamespace(
                    usage_metadata=usage,
                    function_calls=[SimpleNamespace(name="request_appointment", args="not-a-dict")],
                    text=None,
                )
            if self._mode == "unapproved":
                return SimpleNamespace(
                    usage_metadata=usage,
                    function_calls=[SimpleNamespace(name="approve_appointment", args={"reference": "APT-1"})],
                    text=None,
                )
            return SimpleNamespace(
                usage_metadata=usage,
                function_calls=[
                    SimpleNamespace(
                        name="request_appointment",
                        args={
                            "department_name": "Engineering",
                            "date": day1.isoformat(),
                            "slot_time": "10:00",
                            "purpose": "Architecture sync",
                        },
                    )
                ],
                text="",
            )

    current_mode = {"value": "valid_proposal"}
    monkeypatch.setattr(
        gemini_provider,
        "_default_client_factory",
        lambda api_key, timeout_ms: SimpleNamespace(models=FakeModels(current_mode["value"])),
    )

    app.config["ASSISTANT_PROVIDER"] = "gemini"
    app.config["GEMINI_LIVE_ENABLED"] = True
    app.config["GEMINI_API_KEY"] = "test-fake-key-only"
    app.config["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

    try:
        assert login_visitor(client, "v_gem@hostly.test", PASSWORD).status_code == 302
        csrf = _csrf_token(client)

        # 1. Valid Gemini tool proposal disables AFC and sends only the 5 visitor declarations
        res = client.post(
            "/visitor/companies/harbor/assistant/message",
            json={"message": f"Book Engineering on {day1.isoformat()} at 10:00"},
            headers={"X-CSRFToken": csrf},
        )
        assert res.status_code == 200
        body = res.get_json()
        assert body["action_card"]["action_name"] == "request_appointment"
        cfg = captured_configs[-1]
        assert cfg.automatic_function_calling.disable is True
        assert len(cfg.tools[0].function_declarations) == 5

        # Confirming executes without any extra Gemini API calls
        count_before_confirm = calls["count"]
        confirm_res = client.post(body["action_card"]["confirm_url"], headers={"X-CSRFToken": csrf})
        assert confirm_res.status_code == 200
        assert calls["count"] == count_before_confirm

        # 2. Unapproved Gemini tool call refused cleanly without creating confirmations
        current_mode["value"] = "unapproved"
        res_unapproved = client.post(
            "/visitor/companies/harbor/assistant/message",
            json={"message": "Approve my appointment"},
            headers={"X-CSRFToken": csrf},
        )
        assert res_unapproved.status_code == 200
        assert res_unapproved.get_json()["role"] == "refusal"

        # 3. Malformed Gemini tool args handled safely (503 invalid_tool_args)
        current_mode["value"] = "bad_args"
        res_bad = client.post(
            "/visitor/companies/harbor/assistant/message",
            json={"message": f"Book Engineering on {day1.isoformat()} at 10:00"},
            headers={"X-CSRFToken": csrf},
        )
        assert res_bad.status_code == 503
        assert res_bad.get_json()["error_code"] == "invalid_tool_args"

        # 4. Non-visitor scopes (staff / platform / public) never send tools & reject unexpected function_calls
        current_mode["value"] = "valid_proposal"
        staff_c = app.test_client()
        assert login_staff(staff_c, "harbor", email="admin@harbor.test", password=PASSWORD).status_code == 302
        res_staff = staff_c.post(
            "/c/harbor/app/assistant/message",
            json={"message": "Book appointment"},
        )
        # Grounded 0-passage fallback skips Gemini cleanly (200 without action_card) OR rejects tool_call (503)
        assert res_staff.status_code in (200, 503)
        if res_staff.status_code == 200:
            assert "action_card" not in res_staff.get_json()
        else:
            assert res_staff.get_json()["error_code"] == "unauthorized_tool"

        pm_client = app.test_client()
        assert login_platform(pm_client, "pm@hostly.test", PASSWORD).status_code == 302
        assert pm_client.post(body["action_card"]["confirm_url"]).status_code in (302, 400, 401)
    finally:
        app.config["ASSISTANT_PROVIDER"] = "fake"
        app.config["GEMINI_LIVE_ENABLED"] = False
        app.config["GEMINI_API_KEY"] = None


def test_audit_bug_regressions_edge_cases_and_session_expiry(app, client, seed, monkeypatch):
    """Cover audit findings A-N: transaction expiry/visit safety, filters, no-store, headers & multi-tool."""
    from datetime import UTC, datetime

    from app.models import CompanyKnowledgeItem, Visit, VisitStatus
    from app.services import appointments

    co_a = seed.company("harbor", status="active", name="Harbor One")
    co_b = seed.company("summit", status="active", name="Summit Two")
    seed.application(co_a, "approved")
    seed.application(co_b, "approved")
    dept_a = seed.department(co_a, "Sales")
    dept_b = seed.department(co_b, "Support")
    staff_a = seed.staff(co_a, "admin@harbor.test", "company_admin", name="Ada Admin")
    staff_b = seed.staff(co_b, "admin@summit.test", "company_admin", name="Bob Admin")
    pm_id = seed.manager("pm2@hostly.test")

    day1 = _next_weekday(5)
    day2 = _next_weekday(7)
    day3 = _next_weekday(9)
    _setup_schedule(app, co_a, slot_capacity=1)
    _setup_schedule(app, co_b, slot_capacity=2)

    v1 = seed.visitor("v_edge1@hostly.test", full_name="Edge One")
    seed.visitor("v_edge2@hostly.test", full_name="Edge Two")
    assert login_visitor(client, "v_edge1@hostly.test", PASSWORD).status_code == 302
    csrf1 = _csrf_token(client)

    # C & D: Reject unknown parameter keys and malformed argument types
    res_unknown_key = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day1.isoformat()}","slot_time":"09:00","purpose":"Meet","visitor_id":"forged"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    assert res_unknown_key.status_code == 200
    assert "Unsupported parameters" in res_unknown_key.get_json()["reply"]
    assert "action_card" not in res_unknown_key.get_json()

    res_bad_type = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day1.isoformat()}","slot_time":"09:00","purpose":12345}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    assert res_bad_type.status_code == 200
    assert "must be text" in res_bad_type.get_json()["reply"]

    # Create one pending appointment at Harbor A and one at Summit B
    res_book_a = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day1.isoformat()}","slot_time":"09:00","purpose":"Harbor visit"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    conf_a = client.post(res_book_a.get_json()["action_card"]["confirm_url"], headers={"X-CSRFToken": csrf1})
    assert conf_a.status_code == 200
    assert conf_a.headers.get("Cache-Control") == "no-store"
    ref_a = conf_a.get_json()["appointment"]["reference"]

    res_book_b = client.post(
        "/visitor/companies/summit/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Support","date":"{day1.isoformat()}","slot_time":"10:00","purpose":"Summit visit"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    conf_b = client.post(res_book_b.get_json()["action_card"]["confirm_url"], headers={"X-CSRFToken": csrf1})
    assert conf_b.status_code == 200
    ref_b = conf_b.get_json()["appointment"]["reference"]

    # E: Company-scoped assistant rejects cross-company reschedule & cancel
    res_cross_resched = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:reschedule_appointment {{"reference":"{ref_b}","date":"{day2.isoformat()}","slot_time":"11:00"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    assert "belongs to another company" in res_cross_resched.get_json()["reply"]
    res_cross_cancel = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": f"Cancel appointment {ref_b}"},
        headers={"X-CSRFToken": csrf1},
    )
    assert "belongs to another company" in res_cross_cancel.get_json()["reply"]

    # A: Appointment pending expiry between proposal and confirm must NOT commit confirmation as confirmed
    res_cancel_exp_appt = client.post(
        "/visitor/assistant/message",
        json={"message": f"Cancel appointment {ref_a}"},
        headers={"X-CSRFToken": csrf1},
    )
    exp_appt_card = res_cancel_exp_appt.get_json()["action_card"]
    exp_appt_tok = _extract_token(exp_appt_card["confirm_url"])

    with app.app_context(), tenant_context(co_a):
        appt_a = db.session.scalar(select(Appointment).where(Appointment.reference == ref_a))
        appt_a.expires_at = utcnow() - timedelta(minutes=5)
        db.session.commit()

    exp_appt_res = client.post(exp_appt_card["confirm_url"], headers={"X-CSRFToken": csrf1})
    assert exp_appt_res.status_code == 409
    assert exp_appt_res.headers.get("Cache-Control") == "no-store"
    assert "expired" in exp_appt_res.get_json()["error"].lower()

    with app.app_context(), visitor_context(v1):
        from app.security.auth import hash_token

        conf_row = db.session.scalar(
            select(AssistantActionConfirmation).where(
                AssistantActionConfirmation.token_hash == hash_token(exp_appt_tok)
            )
        )
        assert conf_row is not None
        assert conf_row.status == ActionConfirmationStatus.EXPIRED.value
        assert conf_row.resolved_at is not None

    # A2: Appointment expiring during the service-level confirmation check
    race_book = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day2.isoformat()}","slot_time":"09:00","purpose":"Expiry race test"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    race_book_confirm = client.post(
        race_book.get_json()["action_card"]["confirm_url"],
        headers={"X-CSRFToken": csrf1},
    )
    assert race_book_confirm.status_code == 200
    race_ref = race_book_confirm.get_json()["appointment"]["reference"]

    race_proposal = client.post(
        "/visitor/assistant/message",
        json={"message": f"Cancel appointment {race_ref}"},
        headers={"X-CSRFToken": csrf1},
    )
    race_card = race_proposal.get_json()["action_card"]
    race_token = _extract_token(race_card["confirm_url"])

    original_expire = appointments._expire_if_due
    expiry_calls = {"count": 0}

    def expire_on_second_check(appt, company, *, now_utc):
        expiry_calls["count"] += 1
        if expiry_calls["count"] == 2:
            appt.expires_at = utcnow() - timedelta(minutes=1)
        return original_expire(appt, company, now_utc=now_utc)

    monkeypatch.setattr(appointments, "_expire_if_due", expire_on_second_check)
    race_response = client.post(
        race_card["confirm_url"],
        headers={"X-CSRFToken": csrf1},
    )
    assert expiry_calls["count"] == 2
    assert race_response.status_code == 409
    assert "expired" in race_response.get_json()["error"].lower()

    with app.app_context(), tenant_context(co_a):
        race_appt = db.session.scalar(
            select(Appointment).where(Appointment.reference == race_ref)
        )
        assert race_appt.status == AppointmentStatus.CANCELLED.value
        assert race_appt.decision_reason == "Cancelled (expired)"

    with app.app_context(), visitor_context(v1):
        race_conf = db.session.scalar(
            select(AssistantActionConfirmation).where(
                AssistantActionConfirmation.token_hash == hash_token(race_token)
            )
        )
        assert race_conf is not None
        assert race_conf.status == ActionConfirmationStatus.EXPIRED.value
        assert race_conf.resolved_at is not None

    monkeypatch.setattr(appointments, "_expire_if_due", original_expire)

    # B: Appointment checked in (Visit created while status remains Approved) cannot be modified on confirm
    with app.app_context(), tenant_context(co_b):
        appt_b = db.session.scalar(select(Appointment).where(Appointment.reference == ref_b))
        appt_b.status = AppointmentStatus.APPROVED.value
        appt_b.expires_at = None
        db.session.commit()

    res_cancel_visit = client.post(
        "/visitor/assistant/message",
        json={"message": f"Cancel appointment {ref_b}"},
        headers={"X-CSRFToken": csrf1},
    )
    visit_card = res_cancel_visit.get_json()["action_card"]

    with app.app_context(), tenant_context(co_b):
        appt_b = db.session.scalar(select(Appointment).where(Appointment.reference == ref_b))
        db.session.add(
            Visit(
                company_id=co_b,
                appointment_id=appt_b.id,
                visitor_id=v1,
                visitor_name="Edge One",
                visit_type="appointment",
                department_id=dept_b,
                purpose=appt_b.purpose,
                status=VisitStatus.CHECKED_IN.value,
                checked_in_by_staff_id=staff_b,
                checked_in_at=utcnow(),
            )
        )
        db.session.commit()

    visit_fail = client.post(visit_card["confirm_url"], headers={"X-CSRFToken": csrf1})
    assert visit_fail.status_code == 409
    assert "checked-in" in visit_fail.get_json()["error"].lower()

    # G: Reschedule validation failure at confirm time (slot fills after proposal)
    res_req3 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day2.isoformat()}","slot_time":"09:00","purpose":"Book before resched"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    book3_res = client.post(res_req3.get_json()["action_card"]["confirm_url"], headers={"X-CSRFToken": csrf1})
    ref_c = book3_res.get_json()["appointment"]["reference"]

    res_resched_card = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:reschedule_appointment {{"reference":"{ref_c}","date":"{day3.isoformat()}","slot_time":"11:00"}}'
            )
        },
        headers={"X-CSRFToken": csrf1},
    )
    resched_card = res_resched_card.get_json()["action_card"]

    client2 = app.test_client()
    assert login_visitor(client2, "v_edge2@hostly.test", PASSWORD).status_code == 302
    csrf2 = _csrf_token(client2)
    r2 = client2.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": (
                f'action:request_appointment {{"department_name":"Sales","date":"{day3.isoformat()}","slot_time":"11:00","purpose":"Take slot"}}'
            )
        },
        headers={"X-CSRFToken": csrf2},
    )
    assert client2.post(r2.get_json()["action_card"]["confirm_url"], headers={"X-CSRFToken": csrf2}).status_code == 200

    resched_fail = client.post(resched_card["confirm_url"], headers={"X-CSRFToken": csrf1})
    assert resched_fail.status_code == 409
    assert resched_fail.headers.get("Cache-Control") == "no-store"

    # F: cancel_action on an expired token returns 409 and marks expired
    res_cancel_exp_tok = client.post(
        "/visitor/assistant/message",
        json={"message": f"Cancel appointment {ref_c}"},
        headers={"X-CSRFToken": csrf1},
    )
    exp_tok_card = res_cancel_exp_tok.get_json()["action_card"]
    exp_tok_raw = _extract_token(exp_tok_card["cancel_url"])
    with app.app_context(), visitor_context(v1):
        from app.security.auth import hash_token

        row = db.session.scalar(
            select(AssistantActionConfirmation).where(
                AssistantActionConfirmation.token_hash == hash_token(exp_tok_raw)
            )
        )
        past = utcnow() - timedelta(minutes=20)
        row.created_at = past - timedelta(minutes=15)
        row.expires_at = past
        db.session.commit()

    exp_cancel_res = client.post(exp_tok_card["cancel_url"], headers={"X-CSRFToken": csrf1})
    assert exp_cancel_res.status_code == 409
    assert exp_cancel_res.headers.get("Cache-Control") == "no-store"

    # K: >15 appointments with recent history and older active + overdue Pending (SQL filtering before limit)
    with app.app_context(), tenant_context(co_a), visitor_context(v1):
        from app.models import Appointment as ApptModel

        # Insert 17 newer completed appointments and 1 overdue pending appointment
        for idx in range(17):
            d_hist = day3 + timedelta(days=idx + 10)
            st = time(10, 0)
            et = time(11, 0)
            db.session.add(
                ApptModel(
                    company_id=co_a,
                    visitor_id=v1,
                    department_id=dept_a,
                    reference=f"APT-HIST{idx:04d}",
                    purpose="History row",
                    scheduled_date=d_hist,
                    start_time=st,
                    end_time=et,
                    starts_at=datetime.combine(d_hist, st, tzinfo=UTC),
                    ends_at=datetime.combine(d_hist, et, tzinfo=UTC),
                    status=AppointmentStatus.COMPLETED.value,
                )
            )
        d_over = day3 + timedelta(days=30)
        db.session.add(
            ApptModel(
                company_id=co_a,
                visitor_id=v1,
                department_id=dept_a,
                reference="APT-OVERDUE1",
                purpose="Overdue row",
                scheduled_date=d_over,
                start_time=time(11, 0),
                end_time=time(12, 0),
                starts_at=datetime.combine(d_over, time(11, 0), tzinfo=UTC),
                ends_at=datetime.combine(d_over, time(12, 0), tzinfo=UTC),
                status=AppointmentStatus.PENDING.value,
                expires_at=utcnow() - timedelta(minutes=10),
            )
        )
        db.session.commit()

    list_active = client.post(
        "/visitor/assistant/message",
        json={"message": 'action:list_my_appointments {"status":"active"}'},
        headers={"X-CSRFToken": csrf1},
    )
    assert list_active.status_code == 200
    active_reply = list_active.get_json()["reply"]
    assert ref_c in active_reply
    assert "Sales" in active_reply
    assert "APT-OVERDUE1" not in active_reply

    list_hist = client.post(
        "/visitor/assistant/message",
        json={"message": 'action:list_my_appointments {"status":"history"}'},
        headers={"X-CSRFToken": csrf1},
    )
    assert "Cancelled (expired)" in list_hist.get_json()["reply"]

    # I: Explicit verification of all 6 Stage 8.3 audit event categories & no-store on cancel/404
    res_cancel_ok = client.post(
        "/visitor/assistant/message",
        json={"message": f"Cancel appointment {ref_c}"},
        headers={"X-CSRFToken": csrf1},
    )
    cancel_ok_res = client.post(
        res_cancel_ok.get_json()["action_card"]["cancel_url"],
        headers={"X-CSRFToken": csrf1},
    )
    assert cancel_ok_res.status_code == 200
    assert cancel_ok_res.headers.get("Cache-Control") == "no-store"

    with app.app_context():
        with platform_context(pm_id):
            audit_actions = set(db.session.scalars(select(AuditLog.action)).all())
        with tenant_context(co_a):
            audit_actions |= set(db.session.scalars(select(AuditLog.action)).all())
        for expected in (
            "assistant.action_read",
            "assistant.action_proposed",
            "assistant.action_confirmed",
            "assistant.action_cancelled",
            "assistant.action_rejected",
            "assistant.action_expired",
        ):
            assert expected in audit_actions

    # J & N: Session expiry JSON 401 + Cache-Control: no-store
    anon_c = app.test_client()
    r401_confirm = anon_c.post(exp_tok_card["confirm_url"], headers={"Accept": "application/json"})
    assert r401_confirm.status_code == 401
    assert r401_confirm.headers.get("Cache-Control") == "no-store"
    assert r401_confirm.get_json()["status"] == "unauthenticated"

    r401_cancel = anon_c.post(exp_tok_card["cancel_url"], headers={"Accept": "application/json"})
    assert r401_cancel.status_code == 401
    assert r401_cancel.headers.get("Cache-Control") == "no-store"

    r401_msg = anon_c.post(
        "/visitor/assistant/message",
        json={"message": "hello"},
        headers={"Accept": "application/json"},
    )
    assert r401_msg.status_code == 401
    assert r401_msg.headers.get("Cache-Control") == "no-store"
    # Legacy non-JSON callers still redirect to visitor login cleanly
    assert anon_c.post("/visitor/assistant/message", json={"message": "hello"}).status_code == 302

    # L & M: Gemini multiple function calls & non-visitor unauthorized_tool with actual KB passages
    with app.app_context(), tenant_context(co_a):
        db.session.add(
            CompanyKnowledgeItem(
                company_id=co_a,
                title="Reception desk appointment protocol",
                content="Staff guide: receptionists check in visitors with APT references at the front desk.",
                visibility="staff_only",
                is_active=True,
                created_by_staff_id=staff_a,
            )
        )
        db.session.add(
            CompanyKnowledgeItem(
                company_id=co_a,
                title="Public appointment hours",
                content="Harbor One accepts appointment requests Monday through Friday.",
                visibility="public",
                is_active=True,
                created_by_staff_id=staff_a,
            )
        )
        db.session.commit()

    gem_mode = {"value": "multi"}

    class EdgeFakeModels:
        def generate_content(self, *, model, contents, config):
            usage = SimpleNamespace(prompt_token_count=300, candidates_token_count=35, thoughts_token_count=5)
            if gem_mode["value"] == "multi":
                assert config.automatic_function_calling.disable is True
                return SimpleNamespace(
                    usage_metadata=usage,
                    function_calls=[
                        SimpleNamespace(name="list_my_appointments", args={}),
                        SimpleNamespace(name="cancel_appointment", args={"reference": ref_c}),
                    ],
                    text="",
                )
            if gem_mode["value"] == "unauth_non_visitor":
                assert config.tools is None
                assert config.automatic_function_calling is None
                return SimpleNamespace(
                    usage_metadata=usage,
                    function_calls=[SimpleNamespace(name="request_appointment", args={"date": day3.isoformat()})],
                    text="",
                )
            return SimpleNamespace(usage_metadata=usage, function_calls=[], text="Regular grounded answer.")

    monkeypatch.setattr(
        gemini_provider,
        "_default_client_factory",
        lambda api_key, timeout_ms: SimpleNamespace(models=EdgeFakeModels()),
    )
    app.config["ASSISTANT_PROVIDER"] = "gemini"
    app.config["GEMINI_LIVE_ENABLED"] = True
    app.config["GEMINI_API_KEY"] = "test-fake-key-only"
    app.config["GEMINI_MODEL"] = "gemini-3.5-flash-lite"

    try:
        # L: Multiple tool calls rejected with 503 multiple_tool_calls
        res_multi = client.post(
            "/visitor/assistant/message",
            json={"message": "List and cancel my appointments"},
            headers={"X-CSRFToken": csrf1},
        )
        assert res_multi.status_code == 503
        assert res_multi.get_json()["error_code"] == "multiple_tool_calls"

        # 0 function calls falls back cleanly to response.text
        gem_mode["value"] = "zero"
        res_zero = client.post(
            "/visitor/companies/harbor/assistant/message",
            json={"message": "appointment hours"},
            headers={"X-CSRFToken": csrf1},
        )
        assert res_zero.status_code == 200
        assert res_zero.get_json()["reply"] == "Regular grounded answer."

        # M: Non-visitor scopes with REAL matching passages still get tools=None -> 503 unauthorized_tool
        gem_mode["value"] = "unauth_non_visitor"
        pub_res = anon_c.post("/c/harbor/public/assistant/message", json={"message": "appointment hours"})
        assert pub_res.status_code == 503
        assert pub_res.get_json()["error_code"] == "unauthorized_tool"

        staff_c = app.test_client()
        assert login_staff(staff_c, "harbor", email="admin@harbor.test", password=PASSWORD).status_code == 302
        staff_res = staff_c.post(
            "/c/harbor/app/assistant/message",
            json={"message": "Reception desk appointment protocol"},
        )
        assert staff_res.status_code == 503
        assert staff_res.get_json()["error_code"] == "unauthorized_tool"

        pm_c = app.test_client()
        assert login_platform(pm_c, "pm2@hostly.test", PASSWORD).status_code == 302
        pm_res = pm_c.post("/platform/assistant/message", json={"message": "Hostly guide"})
        assert pm_res.status_code == 503
        assert pm_res.get_json()["error_code"] == "unauthorized_tool"
    finally:
        app.config["ASSISTANT_PROVIDER"] = "fake"
        app.config["GEMINI_LIVE_ENABLED"] = False
        app.config["GEMINI_API_KEY"] = None
        assert pm_id is not None and appointments is not None
