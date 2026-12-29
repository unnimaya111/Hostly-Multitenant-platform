import re
from pathlib import Path

import pytest

PUBLIC_PAGES = ["/", "/about", "/features", "/how-it-works", "/contact", "/companies", "/access"]
TOKENS = Path(__file__).resolve().parents[2] / "app" / "static" / "css" / "tokens.css"
LAYOUTS = Path(__file__).resolve().parents[2] / "app" / "static" / "css" / "layouts.css"


def test_homepage_states_the_company_value(client):
    html = client.get("/").get_data(as_text=True)
    assert "every visit on record" in html
    assert "Every visitor gets a welcome" not in html


def test_homepage_no_longer_uses_the_chat_panel(client):
    html = client.get("/").get_data(as_text=True)
    assert "doorway" not in html
    assert "bubble" not in html


def test_homepage_includes_required_sections_and_links(client):
    html = client.get("/").get_data(as_text=True)
    assert html.count("<section") == 6
    for heading in ("Find your company", "Everything for a visit", "How it works", "Who it helps", "Three ways in"):
        assert heading in html
    for capability in (
        "Appointments",
        "Reception",
        "Check-in and check-out",
        "Reference check-in",
        "Bilingual assistant",
        "Company workspaces",
    ):
        assert capability in html
    assert "QR pass" not in html
    for group in ("Companies", "Reception", "Visitors", "Platform managers"):
        assert group in html
    assert 'action="/companies"' in html
    assert 'href="/features"' in html and 'href="/how-it-works"' in html


@pytest.mark.parametrize("path", PUBLIC_PAGES)
def test_every_public_page_renders_with_shared_navigation(client, path):
    response = client.get(path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    for link in ("/about", "/features", "/how-it-works", "/jobs", "/contact", "/access"):
        assert f'href="{link}"' in html
    assert 'aria-controls="site-nav"' in html
    assert "<script defer src=" in html
    assert "<style" not in html.lower()


def test_current_page_is_marked_in_navigation(client):
    html = client.get("/features").get_data(as_text=True)
    assert 'href="/features" aria-current="page"' in html


def test_access_portal_has_three_tabs_and_no_employee_login(client):
    html = client.get("/access").get_data(as_text=True)
    assert "Welcome to Hostly" not in html
    assert "<h1>Platform sign in</h1>" in html
    assert html.count('data-portal-tab=') == 3
    assert html.count('role="tabpanel"') == 3
    assert html.count('class="panel portal-panel"') == 3
    for label in ("<span>Platform</span>", "<span>Company</span>", "<span>Visitor</span>"):
        assert label in html
    assert "Employee Portal" not in html and "Employee sign-in" not in html


def test_access_portal_separates_company_login_and_registration(client):
    html = client.get("/access?tab=company").get_data(as_text=True)
    assert "<h1>Company portal</h1>" in html and "Register your company" in html
    assert 'href="/register"' in html
    assert 'data-active-tab="company"' in html


def test_platform_manager_has_no_public_registration(client):
    html = client.get("/access").get_data(as_text=True)
    assert "no public registration" in html
    assert "Register as a Platform Manager" not in html


def test_access_portal_enables_only_the_entry_points_that_work(client):
    html = client.get("/access").get_data(as_text=True)
    assert 'action="/platform/login"' in html
    assert 'name="email"' in html and 'name="password"' in html
    assert 'action="/access/company"' in html
    assert 'href="/register"' in html
    assert 'action="/visitor/login"' in html
    assert 'href="/visitor/register"' in html
    assert "disabled" not in html


def test_access_portal_tab_query_selects_only_one_visible_panel(client):
    visitor = client.get("/access?tab=visitor").get_data(as_text=True)
    assert 'data-active-tab="visitor"' in visitor
    assert 'id="panel-platform"' in visitor and 'data-portal-panel="platform"\n      hidden' in visitor
    assert 'id="panel-visitor"' in visitor and 'data-portal-panel="visitor"\n      \n    >' in visitor


def test_access_portal_platform_login_form_authenticates(client, seed):
    from tests.conftest import PASSWORD

    seed.manager("pm@hostly.test")
    page = client.get("/access").get_data(as_text=True)
    assert 'action="/platform/login"' in page
    resp = client.post("/platform/login", data={"email": "pm@hostly.test", "password": PASSWORD})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/platform/")


def test_company_address_lookup(client, seed):
    seed.company(slug="acme")
    found = client.get("/access/company?slug=Acme")
    assert found.status_code == 302 and found.headers["Location"].endswith("/c/acme/login")
    missing = client.get("/access/company?slug=nothing-here")
    html = missing.get_data(as_text=True)
    assert missing.status_code == 404
    assert 'data-active-tab="company"' in html
    assert "couldn't find a company" in html


TAGLINE = "From first enquiry to check-out, every visit on record."


def test_hero_does_not_repeat_the_brand_and_puts_the_headline_above_the_tagline(client):
    html = client.get("/").get_data(as_text=True)
    assert ">Hostly</h1>" not in html  # the brand lives in the header, not the hero
    assert '<h1 class="hero-title">A calmer front desk for every company</h1>' in html
    assert html.index("hero-title") < html.index("hero-tagline")
    assert TAGLINE in html


def test_tagline_appears_below_the_page_heading_on_home_and_about(client):
    for path in ("/", "/about"):
        html = client.get(path).get_data(as_text=True)
        assert html.index("<h1") < html.index("hero-tagline"), path
        assert TAGLINE in html, path


def _rem(value):
    return float(re.search(r"([\d.]+)rem", value).group(1))


def test_type_scale_follows_lagoon_hierarchy():
    css = TOKENS.read_text()
    hero_min = _rem(re.search(r"--fs-hero:\s*clamp\(\s*([^,]+),", css).group(1))
    h1_min = _rem(re.search(r"--fs-h1:\s*clamp\(\s*([^,]+),", css).group(1))
    h2_max = _rem(re.search(r"--fs-h2:\s*clamp\([^,]+,[^,]+,\s*([^)]+)\)", css).group(1))
    h3 = _rem(re.search(r"--fs-h3:\s*([^;]+);", css).group(1))
    card = _rem(re.search(r"--fs-card:\s*([^;]+);", css).group(1))
    brand = _rem(re.search(r"--fs-brand:\s*([^;]+);", css).group(1))
    brand_header = _rem(re.search(r"--fs-brand-header:\s*([^;]+);", css).group(1))
    assert hero_min > h1_min > h2_max > h3 > card
    assert brand_header > brand > h3


def test_tagline_is_smaller_than_every_heading_and_the_header_brand():
    css = TOKENS.read_text()
    tagline_max = _rem(re.search(r"--fs-tagline:\s*clamp\([^,]+,[^,]+,\s*([^)]+)\)", css).group(1))
    hero_min = _rem(re.search(r"--fs-hero:\s*clamp\(\s*([^,]+),", css).group(1))
    h1_min = _rem(re.search(r"--fs-h1:\s*clamp\(\s*([^,]+),", css).group(1))
    brand = _rem(re.search(r"--fs-brand:\s*([^;]+);", css).group(1))
    brand_header = _rem(re.search(r"--fs-brand-header:\s*([^;]+);", css).group(1))
    assert brand_header > brand  # the header brand is more noticeable than before
    assert tagline_max < brand_header and tagline_max < hero_min and tagline_max < h1_min


def test_brand_assets_are_served(client):
    mark = client.get("/static/brand/hostly-mark.svg")
    hero = client.get("/static/brand/hostly-hero.svg")
    assert mark.status_code == 200 and b"prefers-color-scheme: dark" in mark.data
    assert hero.status_code == 200 and b"aria-label" in hero.data


def test_hero_image_has_alt_text(client):
    html = client.get("/").get_data(as_text=True)
    assert 'alt="A visitor' in html


def test_error_page_uses_a_page_title(client):
    html = client.get("/nope").get_data(as_text=True)
    assert "<h1>We couldn" in html


def test_public_pages_omit_untrue_claims_and_label_planned_features(client):
    for path in PUBLIC_PAGES:
        html = client.get(path).get_data(as_text=True).lower()
        assert "scikit-learn" not in html
        assert "plan limits" not in html
        assert "plans, usage" not in html
    features_html = client.get("/features").get_data(as_text=True)
    assert "Planned" in features_html and "Available" in features_html


def test_how_it_works_covers_company_visit_and_assistant_handover(client):
    html = client.get("/how-it-works").get_data(as_text=True).lower()
    for term in ("registration", "approval", "setup", "request", "reschedule", "pass", "check-out", "handover"):
        assert term in html


def test_contact_page_shows_only_configured_details(client, app):
    empty_html = client.get("/contact").get_data(as_text=True)
    assert "not set up yet" in empty_html
    app.config["CONTACT_EMAIL"] = "support@hostly.test"
    app.config["CONTACT_PHONE"] = None
    configured_html = client.get("/contact").get_data(as_text=True)
    assert "support@hostly.test" in configured_html
    assert "Phone" not in configured_html


def test_company_search_validates_length_and_excludes_non_active(client, seed):
    seed.company(slug="acme-active", status="active", name="Acme Active Corp")
    seed.company(slug="acme-inactive", status="inactive", name="Acme Inactive Corp")
    seed.company(slug="acme-suspended", status="suspended", name="Acme Suspended Corp")
    seed.company(slug="acme-cancelled", status="cancelled", name="Acme Cancelled Corp")

    too_short = client.get("/companies?q=a")
    assert too_short.status_code == 200
    assert "between 2 and 100" in too_short.get_data(as_text=True)

    too_long = client.get(f"/companies?q={'x' * 101}")
    assert too_long.status_code == 200
    assert "between 2 and 100" in too_long.get_data(as_text=True)

    wildcard = client.get("/companies?q=%%")
    assert "No company found" in wildcard.get_data(as_text=True)

    found = client.get("/companies?q=Acme")
    html = found.get_data(as_text=True)
    assert found.status_code == 200
    assert "Acme Active Corp" in html
    assert 'href="/c/acme-active"' in html
    assert "Acme Inactive Corp" not in html
    assert "Acme Suspended Corp" not in html
    assert "Acme Cancelled Corp" not in html


def test_company_search_caps_at_20_and_is_rate_limited(seed, strict_app):
    for i in range(25):
        seed.company(slug=f"searchco-{i:02d}", status="active", name=f"SearchCo {i:02d}")
    client = strict_app.test_client()
    page = client.get("/companies?q=SearchCo")
    assert page.status_code == 200
    assert page.get_data(as_text=True).count("Open company page") == 20
    statuses = [client.get("/companies?q=SearchCo").status_code for _ in range(21)]
    assert 429 in statuses


def test_company_public_page_only_opens_for_active_companies(client, seed):
    seed.company(slug="acme", status="active", name="Acme Holdings")
    seed.company(slug="pending-co", status="inactive", name="Pending Co")
    seed.company(slug="paused-co", status="suspended", name="Paused Co")

    active = client.get("/c/acme")
    html = active.get_data(as_text=True)
    assert active.status_code == 200
    assert "Acme Holdings" in html
    assert 'href="/c/acme/login"' in html
    assert 'href="/visitor/login?next=/visitor/companies/acme"' in html
    assert 'href="/visitor/register?next=/visitor/companies/acme"' in html
    assert "Request appointment" not in html

    assert client.get("/c/pending-co").status_code == 404
    assert client.get("/c/paused-co").status_code == 404
    assert client.get("/c/pending-co/login").status_code == 200


def test_responsive_breakpoints_and_static_js(client):
    css = LAYOUTS.read_text()
    assert "@media (min-width: 821px) and (max-width: 1024px)" in css
    assert "@media (max-width: 820px)" in css
    js = client.get("/static/js/app.js")
    assert js.status_code == 200
    design_html = client.get("/_design").get_data(as_text=True)
    assert "Not Attended" in design_html and "Card grid" in design_html and "Pills" in design_html
    assert "Pastel card system" in design_html and "Spot illustration panel" in design_html and "company monogram" in design_html


def test_lagoon_fonts_licences_and_tokens_are_served(client):
    fonts_dir = TOKENS.parents[1] / "fonts"
    for name in ("sora", "source-sans-3", "noto-sans-malayalam"):
        resp = client.get(f"/static/fonts/{name}.ttf")
        assert resp.status_code == 200
        assert resp.data[:4] == b"\x00\x01\x00\x00"
        licence = fonts_dir / f"{name}-OFL.txt"
        assert licence.is_file() and "SIL OPEN FONT LICENSE" in licence.read_text(encoding="utf-8")

    base_css = (TOKENS.parent / "base.css").read_text(encoding="utf-8")
    tokens_css = TOKENS.read_text(encoding="utf-8")
    for family in ('"Sora"', '"Source Sans 3"', '"Noto Sans Malayalam"'):
        assert family in base_css and family in tokens_css
    assert "#0b5f58" in tokens_css and "#f3efe3" in tokens_css and "prefers-color-scheme: dark" in tokens_css


def test_lagoon_hero_monograms_and_strict_csp(client, seed):
    home = client.get("/")
    csp = home.headers.get("Content-Security-Policy", "")
    assert "style-src 'self'" in csp and "script-src 'self'" in csp
    home_html = home.get_data(as_text=True)
    assert "hero-lagoon" in home_html and "hero-panel-light" in home_html
    assert (
        '<img class="hero-art" src="/static/brand/hostly-hero.svg" width="520" height="440" '
        'alt="A visitor\'s route from an approved appointment, through a visitor pass, to the reception desk">'
    ) in home_html
    assert 'method="get" action="/companies" role="search"' in home_html
    assert 'id="q" name="q" type="search"' in home_html and 'aria-describedby="find-company-hint"' in home_html

    for spot in ("spot-desk.svg", "spot-laptop.svg", "spot-pass.svg", "spot-door.svg", "spot-building.svg"):
        assert client.get(f"/static/brand/{spot}").status_code == 200

    for path in PUBLIC_PAGES:
        body = client.get(path).get_data(as_text=True)
        assert 'id="ha-fab"' in body and "Ask Hostly" in body and 'id="ha-panel"' in body and 'class="fab"' not in body

    seed.company(slug="lagoon-co", status="active", name="Lagoon Works")
    search_html = client.get("/companies?q=Lagoon").get_data(as_text=True)
    assert "company-monogram" in search_html and ">LA<" in search_html
    profile_html = client.get("/c/lagoon-co").get_data(as_text=True)
    assert "company-monogram" in profile_html and ">LA<" in profile_html and "spot-building.svg" in profile_html


def test_company_suggest_endpoint_and_access_portal_combobox(client, seed):
    for i in range(10):
        seed.company(slug=f"alpha-{i:02d}", status="active", name=f"Alpha {i}")
    seed.company(slug="alpha-hidden-inactive", status="inactive", name="Hidden Inactive")
    seed.company(slug="alpha-hidden-susp", status="suspended", name="Hidden Suspended")

    access_html = client.get("/access?tab=company").get_data(as_text=True)
    assert 'role="combobox"' in access_html and 'id="company-suggestions"' in access_html
    assert 'data-suggest-url="/api/companies/suggest"' in access_html

    # Short / invalid prefixes safely return empty list
    assert client.get("/api/companies/suggest?q=a").get_json() == {"companies": []}
    assert client.get("/api/companies/suggest?q=invalid!chars").get_json() == {"companies": []}

    # Active only, max 8 items, sorted by code
    resp = client.get("/api/companies/suggest?q=al")
    assert resp.status_code == 200
    items = resp.get_json()["companies"]
    assert len(items) == 8
    assert all(set(item.keys()) == {"code", "name"} for item in items)
    codes = [item["code"] for item in items]
    assert "alpha-hidden-inactive" not in codes and "alpha-hidden-susp" not in codes
    assert codes == [f"alpha-{i:02d}" for i in range(8)]


def test_homepage_lists_approved_companies_two_columns_and_live_search(client, seed, app):
    from io import BytesIO

    from werkzeug.datastructures import FileStorage

    from app.extensions import db
    from app.models import Company
    from app.services.onboarding import validate_and_store_upload

    approved_co = seed.company(slug="horizon-tech", status="active", name="Horizon Tech")
    seed.application(approved_co, status="approved", reference="HST-HOR01")
    seed.company(slug="summit-co", status="active", name="Summit Partners")
    pending_co = seed.company(slug="secret-pending", status="inactive", name="Secret Pending")
    seed.application(pending_co, status="pending", reference="HST-PEN01")
    rejected_co = seed.company(slug="secret-rejected", status="inactive", name="Secret Rejected")
    seed.application(rejected_co, status="rejected", reference="HST-REJ01")
    seed.company(slug="paused-co", status="suspended", name="Paused Co")

    tiny_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
    with app.app_context():
        meta, _ = validate_and_store_upload(
            FileStorage(BytesIO(tiny_png), filename="logo.png", content_type="image/png"),
            kind="image",
            required=True,
        )

    def attach_logo():
        co = db.session.get(Company, approved_co)
        co.logo_stored_name = meta["stored_name"]
        co.logo_content_type = meta["content_type"]
        db.session.commit()

    seed.read(attach_logo)

    # Homepage renders eligible active companies automatically on initial load with 2-column grid
    home_html = client.get("/").get_data(as_text=True)
    assert home_html.count("<section") == 6
    assert "company-cards-grid" in home_html
    assert "Horizon Tech" in home_html and "Kochi, India" in home_html and "Approved" in home_html
    assert "Summit Partners" in home_html
    assert "/c/horizon-tech/branding/logo" in home_html
    assert "/c/horizon-tech" in home_html and "/c/summit-co" in home_html
    assert "Secret Pending" not in home_html
    assert "Secret Rejected" not in home_html
    assert "Paused Co" not in home_html

    # /companies initial listing without ?q shows both active companies cleanly
    dir_html = client.get("/companies").get_data(as_text=True)
    assert "Horizon Tech" in dir_html and "Summit Partners" in dir_html

    # Public logo route serves active company logo safely and hides inactive company
    logo_res = client.get("/c/horizon-tech/branding/logo")
    assert logo_res.status_code == 200
    assert logo_res.headers["X-Content-Type-Options"] == "nosniff"
    assert client.get("/c/secret-pending/branding/logo").status_code == 404
    assert client.get("/c/horizon-tech").status_code == 200

    # Live search JSON: partial & case-insensitive matching, unrelated excluded, clear restores all
    res_match = client.get("/api/companies/search?q=ori")
    assert res_match.status_code == 200
    payload = res_match.get_json()
    assert [c["slug"] for c in payload["companies"]] == ["horizon-tech"]
    assert payload["companies"][0]["location"] == "Kochi, India"
    assert "rep_email" not in str(payload) and "business_email" not in str(payload)

    res_empty = client.get("/api/companies/search?q=DoesNotExistAnywhere")
    assert res_empty.get_json()["companies"] == []

    res_cleared = client.get("/api/companies/search?q=")
    assert {c["slug"] for c in res_cleared.get_json()["companies"]} == {"horizon-tech", "summit-co"}


def test_password_toggle_css_and_two_column_responsive_rules():
    components_css = (TOKENS.parent / "components.css").read_text(encoding="utf-8")
    layouts_css = LAYOUTS.read_text(encoding="utf-8")
    assert ".form .btn:not(.password-toggle)" in components_css
    assert ".form .password-wrap .btn.password-toggle" in components_css
    assert "width: auto" in components_css
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in layouts_css
    assert ".company-cards-grid" in layouts_css
    assert ".page-hero + .section" in layouts_css


def test_public_features_and_homepage_status_accuracy_and_how_it_works_spacing(client):
    home_html = client.get("/").get_data(as_text=True)
    for title in ("Appointments", "Reception", "Check-in and check-out", "Reference check-in", "Company workspaces"):
        assert f'{title} <span class="tag tag-ok">Available</span>' in home_html
    assert 'Bilingual assistant <span class="tag">Planned</span>' in home_html

    features_html = client.get("/features").get_data(as_text=True)
    assert '<h2>Reception and visitors</h2>\n    <span class="tag tag-ok">Available</span>' in features_html
    assert '<h2>Appointments</h2>\n    <span class="tag tag-ok">Available</span>' in features_html
    assert '<h2>The assistant</h2>\n    <span class="tag">Planned</span>' in features_html
    assert '<span class="tag tag-ok">Available</span></div>\n      <h3 class="card-title">Company workspaces</h3>' in features_html
    assert '<span class="tag tag-ok">Available</span></div>\n      <h3 class="card-title">Walk-in registration</h3>' in features_html
    assert '<span class="tag tag-ok">Available</span></div>\n      <h3 class="card-title">Check-in and check-out</h3>' in features_html
    assert '<span class="tag tag-ok">Available</span></div>\n      <h3 class="card-title">Reference check-in</h3>' in features_html
    assert '<span class="tag">Planned</span></div>\n      <h3 class="card-title">Bilingual assistant</h3>' in features_html

    how_html = client.get("/how-it-works").get_data(as_text=True)
    assert "From application submission to a configured front-desk workspace." not in how_html
    assert "brand/spot-pass.svg" in how_html
    assert "1. A company joins" in how_html


def test_shared_footer_excludes_repeated_about_and_how_it_works_while_keeping_nav(client):
    for path in PUBLIC_PAGES:
        html = client.get(path).get_data(as_text=True)
        nav_html = html.split('<nav id="site-nav"', 1)[1].split("</nav>", 1)[0]
        assert 'href="/about"' in nav_html
        assert 'href="/how-it-works"' in nav_html
        footer_html = html.split('<footer class="site-footer">', 1)[1].split("</footer>", 1)[0]
        assert 'href="/about"' not in footer_html
        assert 'href="/how-it-works"' not in footer_html
        assert "hostly-mark.svg" in footer_html
        assert "&copy; Hostly" in footer_html