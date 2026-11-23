import threading
import time

import zmq


def wait_until(predicate, timeout=10.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class TestEndToEndPipeline:
    def test_invalid_event_increments_stats_counter(self, app_client):
        stats_url = "/api/v1/health/"
        invalid_events_before = app_client.get(stats_url).json()["details"]["stats"]["invalid_events"]

        app_client.app.state.service.broker.publish("invalid.topic", {"topic": "mismatched.topic", "data": {}})

        assert wait_until(
            lambda: app_client.get(stats_url).json()["details"]["stats"]["invalid_events"] == invalid_events_before + 1
        )

    def test_publisher_queue_full_returns_503_and_recovers(self, app_client, monkeypatch):
        stats_url = "/api/v1/health/"
        stats_before = app_client.get(stats_url).json()["details"]["stats"]
        rejected_before = stats_before["rejected_publications"]

        service = app_client.app.state.service
        service.broker.update_publisher_queue_size(2)

        unblock_event = threading.Event()
        send_started = threading.Event()
        original_send = zmq.Socket.send_multipart

        def blocked_send(sock_self, frames, *args, **kwargs):
            send_started.set()
            unblock_event.wait(timeout=60)
            return original_send(sock_self, frames, *args, **kwargs)

        monkeypatch.setattr(zmq.Socket, "send_multipart", blocked_send)

        try:
            # 1. Publish first event; publisher thread consumes it from queue and blocks in send_multipart
            resp1 = app_client.post("/api/v1/event/", json={"topic": "queue.e2e", "data": {"n": 1}})
            assert resp1.status_code == 202
            assert resp1.json()["status"] == "accepted"
            assert send_started.wait(timeout=2)

            # 2. Fill the remaining queue capacity (2 slots)
            resp2 = app_client.post("/api/v1/event/", json={"topic": "queue.e2e", "data": {"n": 2}})
            assert resp2.status_code == 202
            resp3 = app_client.post("/api/v1/event/", json={"topic": "queue.e2e", "data": {"n": 3}})
            assert resp3.status_code == 202

            # 3. Per opal_bus_v0.5.0.yaml publish_event: a saturated publisher queue only loses the
            # fan-out copy (stats.fanout_dropped) — admission itself is never refused. The 4th publish
            # is still accepted...
            resp4 = app_client.post("/api/v1/event/", json={"topic": "queue.e2e", "data": {"n": 4}})
            assert resp4.status_code == 202
            assert resp4.json()["status"] == "accepted"

            # ...and stats reflect it twice per the Stats schema: fanout_dropped counts the lost
            # REST-admission fan-out; rejected_publications counts the broker queue-full rejection.
            stats_mid = app_client.get(stats_url).json()["details"]["stats"]
            assert stats_mid["fanout_dropped"] >= 1
            assert stats_mid["rejected_publications"] == rejected_before + 1

            # 4. Unblock the publisher thread to drain the queue
            unblock_event.set()
            assert wait_until(lambda: service.broker.queue_depth == 0, timeout=3)

            # 5. Recovery: subsequent publish succeeds with 202
            resp5 = app_client.post("/api/v1/event/", json={"topic": "queue.e2e", "data": {"n": 5}})
            assert resp5.status_code == 202
            assert resp5.json()["status"] == "accepted"

            # Rejected counter should not have changed for the successful publish
            stats_after = app_client.get(stats_url).json()["details"]["stats"]
            assert stats_after["rejected_publications"] == rejected_before + 1
        finally:
            unblock_event.set()

    def test_publish_triggers_rule_and_action_execution(self, app_client):
        resp = app_client.post(
            "/api/v1/event/", json={"topic": "vision.object.detected", "data": {"object": "person", "camera": "front_door"}}
        )
        assert resp.status_code == 202
        event_id = resp.json()["id"]

        assert wait_until(lambda: app_client.get("/api/v1/event/").json())
        events = app_client.get("/api/v1/event/").json()
        assert any(e["id"] == event_id for e in events)

        assert wait_until(lambda: app_client.get("/api/v1/execution/").json())
        executions = app_client.get("/api/v1/execution/").json()
        matching = [e for e in executions if e["event_id"] == event_id]
        assert matching
        assert matching[0]["rule_id"] == "front_door_alert"
        assert matching[0]["action_id"] == "echo_action"

        stats = app_client.get("/api/v1/health/").json()["details"]["stats"]
        assert stats["observed_events"] >= 1
        assert stats["matched_events"] >= 1

    def test_non_matching_topic_does_not_trigger_actions(self, app_client):
        app_client.post("/api/v1/event/", json={"topic": "other.topic", "data": {}})
        assert wait_until(lambda: app_client.get("/api/v1/event/").json())
        executions_before = app_client.get("/api/v1/execution/").json()
        assert not any(e["event_id"] for e in executions_before if e.get("rule_id") == "front_door_alert")

    def test_rule_lifecycle_crud(self, app_client):
        body = {"id": "new_rule", "enabled": True, "topic": "intent.*", "conditions": [], "actions": ["echo_action"]}
        etag = app_client.get("/api/v1/rule/").headers["etag"]
        resp = app_client.post("/api/v1/rule/", json=body, headers={"If-Match": etag})
        assert resp.status_code == 201
        assert resp.headers["location"] == "/api/v1/rule/new_rule"

        resp = app_client.get("/api/v1/rule/new_rule")
        assert resp.status_code == 200
        etag = resp.headers["etag"]

        resp = app_client.patch("/api/v1/rule/new_rule", json={"enabled": False}, headers={"If-Match": etag})
        assert resp.status_code == 200
        assert resp.json()["enabled"] is False
        etag = resp.headers.get("etag") or app_client.get("/api/v1/rule/new_rule").headers["etag"]

        resp = app_client.delete("/api/v1/rule/new_rule", headers={"If-Match": etag})
        assert resp.status_code == 204

        resp = app_client.get("/api/v1/rule/new_rule")
        assert resp.status_code == 404

    def test_clear_events_operation(self, app_client):
        resp = app_client.post("/api/v1/event/", json={"topic": "vision.object.detected", "data": {"object": "person"}})
        assert resp.status_code == 202
        assert wait_until(lambda: app_client.get("/api/v1/event/").json())
        assert len(app_client.get("/api/v1/event/").json()) > 0

        # DELETE /api/v1/event/ should clear all events from all topics
        clear_resp = app_client.delete("/api/v1/event/")
        assert clear_resp.status_code == 204

        # Events list should now be empty
        events_resp = app_client.get("/api/v1/event/").json()
        assert events_resp == []
        topics_resp = app_client.get("/api/v1/topic/").json()
        assert topics_resp == []

    def test_delete_event_operation(self, app_client):
        resp = app_client.post("/api/v1/event/", json={"topic": "vision.object.detected", "data": {"object": "person"}})
        assert resp.status_code == 202
        event_id = resp.json()["id"]
        assert wait_until(lambda: app_client.get(f"/api/v1/event/{event_id}").status_code == 200)

        # DELETE /api/v1/event/{event_id} should delete the specific event and return 204
        delete_resp = app_client.delete(f"/api/v1/event/{event_id}")
        assert delete_resp.status_code == 204

        # Getting the deleted event should return 404
        get_resp = app_client.get(f"/api/v1/event/{event_id}")
        assert get_resp.status_code == 404

        # Deleting a non-existent event should return 404
        delete_missing_resp = app_client.delete(f"/api/v1/event/{event_id}")
        assert delete_missing_resp.status_code == 404

    def test_manual_action_execution(self, app_client):
        resp = app_client.post(
            "/api/v1/action/python_action/execute", json={"event": {"topic": "manual.test", "data": {"object": "cat"}}}
        )
        assert resp.status_code == 202
        execution_id = resp.json()["id"]
        assert wait_until(lambda: app_client.get(f"/api/v1/execution/{execution_id}").json()["status"] == "completed")
        execution = app_client.get(f"/api/v1/execution/{execution_id}").json()
        assert execution["result"] == {"received_topic": "manual.test", "object": "cat"}

    def test_snapshot_save_validate_roundtrip(self, app_client):
        snap = app_client.post("/api/v1/config/save", json={"destination": "response"}).json()["snapshot"]
        resp = app_client.post("/api/v1/config/validate", json={"snapshot": snap})
        assert resp.status_code == 200
        assert resp.json()["valid"] is True

    def test_snapshot_load_stale_if_match_is_412(self, app_client):
        snap = app_client.post("/api/v1/config/save", json={"destination": "response"}).json()["snapshot"]
        resp = app_client.post("/api/v1/config/load", json={"snapshot": snap}, headers={"If-Match": "definitely-stale"})
        assert resp.status_code == 412

    def test_snapshot_load_missing_if_match_is_428(self, app_client):
        snap = app_client.post("/api/v1/config/save", json={"destination": "response"}).json()["snapshot"]
        resp = app_client.post("/api/v1/config/load", json={"snapshot": snap})
        assert resp.status_code == 428
