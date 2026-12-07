import sqlite3
from datetime import UTC, datetime

from opal_bus.db import Database


def make_event(event_id: str, topic: str = "vision.object.detected", source: str = "test") -> dict:
    return {"id": event_id, "topic": topic, "source": source, "timestamp": "2026-01-01T00:00:00Z", "data": {"n": event_id}}


class TestDatabaseEvents:
    def test_insert_and_get_event(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event(make_event("e1"))
        event = db.get_event("e1")
        assert event is not None
        assert event["topic"] == "vision.object.detected"
        assert event["data"] == {"n": "e1"}

    def test_get_missing_event_returns_none(self, tmp_path):
        db = Database(tmp_path / "t.db")
        assert db.get_event("missing") is None

    def test_list_events_limit(self, tmp_path):
        db = Database(tmp_path / "t.db")
        for i in range(5):
            db.insert_event(make_event(f"e{i}"))
        assert len(db.list_events(limit=2)) == 2
        assert len(db.list_events(limit=4)) == 4

    def test_list_events_filters_by_topic(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event(make_event("e1", topic="vision.object.detected"))
        db.insert_event(make_event("e2", topic="intent.recognized"))
        items = db.list_events(topic="intent.recognized")
        assert [e["id"] for e in items] == ["e2"]

    def test_list_topics_distinct(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event(make_event("e1", topic="a.b"))
        db.insert_event(make_event("e2", topic="a.b"))
        db.insert_event(make_event("e3", topic="c.d"))
        assert db.list_topics() == ["a.b", "c.d"]

    def test_clear_events(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event(make_event("e1", topic="a.b"))
        db.insert_event(make_event("e2", topic="c.d"))
        assert len(db.list_topics()) == 2
        events = db.list_events()
        assert len(events) == 2

        db.clear_events()

        events_after = db.list_events()
        assert len(events_after) == 0
        assert db.list_topics() == []

    def test_delete_event(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event(make_event("e1", topic="a.b"))
        db.insert_event(make_event("e2", topic="c.d"))
        assert db.delete_event("e1") is True
        assert db.get_event("e1") is None
        assert db.get_event("e2") is not None
        assert db.delete_event("e1") is False
        assert db.delete_event("non_existent") is False


class TestDatabaseExecutions:
    def test_insert_update_get_execution(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_execution(
            {"id": "x1", "action_id": "a1", "status": "queued", "trigger": "manual", "created_at": "2026-01-01T00:00:00Z"}
        )
        db.update_execution("x1", status="completed", result={"ok": True})
        execution = db.get_execution("x1")
        assert execution["status"] == "completed"
        assert execution["result"] == {"ok": True}

    def test_list_executions_filters_by_status(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_execution({"id": "x1", "action_id": "a1", "status": "completed", "trigger": "manual", "created_at": "t"})
        db.insert_execution({"id": "x2", "action_id": "a1", "status": "failed", "trigger": "manual", "created_at": "t"})
        items = db.list_executions(status="failed")
        assert [e["id"] for e in items] == ["x2"]

    def test_cleanup_retention_removes_old_rows(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event({"id": "old", "topic": "a", "source": "s", "timestamp": "2000-01-01T00:00:00Z", "data": {}})
        db.insert_execution(
            {"id": "old", "action_id": "a1", "status": "completed", "trigger": "manual", "created_at": "2000-01-01T00:00:00Z"}
        )
        db.cleanup_retention(retention_days=7)
        assert db.get_event("old") is None
        assert db.get_execution("old") is None


class TestReconcileInterrupted:
    def _row(self, eid, status, **kw):
        row = {
            "id": eid,
            "action_id": "a1",
            "status": status,
            "trigger": "manual",
            "created_at": "2026-01-01T00:00:00Z",
            "action_revision": "rev123",
        }
        row.update(kw)
        return row

    def test_queued_becomes_dropped(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_execution(self._row("q1", "queued"))
        assert db.reconcile_interrupted_executions() == 1
        row = db.get_execution("q1")
        assert row["status"] == "dropped"
        assert row["error_code"] == "service_restart"
        assert row["started_at"] is None and row["finished_at"] is not None
        assert row["created_at"] == "2026-01-01T00:00:00Z" and row["action_revision"] == "rev123"

    def test_running_becomes_failed(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_execution(self._row("r1", "running", started_at="2026-01-01T00:00:01Z"))
        assert db.reconcile_interrupted_executions() == 1
        row = db.get_execution("r1")
        assert row["status"] == "failed"
        assert row["error_code"] == "service_restart"
        assert row["started_at"] == "2026-01-01T00:00:01Z" and row["finished_at"] is not None

    def test_legacy_succeeded_rows_migrate_to_completed(self, tmp_path):
        """v0.1.0 lifecycle rename: a DB written by v1.7.1 (status='succeeded') reopens with
        'completed' so pre-migration execution history stays readable."""
        path = tmp_path / "t.db"
        db = Database(path)
        db.insert_execution(self._row("e1", "completed", finished_at="2026-01-02T00:00:00Z"))
        with db._lock, db._conn:
            db._conn.execute("UPDATE executions SET status='succeeded' WHERE id='e1'")
        db.close()
        db = Database(path)
        assert db.get_execution("e1")["status"] == "completed"
        db.close()

    def test_terminal_rows_untouched(self, tmp_path):
        db = Database(tmp_path / "t.db")
        for i, s in enumerate(("completed", "failed", "timed_out", "dropped")):
            db.insert_execution(self._row(f"e{i}", s, finished_at="2026-01-02T00:00:00Z"))
        assert db.reconcile_interrupted_executions() == 0
        for i, s in enumerate(("completed", "failed", "timed_out", "dropped")):
            row = db.get_execution(f"e{i}")
            assert row["status"] == s and row["finished_at"] == "2026-01-02T00:00:00Z"

    def test_idempotent_repeat(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_execution(self._row("q1", "queued"))
        db.insert_execution(self._row("r1", "running"))
        assert db.reconcile_interrupted_executions() == 2
        assert db.reconcile_interrupted_executions() == 0
        assert db.get_execution("q1")["status"] == "dropped"
        assert db.get_execution("r1")["status"] == "failed"

    def test_empty_history(self, tmp_path):
        db = Database(tmp_path / "t.db")
        assert db.reconcile_interrupted_executions() == 0


class TestRetention:
    """cleanup_retention uses real chronological comparison, not lexical string compare."""

    def _event(self, eid, ts):
        return {"id": eid, "topic": "a.b", "source": "t", "timestamp": ts, "data": {}}

    def _exec(self, eid, ts):
        return {"id": eid, "action_id": "a1", "status": "completed", "trigger": "manual", "created_at": ts}

    def test_expired_event_deleted(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event(self._event("old", "2020-01-01T00:00:00Z"))
        db.insert_event(self._event("new", "2999-01-01T00:00:00Z"))
        assert db.cleanup_retention(7) == 1
        assert db.get_event("old") is None and db.get_event("new") is not None

    def test_expired_execution_deleted(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_execution(self._exec("old", "2020-01-01T00:00:00Z"))
        db.insert_execution(self._exec("new", "2999-01-01T00:00:00Z"))
        assert db.cleanup_retention(7) == 1
        assert db.get_execution("old") is None and db.get_execution("new") is not None

    def test_nonexpired_records_kept(self, tmp_path):
        db = Database(tmp_path / "t.db")
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        db.insert_event(self._event("e", now))
        db.insert_execution(self._exec("x", now))
        assert db.cleanup_retention(7) == 0

    def test_same_day_earlier_time_is_deleted(self, tmp_path, monkeypatch):
        # The old lexical compare kept this row: '...T01:..Z' < '... 12:00:00' is False
        # because 'T' > ' '. With chronological comparison it must be deleted.
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)

        import opal_bus.db as db_module

        monkeypatch.setattr(db_module, "datetime", Frozen)
        db = Database(tmp_path / "t.db")
        db.insert_event(self._event("morning", "2026-01-10T01:00:00Z"))
        assert db.cleanup_retention(0) == 1
        assert db.get_event("morning") is None

    def test_exactly_at_cutoff_is_kept_and_one_microsecond_older_is_deleted(self, tmp_path, monkeypatch):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)

        import opal_bus.db as db_module

        monkeypatch.setattr(db_module, "datetime", Frozen)
        db = Database(tmp_path / "t.db")
        db.insert_event(self._event("at", "2026-01-03T12:00:00Z"))  # exactly now - 7 days
        db.insert_event(self._event("older", "2026-01-03T11:59:59.999999Z"))
        assert db.cleanup_retention(7) == 1
        assert db.get_event("at") is not None
        assert db.get_event("older") is None

    def test_repeated_cleanup_is_idempotent(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event(self._event("old", "2020-01-01T00:00:00Z"))
        assert db.cleanup_retention(7) == 1
        assert db.cleanup_retention(7) == 0

    def test_timezone_offsets_normalized(self, tmp_path, monkeypatch):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)

        import opal_bus.db as db_module

        monkeypatch.setattr(db_module, "datetime", Frozen)
        db = Database(tmp_path / "t.db")
        # 14:00+02:00 == 12:00 UTC -> exactly at cutoff -> kept; 11:59:59.999999+02:00 -> deleted
        db.insert_event(self._event("off-eq", "2026-01-03T14:00:00+02:00"))
        db.insert_event(self._event("off-old", "2026-01-03T13:59:59.999999+02:00"))
        assert db.cleanup_retention(7) == 1
        assert db.get_event("off-eq") is not None and db.get_event("off-old") is None

    def test_legacy_and_fraction_formats(self, tmp_path, monkeypatch):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)

        import opal_bus.db as db_module

        monkeypatch.setattr(db_module, "datetime", Frozen)
        db = Database(tmp_path / "t.db")
        # no 'Z' suffix (legacy), no fraction, and a 1-digit fraction — all boundary-consistent
        db.insert_event(self._event("no-z", "2026-01-03T12:00:00"))
        db.insert_event(self._event("frac1", "2026-01-03T12:00:00.5Z"))
        db.insert_event(self._event("old-legacy", "2020-01-01 00:00:00"))
        assert db.cleanup_retention(7) == 1
        assert db.get_event("no-z") is not None
        assert db.get_event("frac1") is not None
        assert db.get_event("old-legacy") is None

    def test_both_tables_boundary_and_repeat(self, tmp_path, monkeypatch):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)

        import opal_bus.db as db_module

        monkeypatch.setattr(db_module, "datetime", Frozen)
        db = Database(tmp_path / "t.db")
        db.insert_event(self._event("e-old", "2026-01-03T11:59:59.999999Z"))
        db.insert_execution(self._exec("x-old", "2026-01-03T11:59:59.999999Z"))
        db.insert_event(self._event("e-at", "2026-01-03T12:00:00Z"))
        db.insert_execution(self._exec("x-at", "2026-01-03T12:00:00Z"))
        assert db.cleanup_retention(7) == 2
        assert db.cleanup_retention(7) == 0
        assert db.get_event("e-at") is not None and db.get_execution("x-at") is not None

    def test_offset_crossing_utc_date_events(self, tmp_path, monkeypatch):
        """+13:00 shifts the local date forward — raw-string day comparisons would miss rows
        that are actually expired in UTC."""

        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)

        import opal_bus.db as db_module

        monkeypatch.setattr(db_module, "datetime", Frozen)
        db = Database(tmp_path / "t.db")
        # cutoff = 2026-01-03T12:00:00Z
        db.insert_event(self._event("fwd-old", "2026-01-04T00:30:00+13:00"))  # = Jan 3 11:30Z -> delete
        db.insert_event(self._event("fwd-eq", "2026-01-05T01:00:00+13:00"))  # = Jan 4 12:00Z -> keep
        db.insert_event(self._event("fwd-new", "2026-01-04T01:30:00+13:00"))  # = Jan 3 12:30Z -> keep
        assert db.cleanup_retention(7) == 1
        assert db.get_event("fwd-old") is None
        assert db.get_event("fwd-eq") is not None
        assert db.get_event("fwd-new") is not None

    def test_offset_crossing_utc_date_executions(self, tmp_path, monkeypatch):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)

        import opal_bus.db as db_module

        monkeypatch.setattr(db_module, "datetime", Frozen)
        db = Database(tmp_path / "t.db")
        db.insert_execution(self._exec("x-fwd-old", "2026-01-04T00:30:00+13:00"))  # Jan 3 11:30Z
        db.insert_execution(self._exec("x-fwd-new", "2026-01-04T01:30:00+13:00"))  # Jan 3 12:30Z
        db.insert_execution(self._exec("x-back", "2026-01-02T23:30:00-05:00"))  # Jan 3 04:30Z -> delete
        db.insert_execution(self._exec("x-back-new", "2026-01-03T10:00:00-05:00"))  # Jan 3 15:00Z -> keep
        assert db.cleanup_retention(7) == 2
        assert db.get_execution("x-fwd-old") is None
        assert db.get_execution("x-back") is None
        assert db.get_execution("x-fwd-new") is not None
        assert db.get_execution("x-back-new") is not None


class TestPing:
    def test_ping_healthy_database(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.ping()  # raises nothing
        db.close()

    def test_ping_closed_database_raises(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.close()
        try:
            db.ping()
            raise AssertionError("ping on closed db did not raise")
        except sqlite3.ProgrammingError:
            pass


class TestTimeFilters:
    """list_events from/to must compare chronologically in UTC, not as raw strings."""

    @staticmethod
    def _db(tmp_path):
        db = Database(tmp_path / "t.db")
        for eid, ts in [
            ("eq-z", "2026-01-10T12:00:00Z"),
            ("eq-off", "2026-01-10T14:00:00+02:00"),  # same instant as eq-z
            ("frac", "2026-01-10T12:00:00.000001Z"),
            ("day", "2026-01-10T23:30:00-02:00"),  # = Jan 11 01:30Z
        ]:
            db.insert_event({"id": eid, "topic": "a.b", "source": "t", "timestamp": ts, "data": {}})
        return db

    def test_equivalent_instants_with_different_offsets(self, tmp_path):
        db = self._db(tmp_path)
        items = db.list_events(time_from="2026-01-10T12:00:00Z", time_to="2026-01-10T12:00:00Z")
        assert {e["id"] for e in items} == {"eq-z", "eq-off"}  # same instant, different formats

    def test_offset_param_matches_z_stored(self, tmp_path):
        db = self._db(tmp_path)
        items = db.list_events(time_from="2026-01-10T14:00:00+02:00")
        assert {e["id"] for e in items} >= {"eq-z", "eq-off"}

    def test_microsecond_boundary(self, tmp_path):
        db = self._db(tmp_path)
        items = db.list_events(time_to="2026-01-10T12:00:00.000000Z")
        assert {e["id"] for e in items} == {"eq-z", "eq-off"}  # frac (1us later) excluded
        items = db.list_events(time_from="2026-01-10T12:00:00.000001Z")
        ids = {e["id"] for e in items}
        assert "frac" in ids and "eq-z" not in ids

    def test_utc_date_transition(self, tmp_path):
        db = self._db(tmp_path)
        items = db.list_events(time_from="2026-01-11T00:00:00Z")
        assert {e["id"] for e in items} == {"day"}  # stored raw date Jan 10, UTC date Jan 11

    def test_combined_filters(self, tmp_path):
        db = self._db(tmp_path)
        db.insert_event({"id": "other", "topic": "x.y", "source": "t", "timestamp": "2026-01-10T12:00:00Z", "data": {}})
        items = db.list_events(topic="a.b", time_from="2026-01-10T12:00:00Z", time_to="2026-01-10T12:00:00Z")
        assert {e["id"] for e in items} == {"eq-z", "eq-off"}  # 'other' filtered out by topic

    def test_list_events_limit_with_time_filters(self, tmp_path):
        db = Database(tmp_path / "t.db")
        for i in range(3):
            db.insert_event({"id": f"p{i}", "topic": "a.b", "source": "t", "timestamp": f"2026-01-10T12:00:0{i}Z", "data": {}})
        db.insert_event({"id": "out", "topic": "a.b", "source": "t", "timestamp": "2026-01-01T00:00:00Z", "data": {}})
        items = db.list_events(limit=1, time_from="2026-01-10T00:00:00Z")
        assert items[0]["id"] == "p2"  # newest first
        items2 = db.list_events(limit=10, time_from="2026-01-10T00:00:00Z")
        assert {e["id"] for e in items2} == {"p0", "p1", "p2"}  # 'out' never appears


class TestCanonicalMicroseconds:
    def test_backfill_on_reopen_and_idempotent(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event({"id": "a", "topic": "a.b", "source": "s", "timestamp": "2026-01-10T12:00:00.5Z", "data": {}})
        db._conn.execute("UPDATE events SET ts_us = NULL")  # simulate pre-migration row
        db.close()
        db = Database(tmp_path / "t.db")  # reopen -> migration backfills
        us = db._conn.execute("SELECT ts_us FROM events WHERE id='a'").fetchone()[0]
        assert us == int(datetime(2026, 1, 10, 12, 0, 0, 500000, tzinfo=UTC).timestamp() * 1_000_000)
        db.close()
        Database(tmp_path / "t.db")  # third open: idempotent, no error

    def test_unparseable_row_never_deleted(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db._conn.execute("INSERT INTO events (id, topic, source, timestamp, data) VALUES ('bad','a.b','s','garbage','{}')")
        assert db._conn.execute("SELECT ts_us FROM events WHERE id='bad'").fetchone()[0] is None
        assert db.cleanup_retention(0) == 0
        assert db.get_event("bad") is not None

    def test_pre_epoch_and_microsecond_boundaries(self, tmp_path):
        db = Database(tmp_path / "t.db")
        db.insert_event({"id": "pre", "topic": "a.b", "source": "s", "timestamp": "1969-12-31T23:59:59.999999Z", "data": {}})
        us = db._conn.execute("SELECT ts_us FROM events WHERE id='pre'").fetchone()[0]
        assert us == -1
        items = db.list_events(time_to="1970-01-01T00:00:00Z")
        assert [e["id"] for e in items] == ["pre"]
        items = db.list_events(time_from="1970-01-01T00:00:00Z")
        assert items == []

    def test_ts_us_index_used(self, tmp_path):
        db = Database(tmp_path / "t.db")
        plan = db._conn.execute("EXPLAIN QUERY PLAN SELECT * FROM events WHERE ts_us >= 0 AND ts_us <= 1").fetchall()
        assert any("idx_events_ts_us" in r["detail"] for r in plan)
        plan2 = db._conn.execute("EXPLAIN QUERY PLAN DELETE FROM events WHERE ts_us < 0").fetchall()
        assert any("idx_events_ts_us" in r["detail"] for r in plan2)

    def test_index_created_when_columns_migrate(self, tmp_path):
        """Regression: SCHEMA must not create ts_us/created_us indexes before _migrate can add
        the columns — opening a pre-migration db used to die at executescript time."""
        path = tmp_path / "legacy.db"
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT, topic TEXT, "
            "source TEXT, timestamp TEXT, data TEXT)"
        )
        conn.execute(
            "CREATE TABLE executions (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT, event_id TEXT, "
            "rule_id TEXT, action_id TEXT, status TEXT, trigger_kind TEXT, created_at TEXT, "
            "started_at TEXT, finished_at TEXT, error_code TEXT, error_message TEXT, stdout TEXT, "
            "stderr TEXT, exit_code INTEGER, timed_out INTEGER)"
        )
        conn.execute(
            "INSERT INTO events (id, topic, source, timestamp, data) VALUES ('e1', 't', 's', '2026-01-01T00:00:00Z', '{}')"
        )
        conn.commit()
        conn.close()

        db = Database(path)  # must not raise OperationalError: no such column: ts_us
        idx = {r[1] for r in db._conn.execute("PRAGMA index_list(events)")}
        assert "idx_events_ts_us" in idx
        assert db._conn.execute("SELECT ts_us FROM events").fetchone()[0] is not None
        db.close()
