"""Stage 7 Access Portal completion & final cross-portal integration tests."""
import re

from tests.conftest import PASSWORD, login_platform, login_staff, login_visitor


def _internal_links(html: str) -> list[str]:
    links = []
    for href in re.findall(r'href="(/[^"]*)"', html):
        if href.startswith(("/static/", "//")):
            continue
        links.append(href)
    return sorted(set(links))


def test_access_portal_focused_layout_markup_and_css(client):
    html = client.get("/access").get_data(as_text=True)

    # Focused single-card centered header without extra welcome title or role chips
    assert 'class="portal-layout"' in html
    assert 'class="portal-aside"' not in html
    assert "portal-card" in html
    assert 'class="portal-header-focused"' in html
    assert "Welcome to Hostly" not in html
    assert "Governance" not in html and "Workspace" not in html and "Visitor Portal" not in html
    assert 'data-active-tab="platform"' in html
    assert 'src="/static/brand/spot-door.svg"' in html

    # Segmented role tabs (Platform, Company, Visitor) + Company sub-tabs + one heading per active form
    assert html.count('data-portal-tab=') == 3
    assert html.count('class="portal-tab-ico"') == 3
    for label in ("Platform", "Company", "Visitor"):
        assert f"<span>{label}</span>" in html
    assert "<h1>Platform sign in</h1>" in html
    assert "<h1>Company portal</h1>" in html
    assert "<h1>Visitor sign in</h1>" in html

    # Role-specific submit buttons and help disclosures
    assert 'class="btn btn-platform btn-lg"' in html
    assert 'class="btn btn-primary btn-lg"' in html
    assert 'class="btn btn-visitor btn-lg"' in html
    assert html.count('class="portal-help"') == 3
    assert html.count("Can&#39;t sign in?") == 3 or html.count("Can't sign in?") == 3

    # Company sub-navigation + step progress bar
    co_html = client.get("/access?tab=company").get_data(as_text=True)
    assert 'data-active-tab="company"' in co_html
    assert 'class="portal-lk"' in co_html
    assert 'class="portal-steps"' in co_html
    assert "Step 1 of 2" in co_html
    assert "Company code" in co_html
    assert "Start registration" in co_html
    assert "Find your company" in co_html

    # Visitor tab accent & quick links
    vis_html = client.get("/access?tab=visitor").get_data(as_text=True)
    assert 'data-active-tab="visitor"' in vis_html
    assert "Create a visitor account" in vis_html or "Create visitor account" in vis_html
    assert 'href="/visitor/register"' in vis_html
    assert 'href="/companies"' in vis_html

    # CSS contracts for Focused layout, accents, focus ring, and responsive breakpoints
    layouts_css = client.get("/static/css/layouts.css").get_data(as_text=True)
    assert "max-width: 520px;" in layouts_css
    assert ".portal-header-focused" in layouts_css
    assert '[data-active-tab="visitor"]' in layouts_css
    assert ".portal-steps" in layouts_css
    assert ".portal-help" in layouts_css
    assert "grid-template-columns: repeat(3, 1fr);" in layouts_css

    components_css = client.get("/static/css/components.css").get_data(as_text=True)
    assert ".btn-platform" in components_css
    assert ".btn-visitor:focus-visible" in components_css
    assert "rgba(22, 117, 110, 0.35)" in components_css
    assert "rgba(122, 59, 40" not in components_css


def test_access_portal_unknown_company_preserves_company_tab_and_error(client):
    resp = client.get("/access/company?slug=nonexistent-co")
    assert resp.status_code == 404
    html = resp.get_data(as_text=True)
    assert 'data-active-tab="company"' in html
    assert "with that code" in html
    assert 'class="portal-steps"' in html


def test_access_portal_authentication_and_role_routing_end_to_end(app, seed):
    acme = seed.company("acme", status="active", name="Acme Systems")
    seed.application(acme, "approved")
    beta = seed.company("beta", status="active", name="Beta Systems")
    seed.application(beta, "approved")
    seed.staff(acme, "admin@acme.test", "company_admin", name="Ada Admin")
    seed.staff(acme, None, "receptionist", name="Rita Desk", login_id="desk_rita")
    seed.manager("pm@hostly.test")

    # 1. Anonymous users are redirected from protected portals to sign-in
    anon = app.test_client()
    for path in ("/platform/", "/c/acme/app/overview", "/c/acme/app/today", "/visitor/"):
        r = anon.get(path)
        assert r.status_code == 302

    # 2. Platform Manager logs in via /platform/login (Access Portal Platform tab)
    pm_c = app.test_client()
    pm_login = login_platform(pm_c, "pm@hostly.test", PASSWORD)
    assert pm_login.status_code == 302
    assert "/platform/" in pm_login.headers["Location"]
    assert pm_c.get("/platform/").status_code == 200
    assert pm_c.get("/c/acme/app/overview").status_code in (302, 403)
    assert pm_c.get("/visitor/").status_code in (302, 403)

    # 3. Company Admin reaches Step 2 from /access/company -> /c/acme/login -> /c/acme/app/overview
    adm_c = app.test_client()
    lookup = adm_c.get("/access/company?slug=acme")
    assert lookup.status_code == 302
    assert "/c/acme/login" in lookup.headers["Location"]
    assert adm_c.get("/c/acme/login").status_code == 200

    adm_login = login_staff(adm_c, "acme", "admin@acme.test", PASSWORD)
    assert adm_login.status_code == 302
    assert "/c/acme/app/overview" in adm_login.headers["Location"]
    assert adm_c.get("/c/acme/app/overview").status_code == 200
    assert adm_c.get("/platform/").status_code in (302, 403)
    assert adm_c.get("/visitor/").status_code in (302, 403)
    assert adm_c.get("/c/beta/app/overview").status_code in (302, 403)

    # 4. Receptionist signs in via /c/acme/login -> /c/acme/app/today and is isolated from Admin routes
    rec_c = app.test_client()
    rec_login = login_staff(rec_c, "acme", login_id="desk_rita", login_role="receptionist")
    assert rec_login.status_code == 302
    assert "/c/acme/app/today" in rec_login.headers["Location"]
    assert rec_c.get("/c/acme/app/today").status_code == 200
    assert rec_c.get("/c/acme/app/overview").status_code in (302, 403)
    assert rec_c.get("/platform/").status_code in (302, 403)
    assert rec_c.get("/visitor/").status_code in (302, 403)

    # 5. Visitor registers via /visitor/register and signs back in via Access Portal Visitor form (/visitor/login)
    reg_c = app.test_client()
    reg_resp = reg_c.post(
        "/visitor/register",
        data={
            "full_name": "Neha Guest",
            "email": "neha.guest@hostly.test",
            "phone": "+91-9876543210",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )
    assert reg_resp.status_code == 302
    assert "/visitor/" in reg_resp.headers["Location"]
    assert reg_c.get("/visitor/").status_code == 200

    vis_c = app.test_client()
    vis_login = login_visitor(vis_c, "neha.guest@hostly.test", PASSWORD)
    assert vis_login.status_code == 302
    assert "/visitor/" in vis_login.headers["Location"]
    assert vis_c.get("/visitor/").status_code == 200
    assert vis_c.get("/c/acme/app/overview").status_code in (302, 403)
    assert vis_c.get("/c/acme/app/today").status_code in (302, 403)
    assert vis_c.get("/platform/").status_code in (302, 403)


def test_final_cross_portal_links_assistant_and_honesty_labels(app, seed):
    acme = seed.company("acme", status="active", name="Acme Systems")
    seed.application(acme, "approved")
    seed.staff(acme, "admin@acme.test", "company_admin", name="Ada Admin")
    seed.staff(acme, None, "receptionist", name="Rita Desk", login_id="desk_rita")
    seed.visitor("vera@hostly.test", full_name="Vera Visitor")
    seed.manager("pm@hostly.test")

    pub_c = app.test_client()
    for path in ("/", "/access", "/companies", "/jobs", "/features", "/c/acme"):
        resp = pub_c.get(path)
        assert resp.status_code == 200, path
        html = resp.get_data(as_text=True)
        assert 'id="ha-fab"' in html
        for href in _internal_links(html):
            r = pub_c.get(href)
            assert r.status_code not in (404, 500), f"{path} -> {href} returned {r.status_code}"

    # Visitor portal internal navigation links
    vis_c = app.test_client()
    assert login_visitor(vis_c, "vera@hostly.test", PASSWORD).status_code == 302
    vis_dash = vis_c.get("/visitor/")
    assert vis_dash.status_code == 200
    for href in _internal_links(vis_dash.get_data(as_text=True)):
        r = vis_c.get(href)
        assert r.status_code not in (404, 500), f"/visitor/ -> {href} returned {r.status_code}"

    # Company Admin portal internal navigation links
    adm_c = app.test_client()
    assert login_staff(adm_c, "acme", "admin@acme.test", PASSWORD).status_code == 302
    adm_ov = adm_c.get("/c/acme/app/overview")
    assert adm_ov.status_code == 200
    for href in _internal_links(adm_ov.get_data(as_text=True)):
        r = adm_c.get(href)
        assert r.status_code not in (404, 500), f"/c/acme/app/overview -> {href} returned {r.status_code}"

    # Receptionist portal internal navigation links + honest Stage 8.4 planned shell
    rec_c = app.test_client()
    assert login_staff(rec_c, "acme", login_id="desk_rita", login_role="receptionist").status_code == 302
    rec_today = rec_c.get("/c/acme/app/today")
    assert rec_today.status_code == 200
    for href in _internal_links(rec_today.get_data(as_text=True)):
        r = rec_c.get(href)
        assert r.status_code not in (404, 500), f"/c/acme/app/today -> {href} returned {r.status_code}"
    chats_html = rec_c.get("/c/acme/app/reception/chats").get_data(as_text=True)
    assert "Chat history" in chats_html

    # Platform Manager portal internal navigation links + honest untrained ML state
    pm_c = app.test_client()
    assert login_platform(pm_c, "pm@hostly.test", PASSWORD).status_code == 302
    pm_ov = pm_c.get("/platform/")
    assert pm_ov.status_code == 200
    for href in _internal_links(pm_ov.get_data(as_text=True)):
        r = pm_c.get(href)
        assert r.status_code not in (404, 500), f"/platform/ -> {href} returned {r.status_code}"
    models_html = pm_c.get("/platform/models").get_data(as_text=True)
    assert "Assistant Models" in models_html
    assert "flask train-models" in models_html
    assert "Advisory only" in models_html
