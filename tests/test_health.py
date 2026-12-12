from __future__ import annotations

from starlette.testclient import TestClient

from src import config, health, metrics


def test_health_and_metrics(monkeypatch):
    state = {"ok": True}

    def source():
        return state["ok"], {
            "reason": None if state["ok"] else "stuck",
            "activity": "idle",
        }

    client = TestClient(health.create_app(source))
    response = client.get("/health")
    assert response.status_code == 200 and response.json() == {
        "ok": True,
        "reason": None,
    }
    state["ok"] = False
    response = client.get("/health")
    assert response.status_code == 503 and response.json()["reason"] == "stuck"
    monkeypatch.setattr(config, "HEALTH_DEBUG", True)
    assert client.get("/health").json()["activity"] == "idle"
    metrics.NOTIFICATIONS.labels(kind="new", status="sent").inc()
    text = client.get("/metrics").text
    assert 'iks_notifications_total{kind="new",status="sent"}' in text
    assert client.get("/").status_code == 404
    assert client.post("/health").status_code == 405
