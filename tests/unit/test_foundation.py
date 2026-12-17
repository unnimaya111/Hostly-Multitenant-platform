import pytest

from app import create_app


def test_home_page_renders_with_product_name(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Hostly" in response.data


def test_health_endpoint(client):
    assert client.get("/health").get_json() == {"status": "ok", "product": "Hostly"}


def test_unknown_page_shows_friendly_html(client):
    response = client.get("/nope")
    assert response.status_code == 404
    assert b"find that page" in response.data


def test_unknown_api_path_returns_json(client):
    response = client.get("/api/nope")
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == 404


def test_security_headers_present(client):
    headers = client.get("/").headers
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"


def test_design_preview_available_in_testing(client):
    assert client.get("/_design").status_code == 200


def test_production_refuses_to_start_without_secrets(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        create_app("production")
