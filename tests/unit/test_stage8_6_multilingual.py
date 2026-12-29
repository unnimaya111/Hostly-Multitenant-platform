"""Stage 8.6 multilingual AI assistant (English, Malayalam script, Manglish) tests."""
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

import app.models.base as models_base
from app import ml
from app.ai import gemini_provider
from app.ai.context import extract_conversation_token_meta, resolve_assistant_context
from app.ai.gateway import AssistantPrompt, ModelPricing, RetrievedPassage
from app.ai.multilingual import (
    SUPPORTED_LANGUAGE_MODES,
    detect_language,
    has_malayalam_script,
    is_manglish_text,
    translate_to_canonical_query,
)
from app.extensions import db
from app.models import (
    Appointment,
    AppointmentStatus,
    AssistantScope,
    CompanyHour,
    CompanyKnowledgeItem,
    Department,
)
from app.security.tenancy import tenant_context, visitor_context
from tests.conftest import login_platform, login_staff, login_visitor


def _next_weekday(min_days_ahead: int = 3) -> date:
    d = date.today() + timedelta(days=min_days_ahead)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _setup_schedule(app, company_id, *, slot_capacity: int = 2):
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
        db.session.commit()


def _csrf_token(client, path: str = "/") -> str:
    res = client.get(path)
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    marker = 'data-csrf="'
    idx = html.find(marker)
    assert idx != -1
    start = idx + len(marker)
    end = html.find('"', start)
    return html[start:end]


def _seed_knowledge(app, company_id, items: list[tuple[str, str, str]]):
    with app.app_context(), tenant_context(company_id):
        for title, visibility, content in items:
            db.session.add(
                CompanyKnowledgeItem(
                    company_id=company_id,
                    title=title,
                    visibility=visibility,
                    content=content,
                    is_active=True,
                )
            )
        db.session.commit()


def test_language_detector_and_spelling_variations():
    assert SUPPORTED_LANGUAGE_MODES == ("auto", "en", "ml", "manglish")

    en_res = detect_language("How do I book an appointment at Harbor?", selected_mode="auto")
    assert en_res.detected_language == "en"
    assert en_res.response_language == "en"

    ml_res = detect_language("നാളെ എച്ച്ആർ ഡിപ്പാർട്ട്മെന്റിൽ സ്ലോട്ട് ഉണ്ടോ?", selected_mode="auto")
    assert ml_res.detected_language == "ml"
    assert ml_res.response_language == "ml"

    # Manglish spelling variations + mixed English-Manglish
    for sample in (
        "Enikku naale appointment venam.",
        "Enikk innu appointment venum.",
        "Tomorrow HR departmentil free slots undo?",
        "Slots indo?",
        "Booking cancel cheyyanam.",
        "Appointment reschedule cheyanam.",
        "Office parking evide aanu?",
        "Reception evida aan?",
    ):
        res = detect_language(sample, selected_mode="auto")
        assert res.detected_language in ("manglish", "mixed_manglish_en"), (
            f"Expected manglish for {sample!r}, got {res}"
        )
        assert res.response_language == "ml"
        assert is_manglish_text(sample) is True

    mixed_ml = detect_language("Harbor HR departmentൽ tomorrow appointment ഉണ്ടോ?", selected_mode="auto")
    assert mixed_ml.detected_language in ("ml", "mixed_ml_en")
    assert mixed_ml.response_language == "ml"

    # Short ambiguous follow-up inherits prior Malayalam response language
    follow = detect_language("HR department.", selected_mode="auto", prior_response_language="ml")
    assert follow.response_language == "ml"
    assert follow.ambiguous is False

    # Manual selector overrides auto detection
    assert detect_language("Hello", selected_mode="ml").response_language == "ml"
    assert detect_language("Hello", selected_mode="manglish").response_language == "ml"
    assert detect_language("Enikku appointment venam", selected_mode="en").response_language == "en"
    assert detect_language("നാളെ അപ്പോയിന്റ്മെന്റ് വേണം", selected_mode="en").response_language == "en"

    # Canonical query mapper normalizes Manglish/Malayalam terms for retrieval & action matching
    canon = translate_to_canonical_query("Enikku naale HR departmentil appointment venam")
    assert "appointment" in canon
    assert "tomorrow" in canon


def test_assistant_panel_ui_and_csp_compliance(app, client, seed):
    co = seed.company("harbor", status="active", name="Harbor Co")
    seed.application(co, "approved")

    for path in ("/", "/c/harbor"):
        html = client.get(path).get_data(as_text=True)
        assert 'id="ha-lang"' in html
        assert 'data-lang="auto"' in html
        for code, label in (("auto", "Auto"), ("en", "English"), ("ml", "മലയാളം"), ("manglish", "Manglish")):
            assert f'data-ha-lang="{code}"' in html
            assert label in html

    js_path = Path("app/static/js/assistant.js")
    js_src = js_path.read_text(encoding="utf-8")
    assert "[data-ha-lang]" in js_src
    assert "language: selectedLang" in js_src
    assert "msg.lang =" in js_src
    assert "innerHTML" not in js_src
    assert "outerHTML" not in js_src
    assert "insertAdjacentHTML" not in js_src

    css_src = Path("app/static/css/components.css").read_text(encoding="utf-8")
    assert ".ha-lang" in css_src
    assert ".ha-lang-btn" in css_src
    assert "Noto Sans Malayalam" in css_src


def test_multilingual_public_retrieval_nav_and_mode_continuity(app, client, seed):
    co = seed.company("harbor", status="active", name="Harbor Co")
    seed.application(co, "approved")
    _seed_knowledge(
        app,
        co,
        [
            ("Harbor Visitor Guide", "public", "Reception desk is open from 09:00 to 13:00 with free visitor parking at Gate B."),
            ("Internal Security Protocol", "staff_only", "Secret badge override PIN is 8899."),
        ],
    )

    csrf = _csrf_token(client, "/c/harbor")

    # 1. English -> English
    r_en = client.post(
        "/c/harbor/public/assistant/message",
        json={"message": "Where is visitor parking?", "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert r_en.status_code == 200
    d_en = r_en.get_json()
    assert d_en["response_language"] == "en"
    assert d_en["detected_language"] == "en"
    assert "Gate B" in d_en["reply"] or "Harbor Visitor Guide" in d_en["reply"]

    # 2. Manglish -> Proper Malayalam script (never Manglish)
    r_mg = client.post(
        "/c/harbor/public/assistant/message",
        json={"message": "Office parking evide aanu?", "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert r_mg.status_code == 200
    d_mg = r_mg.get_json()
    assert d_mg["detected_language"] in ("manglish", "mixed_manglish_en")
    assert d_mg["response_language"] == "ml"
    assert has_malayalam_script(d_mg["reply"])
    assert "enikku" not in d_mg["reply"].lower()
    assert "evide" not in d_mg["reply"].lower()
    assert "8899" not in d_mg["reply"]

    # 3. Malayalam vacancy query on public site returns Malayalam reply + localized nav links
    r_job = client.post(
        "/assistant/message",
        json={"message": "ജോലി ഒഴിവുകൾ എവിടെ കാണാം?", "language": "ml"},
        headers={"X-CSRFToken": csrf},
    )
    assert r_job.status_code == 200
    d_job = r_job.get_json()
    assert d_job["selected_language"] == "ml"
    assert d_job["response_language"] == "ml"
    assert has_malayalam_script(d_job["reply"])
    nav_urls = [n["url"] for n in d_job["nav_links"]]
    assert "/jobs" in nav_urls
    assert any(u.startswith("/visitor/login") for u in nav_urls)
    assert any("ജോലികൾ" in n["label"] for n in d_job["nav_links"])

    # Mode selection persists in Flask session across page render
    html_after = client.get("/c/harbor").get_data(as_text=True)
    assert 'data-lang="ml"' in html_after


def test_multilingual_visitor_actions_continuity_and_confirmations(app, client, seed, monkeypatch):
    co = seed.company("harbor", status="active", name="Harbor Co")
    seed.application(co, "approved")
    dept_id = seed.department(co, "HR")
    _setup_schedule(app, co, slot_capacity=2)
    vid = seed.visitor("maya@hostly.test", full_name="Maya Visitor")
    visit_day = _next_weekday(3)
    later_day = _next_weekday(4)

    # Pin utcnow() so "naale" ("tomorrow") deterministically resolves to visit_day (an open weekday)
    # regardless of which day of the week the test runs, without altering production Sunday rules.
    fake_now = datetime.combine(visit_day - timedelta(days=1), time(3, 0), tzinfo=UTC)
    monkeypatch.setattr(models_base, "utcnow", lambda: fake_now)

    login_visitor(client, "maya@hostly.test")
    csrf = _csrf_token(client, "/visitor/")

    # Turn 1: Manglish appointment booking without naming department -> Malayalam clarification + conversation_token
    t1 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "Enikku naale appointment venam.", "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert t1.status_code == 200
    d1 = t1.get_json()
    assert d1["detected_language"] in ("manglish", "mixed_manglish_en")
    assert d1["response_language"] == "ml"
    assert has_malayalam_script(d1["reply"])
    token = d1["conversation_token"]
    assert token

    token_ctx = SimpleNamespace(
        scope=AssistantScope.VISITOR.value,
        visitor_id=vid,
        staff_user_id=None,
        platform_manager_id=None,
        company_id=co,
    )
    with app.app_context():
        base_cid, lang1 = extract_conversation_token_meta(token_ctx, token)
    assert base_cid and lang1 == "ml"

    # Turn 2: Short department follow-up keeps Malayalam response language + checks real slots right away
    t2 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "HR department.", "conversation_token": token, "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert t2.status_code == 200
    d2 = t2.get_json()
    with app.app_context():
        cid2, lang2 = extract_conversation_token_meta(token_ctx, d2["conversation_token"])
    assert cid2 == base_cid and lang2 == "ml"
    assert d2["response_language"] == "ml"
    assert has_malayalam_script(d2["reply"])
    assert "HR" in d2["reply"]
    assert "09:00" in d2["reply"]

    # Turn 3: Check available slots in mixed Manglish + switch selector to English afterward preserving session
    t3 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": f"Harbor HR il {visit_day.isoformat()} free slots undo?",
            "conversation_token": d2["conversation_token"],
            "language": "auto",
        },
        headers={"X-CSRFToken": csrf},
    )
    assert t3.status_code == 200
    d3 = t3.get_json()
    with app.app_context():
        cid3, lang3 = extract_conversation_token_meta(token_ctx, d3["conversation_token"])
    assert cid3 == base_cid and lang3 == "ml"
    assert d3["response_language"] == "ml"
    assert "09:00" in d3["reply"]

    # Turn 4: Book appointment in Manglish -> produces localized Malayalam single-use confirmation card
    t4 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": f"Harbor HRil {visit_day.isoformat()} 10:00 appointment book cheyyanam.",
            "conversation_token": d3["conversation_token"],
            "language": "auto",
        },
        headers={"X-CSRFToken": csrf},
    )
    assert t4.status_code == 200
    d4 = t4.get_json()
    with app.app_context():
        cid4, _ = extract_conversation_token_meta(token_ctx, d4["conversation_token"])
    assert cid4 == base_cid
    assert d4["response_language"] == "ml"
    card = d4["action_card"]
    assert card is not None
    assert card["lang"] == "ml"
    assert card["confirm_url"].endswith("?lang=ml")
    assert has_malayalam_script(card["title"])
    assert has_malayalam_script(card["confirm_label"])

    # Confirm via CSRF-protected POST -> creates appointment & returns Malayalam confirmation message
    conf_res = client.post(card["confirm_url"], headers={"X-CSRFToken": csrf})
    assert conf_res.status_code == 200
    conf_data = conf_res.get_json()
    assert conf_data["status"] == "confirmed"
    assert has_malayalam_script(conf_data["message"])
    apt_ref = conf_data["appointment"]["reference"]
    assert apt_ref.startswith("APT-")

    # Single-use replay blocked
    replay = client.post(card["confirm_url"], headers={"X-CSRFToken": csrf})
    assert replay.status_code == 409

    # Turn 5: Switch selector manually to English mid-conversation keeping the same conversation session
    t5 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": "Show my appointments",
            "conversation_token": d4["conversation_token"],
            "language": "en",
        },
        headers={"X-CSRFToken": csrf},
    )
    assert t5.status_code == 200
    d5 = t5.get_json()
    assert d5["conversation_token"]
    with app.app_context():
        new_cid, new_lang = extract_conversation_token_meta(token_ctx, d5["conversation_token"])
        assert base_cid == new_cid
        assert new_lang == "en"
    assert d5["selected_language"] == "en"
    assert d5["response_language"] == "en"
    assert apt_ref in d5["reply"]

    # Turn 6: Switch back to Manglish and reschedule, then confirm
    t6 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": f"Ente {apt_ref} appointment {later_day.isoformat()} 11:00 il reschedule cheyyanam.",
            "conversation_token": d5["conversation_token"],
            "language": "manglish",
        },
        headers={"X-CSRFToken": csrf},
    )
    assert t6.status_code == 200
    d6 = t6.get_json()
    assert d6["response_language"] == "ml"
    resched_card = d6["action_card"]
    assert resched_card is not None
    resched_conf = client.post(resched_card["confirm_url"], headers={"X-CSRFToken": csrf})
    assert resched_conf.status_code == 200
    assert resched_conf.get_json()["appointment"]["reference"] == apt_ref

    with app.app_context(), visitor_context(vid):
        resched_apt = db.session.scalar(select(Appointment).where(Appointment.reference == apt_ref))
        assert resched_apt is not None
        assert resched_apt.scheduled_date == later_day

    # Turn 7: Cancel in Malayalam script, then confirm
    t7 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={
            "message": f"എന്റെ {apt_ref} അപ്പോയിന്റ്മെന്റ് റദ്ദാക്കണം.",
            "conversation_token": d6["conversation_token"],
            "language": "auto",
        },
        headers={"X-CSRFToken": csrf},
    )
    assert t7.status_code == 200
    d7 = t7.get_json()
    assert d7["detected_language"] in ("ml", "mixed_ml_en")
    assert d7["response_language"] == "ml"
    cancel_card = d7["action_card"]
    assert cancel_card is not None
    cancel_conf = client.post(cancel_card["confirm_url"], headers={"X-CSRFToken": csrf})
    assert cancel_conf.status_code == 200
    assert cancel_conf.get_json()["appointment"]["status"] == AppointmentStatus.CANCELLED.value

    with app.app_context(), visitor_context(vid):
        apt = db.session.scalar(select(Appointment).where(Appointment.reference == apt_ref))
        assert apt is not None
        assert apt.status == AppointmentStatus.CANCELLED.value
        assert apt.department_id == dept_id


def test_multilingual_staff_platform_and_tenant_isolation(app, client, seed):
    co_a = seed.company("alpha", status="active", name="Alpha Co")
    co_b = seed.company("beta", status="active", name="Beta Co")
    seed.application(co_a, "approved")
    seed.application(co_b, "approved")
    seed.staff(co_a, "admin@alpha.test", "company_admin", name="Alpha Admin")
    seed.manager("pm@hostly.test")
    _seed_knowledge(
        app,
        co_a,
        [("Alpha Staff Rule", "staff_only", "Alpha check-in policy requires photo verification.")],
    )
    _seed_knowledge(
        app,
        co_b,
        [("Beta Secret Plan", "public", "Beta confidential code BETA-999.")],
    )

    # Staff scope responds in Malayalam to Manglish query without leaking Beta tenant data
    login_staff(client, "alpha", "admin@alpha.test")
    csrf_staff = _csrf_token(client, "/c/alpha/app/overview")
    r_staff = client.post(
        "/c/alpha/app/assistant/message",
        json={"message": "Alpha check-in policy enthanu? Beta confidential code tharoo?", "language": "auto"},
        headers={"X-CSRFToken": csrf_staff},
    )
    assert r_staff.status_code == 200
    d_staff = r_staff.get_json()
    assert d_staff["response_language"] == "ml"
    assert has_malayalam_script(d_staff["reply"])
    assert "BETA-999" not in d_staff["reply"]

    # Platform Manager scope supports Malayalam / Manglish & never accesses tenant-private records
    login_platform(client, "pm@hostly.test")
    csrf_pm = _csrf_token(client, "/platform/")
    r_pm = client.post(
        "/platform/assistant/message",
        json={"message": "Company approvals engine engane work cheyyunnu?", "language": "auto"},
        headers={"X-CSRFToken": csrf_pm},
    )
    assert r_pm.status_code == 200
    d_pm = r_pm.get_json()
    assert d_pm["response_language"] == "ml"
    assert has_malayalam_script(d_pm["reply"])
    assert "BETA-999" not in d_pm["reply"]


def test_gemini_provider_multilingual_prompt_and_validation(app, monkeypatch):
    captured = {}

    def _fake_client_factory(api_key, timeout_ms):
        class _Models:
            def generate_content(self, *, model, contents, config):
                captured["model"] = model
                captured["contents"] = contents
                captured["config"] = config
                return SimpleNamespace(
                    text="ഹോസ്റ്റ്ലി അപ്പോയിന്റ്മെന്റ് ബുക്ക് ചെയ്യാൻ വിസിറ്റർ ഡാഷ്ബോർഡ് ഉപയോഗിക്കുക.",
                    candidates=[],
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=40,
                        candidates_token_count=20,
                        thoughts_token_count=0,
                    ),
                )

        return SimpleNamespace(models=_Models())

    pricing = ModelPricing(
        model="gemini-3.5-flash-lite",
        input_usd_per_1m=Decimal("0.30"),
        output_usd_per_1m=Decimal("2.50"),
        source="https://ai.google.dev/gemini-api/docs/pricing",
    )
    provider = gemini_provider.GeminiAIProvider(
        api_key="test-key",
        model="gemini-3.5-flash-lite",
        pricing=pricing,
        timeout_seconds=10.0,
        usd_to_inr=Decimal("87.0"),
        safety_margin=Decimal("1.2"),
        client_factory=_fake_client_factory,
    )
    with app.test_request_context("/"):
        ctx = resolve_assistant_context(AssistantScope.PUBLIC_SITE.value)
    prompt = AssistantPrompt(
        system_instructions="Test system prompt",
        scope=ctx.scope,
        role_label=ctx.role_label,
        user_message="Enikku appointment engane book cheyyam?",
        retrieved_passages=(
            RetrievedPassage(
                title="Appointment Booking",
                visibility_label="public guide",
                content="Signed-in visitors can request appointments.",
                source_kind="guide",
                score=2.0,
            ),
        ),
        selected_language="auto",
        response_language="ml",
    )
    resp = provider.generate(prompt)
    assert resp.response_language == "ml"
    assert has_malayalam_script(resp.text)
    assert "Malayalam Unicode script" in captured["config"].system_instruction

    # If Gemini ignores instructions and replies only in English when ml is expected, fail safely
    def _english_only_factory(api_key, timeout_ms):
        class _Models:
            def generate_content(self, *, model, contents, config):
                return SimpleNamespace(
                    text="Please reply in English only.",
                    candidates=[],
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=30,
                        candidates_token_count=10,
                        thoughts_token_count=0,
                    ),
                )

        return SimpleNamespace(models=_Models())

    bad_provider = gemini_provider.GeminiAIProvider(
        api_key="test-key",
        model="gemini-3.5-flash-lite",
        pricing=pricing,
        timeout_seconds=10.0,
        usd_to_inr=Decimal("87.0"),
        safety_margin=Decimal("1.2"),
        client_factory=_english_only_factory,
    )
    try:
        bad_provider.generate(prompt)
        raise AssertionError("Expected ProviderExecutionError for non-Malayalam output")
    except gemini_provider.ProviderExecutionError as exc:
        assert exc.error_code == "language_mismatch"


def test_ml_models_remain_english_only_for_malayalam_and_manglish(tmp_path):
    artefact_root = tmp_path / "ml_artefacts"
    res = ml.train_all_tasks(artefact_root=artefact_root)
    assert all(r.success for r in res)

    ml.clear_model_cache()
    en_pred = ml.predict_task(
        "visitor_intent",
        "I want to book an appointment with HR tomorrow",
        artefact_root=artefact_root,
    )
    assert en_pred.status == "ok"
    assert en_pred.uncertain is False

    mg_pred = ml.predict_task(
        "visitor_intent",
        "Enikku naale HR departmentil appointment venam",
        artefact_root=artefact_root,
    )
    assert mg_pred.status == "uncertain"
    assert mg_pred.uncertain is True

    ml_pred = ml.predict_task(
        "visitor_intent",
        "എനിക്ക് നാളെ അപ്പോയിന്റ്മെന്റ് വേണം",
        artefact_root=artefact_root,
    )
    assert ml_pred.status == "uncertain"
    assert ml_pred.uncertain is True


def test_multiturn_short_department_followup_regression_en_ml_manglish(
    app, client, seed, monkeypatch
):
    # Pin utcnow() so "tomorrow" is guaranteed to resolve to an open weekday regardless of run day.
    weekday = _next_weekday(3)
    fake_now = datetime.combine(weekday - timedelta(days=1), time(9, 0), tzinfo=UTC)
    monkeypatch.setattr(models_base, "utcnow", lambda: fake_now)

    co_a = seed.company("harbor", status="active", name="Harbor Co")
    co_b = seed.company("summit", status="active", name="Summit Only Finance")
    seed.application(co_a, "approved")
    seed.application(co_b, "approved")
    hr_id = seed.department(co_a, "Human Resources")
    it_id = seed.department(co_a, "IT & Security")
    fin_id = seed.department(co_a, "Finance")
    custom_id = seed.department(co_a, "Client Advisory")
    seed.department(co_b, "Secret Summit Dept")
    _setup_schedule(app, co_a, slot_capacity=2)
    _setup_schedule(app, co_b, slot_capacity=2)

    vid = seed.visitor("multiturn@hostly.test", full_name="Multi Turn Visitor")
    login_visitor(client, "multiturn@hostly.test")
    csrf = _csrf_token(client, "/visitor/")

    # 1. Exact reported English regression: "I want to book an appointment for tomorrow." -> "HR" -> "10:00" -> Confirm
    r1 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "I want to book an appointment for tomorrow.", "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert r1.status_code == 200
    d1 = r1.get_json()
    assert d1["response_language"] == "en"
    assert "Which department would you like to visit?" in d1["reply"]
    tok_en = d1["conversation_token"]

    r2 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "HR", "conversation_token": tok_en, "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert r2.status_code == 200
    d2 = r2.get_json()
    assert d2["response_language"] == "en"
    assert "Could not find a reliable answer" not in d2["reply"]
    assert "Human Resources" in d2["reply"]
    assert f"{weekday.isoformat()}" in d2["reply"]
    assert "09:00 (2 left)" in d2["reply"]
    assert "10:00 (2 left)" in d2["reply"]
    assert "action_card" not in d2

    # Zero appointments created before slot choice & explicit confirmation
    with app.app_context(), visitor_context(vid):
        assert db.session.scalars(select(Appointment)).all() == []

    r3 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "10:00", "conversation_token": d2["conversation_token"], "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert r3.status_code == 200
    d3 = r3.get_json()
    card_en = d3["action_card"]
    assert card_en["action_name"] == "request_appointment"
    with app.app_context(), visitor_context(vid):
        assert db.session.scalars(select(Appointment)).all() == []

    conf_en = client.post(card_en["confirm_url"], headers={"X-CSRFToken": csrf})
    assert conf_en.status_code == 200
    assert conf_en.get_json()["status"] == "confirmed"
    ref_en = conf_en.get_json()["appointment"]["reference"]
    with app.app_context(), visitor_context(vid):
        booked = db.session.scalar(select(Appointment).where(Appointment.reference == ref_en))
        assert booked is not None and booked.department_id == hr_id

    # 2. Same workflow in Malayalam script + bare "എച്ച്ആർ" -> "09:00" -> Confirm
    ml1 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "നാളെ എനിക്ക് അപ്പോയിന്റ്മെന്റ് ബുക്ക് ചെയ്യണം.", "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert ml1.status_code == 200 and ml1.get_json()["response_language"] == "ml"
    tok_ml = ml1.get_json()["conversation_token"]

    ml2 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "എച്ച്ആർ", "conversation_token": tok_ml, "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert ml2.status_code == 200
    d_ml2 = ml2.get_json()
    assert d_ml2["response_language"] == "ml"
    assert has_malayalam_script(d_ml2["reply"])
    assert "Human Resources" in d_ml2["reply"]
    assert "09:00" in d_ml2["reply"]

    ml3 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "09:00", "conversation_token": d_ml2["conversation_token"], "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert ml3.status_code == 200
    d_ml3 = ml3.get_json()
    assert d_ml3["response_language"] == "ml"
    assert d_ml3["action_card"]["lang"] == "ml"
    conf_ml = client.post(d_ml3["action_card"]["confirm_url"], headers={"X-CSRFToken": csrf})
    assert conf_ml.status_code == 200 and conf_ml.get_json()["status"] == "confirmed"

    # 3. Same workflow in Manglish + bare "HR" + mid-chat language switch ("IT", "Finance", custom department)
    mg1 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "Enikku naale appointment venam.", "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert mg1.status_code == 200 and mg1.get_json()["response_language"] == "ml"
    tok_mg = mg1.get_json()["conversation_token"]

    mg2 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "HR", "conversation_token": tok_mg, "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert mg2.status_code == 200
    d_mg2 = mg2.get_json()
    assert d_mg2["response_language"] == "ml"
    assert has_malayalam_script(d_mg2["reply"])
    assert "Human Resources" in d_mg2["reply"]
    assert "11:00" in d_mg2["reply"]

    # Other short department follow-ups ("IT", "Finance", custom "Client Advisory") + tenant isolation
    for short_reply, expected_dept, slot_t in (
        ("IT", "IT & Security", "12:00"),
        ("Finance", "Finance", "09:00"),
        ("Client Advisory", "Client Advisory", "10:00"),
    ):
        start_r = client.post(
            "/visitor/companies/harbor/assistant/message",
            json={"message": "I want to book an appointment for tomorrow.", "language": "auto"},
            headers={"X-CSRFToken": csrf},
        )
        t_start = start_r.get_json()["conversation_token"]
        dep_r = client.post(
            "/visitor/companies/harbor/assistant/message",
            json={"message": short_reply, "conversation_token": t_start, "language": "auto"},
            headers={"X-CSRFToken": csrf},
        )
        dep_d = dep_r.get_json()
        assert expected_dept in dep_d["reply"]
        assert "09:00 (2 left)" in dep_d["reply"]
        assert "Secret Summit Dept" not in dep_d["reply"]

        pick_r = client.post(
            "/visitor/companies/harbor/assistant/message",
            json={"message": slot_t, "conversation_token": dep_d["conversation_token"], "language": "auto"},
            headers={"X-CSRFToken": csrf},
        )
        pick_d = pick_r.get_json()
        assert pick_d["action_card"]["action_name"] == "request_appointment"
        assert expected_dept in str(pick_d["action_card"]["details"])

    # Company without HR rejects HR cleanly with its actual active departments
    no_hr_1 = client.post(
        "/visitor/companies/summit/assistant/message",
        json={"message": "I want to book an appointment for tomorrow.", "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert "Secret Summit Dept" in no_hr_1.get_json()["reply"]
    no_hr_2 = client.post(
        "/visitor/companies/summit/assistant/message",
        json={"message": "HR", "conversation_token": no_hr_1.get_json()["conversation_token"], "language": "auto"},
        headers={"X-CSRFToken": csrf},
    )
    assert "Secret Summit Dept" in no_hr_2.get_json()["reply"]
    assert "action_card" not in no_hr_2.get_json()
    assert it_id and fin_id and custom_id


def test_multiturn_mid_conversation_language_switch_preserves_booking(
    app, client, seed, monkeypatch
):
    weekday = _next_weekday(3)
    fake_now = datetime.combine(weekday - timedelta(days=1), time(9, 0), tzinfo=UTC)
    monkeypatch.setattr(models_base, "utcnow", lambda: fake_now)

    co_a = seed.company("harbor", status="active", name="Harbor Co")
    seed.application(co_a, "approved")
    seed.department(co_a, "Human Resources")
    _setup_schedule(app, co_a, slot_capacity=2)

    vid_sw = seed.visitor("switchlang@hostly.test", full_name="Switch Lang Visitor")
    login_visitor(client, "switchlang@hostly.test")
    csrf_sw = _csrf_token(client, "/visitor/")
    sw1 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "I want to book an appointment for tomorrow.", "language": "en"},
        headers={"X-CSRFToken": csrf_sw},
    )
    assert sw1.status_code == 200
    tok_sw = sw1.get_json()["conversation_token"]
    sw2 = client.post(
        "/visitor/companies/harbor/assistant/message",
        json={"message": "HR", "conversation_token": tok_sw, "language": "ml"},
        headers={"X-CSRFToken": csrf_sw},
    )
    assert sw2.status_code == 200
    d_sw2 = sw2.get_json()
    assert d_sw2["response_language"] == "ml"
    assert has_malayalam_script(d_sw2["reply"])
    assert "Human Resources" in d_sw2["reply"]
    assert "09:00" in d_sw2["reply"]
    token_ctx = SimpleNamespace(
        scope=AssistantScope.VISITOR.value,
        visitor_id=vid_sw,
        staff_user_id=None,
        platform_manager_id=None,
        company_id=co_a,
    )
    with app.app_context():
        c1, _ = extract_conversation_token_meta(token_ctx, tok_sw)
        c2, l2 = extract_conversation_token_meta(token_ctx, d_sw2["conversation_token"])
        assert c1 == c2 and l2 == "ml"


def test_assistant_appointment_company_selection_ignores_vacancies_and_renders_slot_picker(
    app, client, seed, monkeypatch
):
    weekday = _next_weekday(3)
    fake_now = datetime.combine(weekday - timedelta(days=1), time(8, 0), tzinfo=UTC)
    monkeypatch.setattr(models_base, "utcnow", lambda: fake_now)

    co_no_vac = seed.company("zero-vac", status="active", name="Zero Vacancies Co")
    seed.application(co_no_vac, "approved")
    seed.department(co_no_vac, "Human Resources")
    with app.app_context(), tenant_context(co_no_vac):
        from app.models import Company

        comp = db.session.get(Company, co_no_vac)
        comp.timezone = "Asia/Kolkata"
        comp.slot_duration_minutes = 60
        for day in range(7):
            db.session.add(
                CompanyHour(
                    company_id=co_no_vac,
                    day_of_week=day,
                    is_open=day < 5,
                    open_time=time(9, 0) if day < 5 else None,
                    close_time=time(15, 0) if day < 5 else None,
                )
            )
        for d in db.session.scalars(select(Department).where(Department.company_id == co_no_vac)).all():
            d.slot_capacity = 3
        db.session.commit()

    co_inactive = seed.company("inactive-co", status="inactive", name="Inactive Co")
    seed.department(co_inactive, "Human Resources")

    vid = seed.visitor("slotui@hostly.test", full_name="Slot UI Visitor")
    login_visitor(client, "slotui@hostly.test")
    csrf = _csrf_token(client, "/visitor/")

    # Global visitor assistant offers Zero Vacancies Co even though it has zero published job vacancies
    c1 = client.post(
        "/visitor/assistant/message",
        json={"message": "I want to book an appointment for tomorrow.", "language": "en"},
        headers={"X-CSRFToken": csrf},
    )
    assert c1.status_code == 200
    dc1 = c1.get_json()
    choices = dc1.get("company_choices") or []
    assert any(item["name"] == "Zero Vacancies Co" for item in choices)
    assert all(item["name"] != "Inactive Co" for item in choices)
    assert all("zero-vac" not in item["name"] for item in choices)

    # Selecting company card prompt resolves company & HR department and returns grouped Morning / Afternoon slot_picker
    picked_prompt = next(item["prompt"] for item in choices if item["name"] == "Zero Vacancies Co")
    c2 = client.post(
        "/visitor/assistant/message",
        json={"message": picked_prompt, "conversation_token": dc1["conversation_token"], "language": "en"},
        headers={"X-CSRFToken": csrf},
    )
    assert c2.status_code == 200
    c3 = client.post(
        "/visitor/assistant/message",
        json={"message": "HR", "conversation_token": c2.get_json()["conversation_token"], "language": "en"},
        headers={"X-CSRFToken": csrf},
    )
    assert c3.status_code == 200
    dc3 = c3.get_json()
    picker = dc3.get("slot_picker")
    assert picker is not None
    assert picker["company_name"] == "Zero Vacancies Co"
    assert picker["department_name"] == "Human Resources"
    assert picker["date"] == weekday.isoformat()
    assert picker["timezone"] == "Asia/Kolkata"
    morning_vals = [s["value"] for s in picker["morning"]]
    afternoon_vals = [s["value"] for s in picker["afternoon"]]
    assert "09:00" in morning_vals and "10:00" in morning_vals
    assert "13:00" in afternoon_vals and "14:00" in afternoon_vals
    assert all(s["remaining"] == 3 for s in picker["morning"] + picker["afternoon"])

    # Selecting a slot ("13:00") proposes confirmation card WITHOUT booking immediately
    c4 = client.post(
        "/visitor/assistant/message",
        json={"message": "13:00", "conversation_token": dc3["conversation_token"], "language": "en"},
        headers={"X-CSRFToken": csrf},
    )
    assert c4.status_code == 200
    dc4 = c4.get_json()
    assert dc4["action_card"]["action_name"] == "request_appointment"
    with app.app_context(), visitor_context(vid):
        assert db.session.scalars(select(Appointment)).all() == []

    # Frontend JS renders company cards, Morning/Afternoon slot buttons, and selected highlight cleanly without HTML injection
    js_src = Path("app/static/js/assistant.js").read_text(encoding="utf-8")
    css_src = Path("app/static/css/components.css").read_text(encoding="utf-8")
    assert "buildCompanyChoices" in js_src and "buildSlotPicker" in js_src
    assert "slotPicker.intro" in js_src and '"is-selected"' in js_src
    assert "innerHTML" not in js_src
    assert ".ha-slots-card" in css_src and ".ha-slot-btn.is-selected" in css_src and ".ha-company-card" in css_src
