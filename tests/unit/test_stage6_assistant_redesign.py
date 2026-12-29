"""Stage 6 AI Assistant interface redesign: unified panel, CSS/JS contracts, portal contexts, and Models empty state."""
from pathlib import Path

from tests.conftest import PASSWORD, login_platform, login_staff, login_visitor


def test_assistant_panel_assets_loading_reset_and_source_chip_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'class="ha-page-wrap"' in html
    assert 'id="ha-fab"' in html
    assert 'id="ha-panel"' in html
    assert 'data-greeting="' in html
    assert 'aria-busy="false"' in html
    assert 'id="ha-reset"' in html and "New chat" in html
    assert 'id="ha-acc-btn"' in html and "What can I access?" in html

    js = client.get("/static/js/assistant.js").get_data(as_text=True)
    assert "createLoadingBubble" in js
    assert "ha-dots" in js
    assert "ha-src-vis" in js
    assert "ha-refusal-tag" in js
    assert "resetBtn" in js
    assert "aria-busy" in js

    css = client.get("/static/css/components.css").get_data(as_text=True)
    assert "backdrop-filter: blur(10px)" in css
    assert ".ha-dots" in css
    assert "@keyframes ha-dots-pulse" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert ".ha-src span.ha-src-vis" in css
    assert ".ha-reset-btn" in css


def test_assistant_panel_integrates_server_context_across_all_five_portals(client, app, seed):
    co = seed.company("acme", status="active", name="Acme Systems")
    seed.application(co, "approved")
    seed.staff(co, "admin@acme.test", "company_admin", name="Ada Admin")
    seed.staff(co, None, "receptionist", name="Rita Desk", login_id="desk_rita")
    seed.visitor("vera@hostly.test", full_name="Vera Visitor")
    seed.manager("pm@hostly.test")

    # 1. Public site & Public company page
    pub_site = client.get("/").get_data(as_text=True)
    assert 'data-endpoint="/assistant/message"' in pub_site
    assert 'data-persisted="false"' in pub_site
    assert "Public · Hostly guide" in pub_site

    pub_co = client.get("/c/acme").get_data(as_text=True)
    assert 'data-endpoint="/c/acme/public/assistant/message"' in pub_co
    assert 'data-persisted="false"' in pub_co
    assert "Public · Acme Systems" in pub_co

    # 2. Signed-in Visitor
    v_c = app.test_client()
    assert login_visitor(v_c, "vera@hostly.test", PASSWORD).status_code == 302
    vis_html = v_c.get("/visitor/").get_data(as_text=True)
    assert 'data-endpoint="/visitor/assistant/message"' in vis_html
    assert 'data-persisted="true"' in vis_html
    assert "Visitor · Hostly" in vis_html

    # Fake provider returns guide answer with source chips & zero real Gemini calls
    v_reply = v_c.post("/visitor/assistant/message", json={"message": "What does Hostly do?"})
    assert v_reply.status_code == 200
    v_json = v_reply.get_json()
    assert v_json["sources"]
    assert "title" in v_json["sources"][0] and "visibility" in v_json["sources"][0]

    # 3. Company Admin & Receptionist
    adm_c = app.test_client()
    assert login_staff(adm_c, "acme", "admin@acme.test").status_code == 302
    adm_html = adm_c.get("/c/acme/app/overview").get_data(as_text=True)
    assert 'data-endpoint="/c/acme/app/assistant/message"' in adm_html
    assert 'data-persisted="true"' in adm_html
    assert "Company Admin · Acme Systems" in adm_html

    rec_c = app.test_client()
    assert login_staff(rec_c, "acme", login_id="desk_rita", login_role="receptionist").status_code == 302
    rec_html = rec_c.get("/c/acme/app/today").get_data(as_text=True)
    assert 'data-endpoint="/c/acme/app/assistant/message"' in rec_html
    assert "Receptionist · Acme Systems" in rec_html

    # 4. Platform Manager
    pm_c = app.test_client()
    assert login_platform(pm_c, "pm@hostly.test", PASSWORD).status_code == 302
    pm_html = pm_c.get("/platform/").get_data(as_text=True)
    assert 'data-endpoint="/platform/assistant/message"' in pm_html
    assert "Platform Manager" in pm_html


def test_platform_models_reference_not_trained_yet_empty_state(client, app, seed, tmp_path):
    seed.manager("pm_models@hostly.test")
    prev_root = app.config.get("ML_ARTEFACT_ROOT")
    app.config["ML_ARTEFACT_ROOT"] = Path(tmp_path) / "empty_artefacts"
    try:
        assert login_platform(client, "pm_models@hostly.test", PASSWORD).status_code == 302
        res = client.get("/platform/models")
        assert res.status_code == 200
        html = res.get_data(as_text=True)
        assert "Not trained yet." in html
        assert "flask train-models" in html
        for task_title in ("Visitor intent", "Department category", "FAQ category", "Sentiment"):
            assert task_title in html
    finally:
        app.config["ML_ARTEFACT_ROOT"] = prev_root
