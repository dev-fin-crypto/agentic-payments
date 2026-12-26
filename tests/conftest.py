import pytest


@pytest.fixture(autouse=True)
def _isolate_gateway_db(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_DB_PATH", str(tmp_path / "test_gateway_state.db"))