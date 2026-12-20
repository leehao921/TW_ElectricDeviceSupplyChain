"""The weekly event-factor job runs inside the scheduler container, where the
database is not on localhost — the extractor must honour PG_NEWS_DSN."""
import importlib

import pytest

pytest.importorskip("yfinance")


def _load(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("PG_NEWS_DSN", raising=False)
    else:
        monkeypatch.setenv("PG_NEWS_DSN", value)
    import analysis.event_factor_extractor as mod
    return importlib.reload(mod)


def test_dsn_comes_from_env(monkeypatch):
    dsn = "postgresql://u:p@host.docker.internal:5433/tw_electronics"
    assert _load(monkeypatch, dsn).DB_DSN == dsn


def test_dsn_defaults_to_host_port(monkeypatch):
    assert "localhost:5433/tw_electronics" in _load(monkeypatch, None).DB_DSN
