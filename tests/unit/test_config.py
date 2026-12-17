import pytest

from app.config import Config, TestingConfig, normalise_database_url


def test_database_url_is_normalised_for_psycopg3():
    assert normalise_database_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalise_database_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalise_database_url("") is None


def test_sqlite_is_rejected():
    class SqliteConfig(Config):
        SQLALCHEMY_DATABASE_URI = "sqlite:///x.db"

    with pytest.raises(RuntimeError, match="PostgreSQL"):
        SqliteConfig.validate()


def test_missing_database_url_is_rejected():
    class NoDatabaseConfig(Config):
        SQLALCHEMY_DATABASE_URI = None

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        NoDatabaseConfig.validate()


def test_testing_config_uses_postgres():
    assert TestingConfig.SQLALCHEMY_DATABASE_URI.startswith("postgresql+psycopg://")


def test_tests_cannot_share_the_development_database(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TestingConfig.SQLALCHEMY_DATABASE_URI)
    with pytest.raises(RuntimeError, match="TEST_DATABASE_URL"):
        TestingConfig.validate()