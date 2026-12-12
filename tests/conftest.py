"""Shared fixtures of the whole test suite.

Every test gets its own SQLite file (``DB_PATH`` in a temporary directory),
so no test ever touches ``data/`` or another test's rows. Tests never reach
the network: the IKEA and Telegram clients are exercised with
``httpx.MockTransport``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

# Proxies of the developer's shell: httpx honours them, the tests must not.
_PROXY_VARIABLES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


@pytest.fixture(autouse=True)
def _no_environment_proxy(monkeypatch):
    for name in _PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture(autouse=True)
def db_path(tmp_path: Path, monkeypatch) -> Path:
    """A fresh database file for each test (created on first use)."""
    path = tmp_path / "db" / "ikea_tracker.db"
    monkeypatch.setenv("DB_PATH", str(path))
    return path
