from __future__ import annotations

import importlib

import pytest

from src import config


@pytest.fixture
def reload(monkeypatch):
    """Reload src.config with some environment variables."""

    def _reload(**env):
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        module = importlib.reload(config)
        return module

    yield _reload
    monkeypatch.undo()
    importlib.reload(config)


def test_defaults(reload):
    cfg = reload()
    assert cfg.IKEA_COUNTRY == "it" and cfg.IKEA_LANGUAGE == "it"
    assert cfg.offers_url().endswith("/offers/public/it/it")
    assert cfg.stores_url() == (
        "https://www.ikea.com/it/it/meta-data/informera/stores-suggested-detailed.json"
    )
    assert cfg.SCAN_INTERVAL_SECONDS == 600 and cfg.IKEA_PAGE_SIZE == 64
    assert cfg.SQLITE_JOURNAL_MODE == "wal"
    assert cfg.TELEGRAM_BOT_TOKEN is None and cfg.TELEGRAM_CHAT_IDS == ()
    assert "TELEGRAM_BOT_TOKEN is not set" in " ".join(cfg.validate())


def test_tolerant_parsing(reload):
    cfg = reload(
        SCAN_INTERVAL_SECONDS="6e+02",
        IKEA_PAGE_SIZE="500",
        IKEA_MAX_RETRIES="lots",
        SCAN_ON_START="maybe",
        LOG_LEVEL="chatty",
        SQLITE_JOURNAL_MODE="MEMORY",
        IKEA_COUNTRY="ITA",
        IKEA_TIMEOUT_SECONDS="inf",
    )
    assert cfg.SCAN_INTERVAL_SECONDS == 600
    assert cfg.IKEA_PAGE_SIZE == 64
    assert cfg.IKEA_MAX_RETRIES == 3
    assert cfg.SCAN_ON_START is True
    assert cfg.LOG_LEVEL == "INFO"
    assert cfg.SQLITE_JOURNAL_MODE == "wal"
    assert cfg.IKEA_COUNTRY == "it"
    assert cfg.IKEA_TIMEOUT_SECONDS == 20.0
    warnings = " ".join(cfg.CONFIG_WARNINGS)
    for name in (
        "IKEA_PAGE_SIZE",
        "IKEA_MAX_RETRIES",
        "SCAN_ON_START",
        "LOG_LEVEL",
        "SQLITE_JOURNAL_MODE",
        "IKEA_COUNTRY",
        "IKEA_TIMEOUT_SECONDS",
    ):
        assert name in warnings


def test_chat_ids_and_locale(reload):
    cfg = reload(
        TELEGRAM_CHAT_IDS="42, -1001234567890,@offerte_ikea, nope ,42",
        IKEA_COUNTRY="SE",
        IKEA_LANGUAGE="sv",
        TELEGRAM_BOT_TOKEN="123:abc",
        IKEA_PROXY="socks5://user:s3cret@proxy:1080",
    )
    assert cfg.TELEGRAM_CHAT_IDS == ("42", "-1001234567890", "@offerte_ikea")
    assert "nope" in " ".join(cfg.CONFIG_WARNINGS)
    assert cfg.offers_url().endswith("/se/sv")
    assert any("IKEA_PROXY" in problem for problem in cfg.validate())
    assert "s3cret" not in " ".join(cfg.validate()) and cfg.IKEA_PROXY is None
    summary = cfg.summary()
    assert summary["telegram_configured"] and summary["telegram_env_recipients"] == 3
    assert "123:abc" not in str(summary)


def test_proxy_credentials_are_redacted(reload):
    cfg = reload(IKEA_PROXY="http://user:s3cret@proxy:3128")
    assert cfg.IKEA_PROXY == "http://user:s3cret@proxy:3128"
    assert cfg.proxy_password() == "s3cret"
    assert cfg.redact_url(cfg.IKEA_PROXY) == "http://user:***@proxy:3128"
    assert cfg.redact_url("http://proxy:3128") == "http://proxy:3128"
    assert cfg.summary()["ikea_proxy_configured"] is True
