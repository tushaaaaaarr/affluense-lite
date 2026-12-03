"""Keep test runs out of the real cost log and the real follow-on ledger."""
import sqlite3
import sys
import pathlib

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

from engine.shared import auth, config, costlog
from engine.steps import followon

TEST_ADMIN = {"id": 1, "email": "admin@test.local", "name": "Test admin", "role": "admin", "active": 1,
              "created_at": "", "last_login": None}


@pytest.fixture(autouse=True)
def signed_in_as_admin(monkeypatch, request):
    """API tests run as an admin; tests marked real_auth go through the real sign-in instead."""
    monkeypatch.setattr(auth, "_db", auth.connect(":memory:"))
    if request.node.get_closest_marker("real_auth"):
        yield
        return
    from backend import app as api
    api.app.dependency_overrides[api.current_user] = lambda: TEST_ADMIN
    yield
    api.app.dependency_overrides.pop(api.current_user, None)


@pytest.fixture(autouse=True)
def isolated_logs(monkeypatch, tmp_path):
    # tests use their own fake clients, whatever provider .env picks for real runs
    monkeypatch.setattr(config, "PROVIDER", "anthropic")
    monkeypatch.setattr(config, "MODEL", "claude-haiku-5-5")
    monkeypatch.setattr(costlog, "CSV_PATH", tmp_path / "cost_log.csv")
    monkeypatch.setattr(costlog, "RUNS_PATH", tmp_path / "runs.csv")
    out_dir = tmp_path / "outputs"
    out_dir.mkdir()
    monkeypatch.setattr(config, "OUT_DIR", out_dir)
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.execute("create table ledger (name text, event text, link text, amount_high real)")
    db.execute("create table web_cache (key text primary key, urls text)")
    monkeypatch.setattr(followon, "_db", db)
