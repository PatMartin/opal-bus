"""Readiness gating internals: executor liveness, rejected config reloads, publish refusal.

The kernel v0.7.0 contract retires the ``GET /api/v1/health/*`` surface entirely — readiness is no
longer an HTTP concept. ``service.is_ready()`` remains the internal gate that ``POST /api/v1/event/``
consults before admitting an event; these tests exercise that gate directly plus the publish
consistency the health probes used to assert.
"""

from __future__ import annotations

import time

from opal_event.zeromq_broker import Broker


def _wait_until(predicate, timeout=3.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class TestReadinessGate:
    def test_healthy_service_is_ready(self, app_client):
        service = app_client.app.state.service
        assert service.is_ready()
        assert service.is_database_ready()

    def test_dead_worker_fails_readiness(self, app_client):
        service = app_client.app.state.service
        worker = service.executor._workers[0]
        service.executor._worker_events[worker].set()  # ask that one worker to exit
        assert _wait_until(lambda: not worker.is_alive())
        assert service.executor.healthy is False
        assert service.is_ready() is False

    def test_rejected_reload_keeps_readiness(self, app_client):
        """A rejected config edit sets reload_failed but readiness survives — last-good still runs."""
        service = app_client.app.state.service
        config_path = service.config.path
        original = config_path.read_text(encoding="utf-8")

        config_path.write_text("bogus: [unclosed\n", encoding="utf-8")
        assert service.config.reload_from_disk() is False
        assert service.config.reload_failed is True
        assert service.is_ready()  # last-good configuration remains operational

        # Recovery: a subsequent valid reload clears the failure indication.
        recovered = original.replace("queue_size: 10", "queue_size: 8")
        assert recovered != original
        config_path.write_text(recovered, encoding="utf-8")
        assert service.config.reload_from_disk() is True
        assert service.config.reload_failed is False

    def test_database_failure_fails_readiness(self, app_client):
        service = app_client.app.state.service
        service.db.close()
        assert service.is_database_ready() is False
        assert service.is_ready() is False

    def test_broker_failure_fails_readiness(self, app_client, monkeypatch):
        monkeypatch.setattr(Broker, "running", property(lambda self: False))
        assert service_ready(app_client) is False


def service_ready(app_client) -> bool:
    return app_client.app.state.service.is_ready()


class TestPublishReadinessConsistency:
    """POST /api/v1/event/ and service.is_ready() share one authoritative check: whatever makes
    the gate fail must also refuse publication with 503."""

    @staticmethod
    def _publish(app_client):
        return app_client.post("/api/v1/event/", json={"topic": "test.probe", "data": {}})

    def test_healthy_service_accepts_and_is_ready(self, app_client):
        assert app_client.app.state.service.is_ready()
        assert self._publish(app_client).status_code == 202

    def test_broker_failure_blocks_publication_and_readiness(self, app_client, monkeypatch):
        monkeypatch.setattr(Broker, "running", property(lambda self: False))
        assert service_ready(app_client) is False
        assert self._publish(app_client).status_code == 503

    def test_dead_worker_blocks_publication_and_readiness(self, app_client):
        service = app_client.app.state.service
        worker = service.executor._workers[0]
        service.executor._worker_events[worker].set()
        assert _wait_until(lambda: not worker.is_alive())
        assert service_ready(app_client) is False
        assert self._publish(app_client).status_code == 503

    def test_database_failure_blocks_publication_and_readiness(self, app_client):
        app_client.app.state.service.db.close()
        assert service_ready(app_client) is False
        assert self._publish(app_client).status_code == 503


class TestReadinessProbeCost:
    """Readiness and publication gating must use the constant-cost ping, not list_topics
    (which scans event history with SELECT DISTINCT)."""

    def test_ping_does_not_touch_event_history(self, app_client):
        service = app_client.app.state.service
        calls = []
        original = service.db.list_topics
        service.db.list_topics = lambda *a, **kw: calls.append(1) or original(*a, **kw)
        assert service.is_ready()
        assert service.is_database_ready()
        assert calls == [], "readiness probe invoked list_topics (event-history scan)"

    def test_publication_uses_ping_not_list_topics(self, app_client):
        service = app_client.app.state.service
        calls = []
        original = service.db.list_topics
        service.db.list_topics = lambda *a, **kw: calls.append(1) or original(*a, **kw)
        assert app_client.post("/api/v1/event/", json={"topic": "test.probe", "data": {}}).status_code == 202
        assert calls == [], "publish readiness check invoked list_topics"

    def test_readiness_fails_on_closed_database(self, app_client):
        service = app_client.app.state.service
        service.db.close()
        assert service.is_database_ready() is False
        assert service.is_ready() is False
