import re
from pathlib import Path

import pytest

PUBLIC_PAGES = ["/", "/about", "/features", "/how-it-works", "/access"]
TOKENS = Path(__file__).resolve().parents[2] / "app" / "static" / "css" / "tokens.css"


def test_homepage_states_the_company_value(client):
    html = client.get("/").get_data(as_text=True)
    assert "every visit on record" in html
    assert "Every visitor gets a welcome" not in html


def test_homepage_no_longer_uses_the_chat_panel(client):
    html = client.get("/").get_data(as_text=True)
    assert "doorway" not in html
    assert "bubble" not in html


def test_homepage_is_concise_and_leaves_detail_to_other_pages(client):
    html = client.get("/").get_data(as_text=True)
    assert html.count("<section") <= 4
    assert 'href="/features"' in html and 'href="/how-it-works"' in html


@pytest.mark.parametrize("path", PUBLIC_PAGES)
def test_every_public_page_renders_with_shared_navigation(client, path):
    response = client.get(path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    for link in ("/about", "/features", "/how-it-works", "/access"):
        assert f'href="{link}"' in html


def test_current_page_is_marked_in_navigation(client):
    html = client.get("/features").get_data(as_text=True)
    assert 'href="/features" aria-current="page"' in html


def test_access_portal_has_three_cards_and_no_employee_login(client):
    html = client.get("/access").get_data(as_text=True)
    assert html.count('class="panel portal-card"') == 3
    for label in ("Platform Manager", "Company Portal", "Visitor Portal"):
        assert label in html
    assert "Employee Portal" not in html and "Employee sign-in" not in html
    assert "They do not sign in" in html


def test_access_portal_separates_existing_and_new_companies(client):
    html = client.get("/access").get_data(as_text=True)
    assert "Existing company" in html and "New company" in html
    assert html.count("Register your company") == 1


def test_platform_manager_has_no_public_registration(client):
    html = client.get("/access").get_data(as_text=True)
    assert "no public registration" in html
    assert "Register as a Platform Manager" not in html


def test_access_portal_enables_only_the_entry_points_that_work(client):
    html = client.get("/access").get_data(as_text=True)
    assert 'href="/platform/login"' in html
    assert 'action="/access/company"' in html
    assert html.count("disabled") == 2  # company registration and visitor sign-in come later
    assert "opens in the next release" in html.lower()


def test_company_address_lookup(client, seed):
    seed.company(slug="acme")
    found = client.get("/access/company?slug=Acme")
    assert found.status_code == 302 and found.headers["Location"].endswith("/c/acme/login")
    missing = client.get("/access/company?slug=nothing-here")
    assert missing.status_code == 404
    assert "couldn't find a company" in missing.get_data(as_text=True)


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


def test_type_scale_keeps_brand_above_section_headings():
    css = TOKENS.read_text()
    brand = _rem(re.search(r"--fs-brand:\s*([^;]+);", css).group(1))
    h2_max = _rem(re.search(r"--fs-h2:\s*clamp\([^,]+,[^,]+,\s*([^)]+)\)", css).group(1))
    h3 = _rem(re.search(r"--fs-h3:\s*([^;]+);", css).group(1))
    card = _rem(re.search(r"--fs-card:\s*([^;]+);", css).group(1))
    assert brand > h2_max > h3 > card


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