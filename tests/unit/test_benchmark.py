"""Lightweight tests for benchmark.py scenario isolation and accounting — no real service.
A fake httpx client + fake ZMQ publisher exercise configure_rules and run_scenario offline.
Drain/execution waits are driven by GET /api/v1/event/{id} + /api/v1/execution/?event_id=
visibility (kernel 0.6.0 retires the /health stats counters the old tests polled)."""

from __future__ import annotations

import benchmark


class _Resp:
    def __init__(self, status=200, data=None, headers=None):
        self.status_code = status
        self._data = data
        self.headers = headers or {}
        self.text = ""

    def json(self):
        return self._data


class FakeClient:
    """Events become visible when their id is in ``visible_events``; executions resolve via
    ``executions`` mapping event_id -> record (or list)."""

    def __init__(self, rules=None, publish_statuses=None, delete_status=204, visible_events=None, executions=None):
        self._rules = list(rules or [])
        self._publish_statuses = list(publish_statuses or [])
        self._delete_status = delete_status
        self.visible_events = set(visible_events or [])
        self.executions = dict(executions or {})
        self.deleted = []
        self.created = []

    def get(self, url, timeout=None, params=None, **kw):
        if url.endswith("/api/v1/rule/"):
            return _Resp(200, self._rules, {"etag": '"r1"'})
        if "/api/v1/event/" in url and not url.endswith("/api/v1/event/"):
            eid = url.rsplit("/", 1)[1]
            if eid in self.visible_events:
                return _Resp(200, {"id": eid, "topic": "bench.throughput"})
            return _Resp(404, {"error": {"code": "not_found"}})
        if url.endswith("/api/v1/execution/"):
            eid = (params or {}).get("event_id")
            rec = self.executions.get(eid)
            return _Resp(200, [rec] if rec else [])
        return _Resp(200, {}, {"etag": '"r1"'})

    def post(self, url, json=None, timeout=None, **kw):
        if url.endswith("/api/v1/rule/"):
            self.created.append(json["id"])
            self._rules.append({"id": json["id"]})
            return _Resp(201)
        if url.endswith("/api/v1/event/"):
            status = self._publish_statuses.pop(0) if self._publish_statuses else 202
            return _Resp(status, {"id": (json or {}).get("id") or "auto-id"})
        return _Resp(202, {})

    def delete(self, url, headers=None, timeout=None, **kw):
        rid = url.rsplit("/", 1)[1]
        self.deleted.append(rid)
        if self._delete_status == 204:
            self._rules = [r for r in self._rules if r["id"] != rid]
        return _Resp(self._delete_status)


class VisibleMarkerClient(FakeClient):
    """Any event-detail GET marks the queried id visible (the benchmark only ever polls the
    marker event), and any execution lookup returns a record in ``exec_status`` for the
    requested event_id. Works for both REST and ZMQ modes."""

    def __init__(self, *a, exec_status="completed", **kw):
        super().__init__(*a, **kw)
        self._exec_status = exec_status

    def get(self, url, timeout=None, params=None, **kw):
        if "/api/v1/event/" in url and not url.endswith("/api/v1/event/"):
            self.visible_events.add(url.rsplit("/", 1)[1])
        if url.endswith("/api/v1/execution/") and self._exec_status:
            eid = (params or {}).get("event_id")
            if eid:
                self.executions.setdefault(eid, {"id": "ex1", "event_id": eid, "status": self._exec_status})
        return super().get(url, timeout=timeout, params=params, **kw)


class FakePub:
    def __init__(self, fail=False):
        self.sent = 0
        self._fail = fail

    def send_multipart(self, frames):
        if self._fail:
            import zmq

            raise zmq.ZMQError("send failed")
        self.sent += 1


class TestConfigureRulesIsolation:
    def test_prior_bench_rules_removed_before_create(self):
        client = FakeClient(rules=[{"id": "bench_rule_old_0"}, {"id": "user_rule"}, {"id": "bench_rule_old_1"}])
        benchmark.configure_rules(client, "http://x", 3, "tag")
        assert sorted(client.deleted) == ["bench_rule_old_0", "bench_rule_old_1"]
        assert "user_rule" not in client.deleted
        assert len(client.created) == 3

    def test_exact_rule_count_created(self):
        client = FakeClient()
        benchmark.configure_rules(client, "http://x", 25, "t")
        assert client.created == [f"bench_rule_t_{i}" for i in range(25)]


class TestRunScenarioAccounting:
    def test_counts_and_status_ok(self):
        client = VisibleMarkerClient()
        row = benchmark.run_scenario(client, FakePub(), "http://x", "t", mode="zmq", rate_per_min=600, duration_s=1, rule_count=1)
        assert row["sent"] == 10 and row["failed"] == 0
        assert row["status"] == "ok"
        assert row["drain_s"] == 0.0 and row["exec_s"] == 0.0

    def test_failed_rest_publishes_counted(self, monkeypatch):
        monkeypatch.setattr(benchmark, "DRAIN_TIMEOUT_S", 0.3)
        # last publish fails -> marker never sent -> drain fails immediately
        client = FakeClient(publish_statuses=[202, 500, 202, 500, 500])
        row = benchmark.run_scenario(
            client, FakePub(), "http://x", "t", mode="rest", rate_per_min=300, duration_s=1, rule_count=1
        )
        assert row["sent"] == 2 and row["failed"] == 3 and row["status"] == "incomplete"

    def test_drain_timeout_reports_incomplete(self, monkeypatch):
        monkeypatch.setattr(benchmark, "DRAIN_TIMEOUT_S", 0.3)
        client = FakeClient()  # marker never becomes visible
        row = benchmark.run_scenario(client, FakePub(), "http://x", "t", mode="zmq", rate_per_min=600, duration_s=1, rule_count=1)
        assert row["status"] == "incomplete"
        assert row["drain_s"] == f">{0.3}"

    def test_failed_rule_deletion_fails_fast(self):
        client = FakeClient(rules=[{"id": "bench_rule_old_0"}], delete_status=500)
        import pytest

        with pytest.raises(AssertionError, match="DELETE"):
            benchmark.configure_rules(client, "http://x", 1, "tag")

    def test_leftover_rules_detected(self):
        """A delete reporting success but leaving the rule behind must fail configuration."""

        class Undeletable(FakeClient):
            def delete(self, url, headers=None, timeout=None, **kw):
                return _Resp(204)  # claims success but silently keeps everything

        client = Undeletable(rules=[{"id": "bench_rule_ghost_0"}])
        import pytest

        with pytest.raises(AssertionError, match="unexpected benchmark rules"):
            benchmark.configure_rules(client, "http://x", 1, "tag")

    def test_failed_rest_publishes_mark_incomplete(self, monkeypatch):
        monkeypatch.setattr(benchmark, "DRAIN_TIMEOUT_S", 0.3)
        client = FakeClient(publish_statuses=[500, 500])
        row = benchmark.run_scenario(
            client, FakePub(), "http://x", "t", mode="rest", rate_per_min=120, duration_s=1, rule_count=1
        )
        assert row["failed"] == 2 and row["status"] == "incomplete"

    def test_unobserved_zmq_events_mark_incomplete(self, monkeypatch):
        monkeypatch.setattr(benchmark, "DRAIN_TIMEOUT_S", 0.3)
        # marker never lands (e.g. PUB slow-joiner drop) -> drain timeout
        client = FakeClient()
        row = benchmark.run_scenario(client, FakePub(), "http://x", "t", mode="zmq", rate_per_min=600, duration_s=1, rule_count=1)
        assert row["sent"] == 10 and row["status"] == "incomplete"

    def test_incomplete_execution_marked(self, monkeypatch):
        monkeypatch.setattr(benchmark, "DRAIN_TIMEOUT_S", 0.3)
        # marker lands but its execution stays nonterminal -> exec_s exceeds the budget
        client = VisibleMarkerClient(exec_status="running")
        row = benchmark.run_scenario(client, FakePub(), "http://x", "t", mode="zmq", rate_per_min=600, duration_s=1, rule_count=1)
        assert row["status"] == "incomplete"
        assert row["exec_s"] == f">{0.3}"

    def test_no_rules_skips_execution_wait(self):
        client = VisibleMarkerClient()
        row = benchmark.run_scenario(client, FakePub(), "http://x", "t", mode="zmq", rate_per_min=600, duration_s=1, rule_count=0)
        assert row["status"] == "ok" and row["exec_s"] is None
