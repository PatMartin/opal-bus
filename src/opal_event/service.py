"""Wires configuration, persistence, the rule engine, the executor pool, and the ZeroMQ broker
into one cohesive runtime object (``EventService``), owned by the FastAPI app's lifespan.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from hashlib import sha256
from typing import Any

import jsonschema

from opal_event.config import ConfigStore
from opal_event.db import Database
from opal_event.executor import Executor
from opal_event.metrics import Metrics
from opal_event.models import Action, Settings
from opal_event.normalization import parse_chain_depth
from opal_event.rules import evaluate_rule
from opal_event.zeromq_broker import Broker

logger = logging.getLogger("opal_event.service")

RETENTION_INTERVAL_SECONDS = 3600


def _admission_fingerprint(action_id: str, event: dict[str, Any]) -> str:
    """Stable hash of (action, normalized event payload) for idempotency records."""
    canonical = json.dumps({"action_id": action_id, "event": event}, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(canonical.encode("utf-8")).hexdigest()


class EventService:
    def __init__(self, config: ConfigStore):
        self.config = config
        self.metrics = Metrics()
        self.db = Database(config.settings.persistence.database)
        self.executor = Executor(
            self.db,
            self.metrics,
            queue_size=config.settings.execution.queue_size,
            max_workers=config.settings.execution.max_workers,
        )
        self.broker = Broker(
            config.settings.zeromq,
            on_event=self._handle_observed_event,
            on_reject=lambda: self.metrics.incr("rejected_publications"),
        )
        self._retention_stop = threading.Event()
        self._retention_thread: threading.Thread | None = None
        self._started_monotonic = time.monotonic()
        config.set_reload_callback(self._on_config_reload)

    @property
    def uptime_seconds(self) -> float:
        return time.monotonic() - self._started_monotonic

    def start(self) -> None:
        try:
            self._start_inner()
        except Exception:
            # Roll back everything that did initialize, in reverse order, so a failed start never
            # leaks worker threads, sockets, or the SQLite handle. stop() is idempotent and safe on
            # partial state; its own failures are logged but never mask the original exception.
            try:
                self.stop()
            except Exception:
                logger.exception("rollback after failed startup raised an additional error")
            raise

    def _start_inner(self) -> None:
        # Reconcile executions interrupted by a previous abrupt shutdown before accepting any new
        # work (queued -> dropped, running -> failed, both error_code=service_restart).
        reconciled = self.db.reconcile_interrupted_executions()
        if reconciled:
            logger.info("reconciled %d interrupted execution(s) left by previous run", reconciled)
        try:
            removed = self.db.cleanup_retention(self.config.settings.persistence.retention_days)
            if removed:
                logger.info("startup retention cleanup removed %d row(s)", removed)
        except Exception:
            logger.exception("startup retention cleanup failed")
        self.executor.start()
        self.broker.start()
        self._retention_thread = threading.Thread(target=self._retention_loop, daemon=True, name="opal-bus-retention")
        self._retention_thread.start()

    def stop(self) -> None:
        self._retention_stop.set()
        if self._retention_thread is not None:
            self._retention_thread.join(timeout=2)
        self.broker.stop()
        # Order matters: executor.stop() blocks until every worker has finished writing its final
        # execution record, so closing SQLite is only safe after it returns.
        self.executor.stop()
        self.db.close()

    # -- observed events (both direct ZeroMQ producers and REST-ingress, uniformly) ----------------

    def _handle_observed_event(self, event: dict[str, Any]) -> None:
        if event.get("_invalid"):
            self.metrics.incr("invalid_events")
            logger.warning("invalid event dropped by observer: %s", event.get("error"))
            return
        settings = self.config.settings
        self.metrics.incr("observed_events")

        # REST-admitted events were already validated, persisted, and rule-routed through
        # the bounded admission path — the broker echo is transport only and must not
        # dispatch (or persist) them a second time.
        if event.get("opal_rest_routed"):
            return

        # Suite hop limit: an observed envelope may declare ``opal_chain_depth`` (advisory,
        # producer-asserted). Invalid metadata drops the event as malformed; depth at/over
        # the configured bound stops rule dispatch (derived actions refused) while the
        # event itself is still persisted below for audit, per event_mode.
        chain_blocked = False
        try:
            depth = parse_chain_depth(event.get("opal_chain_depth"))
        except ValueError as exc:
            self.metrics.incr("invalid_events")
            logger.warning("event dropped by observer: invalid opal_chain_depth (%s)", exc)
            return
        if depth is not None and depth >= settings.security.max_chain_depth:
            chain_blocked = True
            self.metrics.incr("chain_depth_rejections")
            logger.warning(
                "event %s reached chain depth %d (>=%d); rule dispatch refused",
                event.get("id"),
                depth,
                settings.security.max_chain_depth,
            )

        matched_any = self._route_event(event, settings) if not chain_blocked else False

        mode = settings.persistence.event_mode
        if mode == "all" or (mode == "matched" and matched_any):
            self.db.insert_event(event, matched=matched_any)

    def _route_event(self, event: dict[str, Any], settings: Settings) -> bool:
        """The single bounded rule-routing entry point: match ``event`` against enabled
        rules and submit the matched actions to the bounded executor (idempotent per
        event/rule/action — see ``admit_idempotency``). Returns whether any rule matched.
        Used by both the ZMQ observer and REST admission."""
        actions_by_id: dict[str, Action] = {a.id: a for a in settings.actions}
        matched_any = False
        for rule in settings.rules:
            if not rule.enabled:
                continue
            matched, _checks = evaluate_rule(rule, event)
            if not matched:
                continue
            matched_any = True
            for action_id in rule.actions:
                action = actions_by_id.get(action_id)
                if action is None or not action.enabled:
                    logger.warning("rule %s references missing/disabled action %s", rule.id, action_id)
                    continue
                # Stable admission identity: redelivery of the same event id through the bus
                # (ZMQ at-least-once) must not re-run the same rule/action pair. The durable
                # idempotency record makes the dedup concurrency-safe and restart-proof.
                execution_id = str(uuid.uuid4())
                fingerprint = _admission_fingerprint(action.id, event)
                decision, existing = self.db.admit_idempotency(
                    f"rule:{rule.id}:{action.id}:{event.get('id')}", fingerprint, execution_id
                )
                if decision == "duplicate":
                    self.metrics.incr("executions_deduplicated")
                    continue
                if decision == "conflict":
                    logger.warning(
                        "idempotency conflict on redelivery for event %s rule %s action %s (kept %s)",
                        event.get("id"),
                        rule.id,
                        action.id,
                        existing,
                    )
                    self.metrics.incr("executions_idempotency_conflicts")
                    continue
                if action.input_schema:
                    try:
                        jsonschema.validate(event.get("data"), action.input_schema)
                    except jsonschema.ValidationError as exc:
                        # Contract (v0.1.0): invalid input for the matched action -> a dropped
                        # execution record with error_code=input_validation_failed, no retry.
                        self._drop_input_schema(event, rule, action, exc, execution_id)
                        continue
                self.executor.submit(
                    action,
                    event,
                    event_id=event.get("id"),
                    rule_id=rule.id,
                    trigger="rule",
                    execution_settings=settings.execution,
                    security_settings=settings.security,
                    execution_id=execution_id,
                )

        if matched_any:
            self.metrics.incr("matched_events")
        return matched_any

    def admit_rest_event(self, event: dict[str, Any]) -> dict[str, Any]:
        """REST admission path: mark, route rules through the bounded entry point, then
        persist with the match disposition. The marker makes the broker echo inert so a
        REST event cannot run its own rules again."""
        event["opal_rest_routed"] = True
        matched = self._route_event(event, self.config.settings)
        mode = self.config.settings.persistence.event_mode
        if mode == "all" or (mode == "matched" and matched):
            self.db.insert_event(event, matched=matched)
        return {"matched": matched}

    def _drop_input_schema(self, event: dict, rule, action, exc, execution_id: str) -> None:
        """Persist a dropped execution for a rule-dispatched action whose input_schema rejected
        the event data (contract v0.1.0 ``input_validation_failed``)."""
        from hashlib import sha256

        from opal_event.executor import ExecutionRecord, _now, _record_to_dict

        record = ExecutionRecord(
            id=execution_id,
            event_id=event.get("id"),
            rule_id=rule.id,
            action_id=action.id,
            status="queued",
            trigger="rule",
            created_at=_now(),
            action_revision=sha256(action.model_dump_json().encode("utf-8")).hexdigest()[:16],
        )
        self.db.insert_execution(_record_to_dict(record))
        self.db.update_execution(
            execution_id,
            status="dropped",
            error_code="input_validation_failed",
            error_message=f"event.data does not satisfy action '{action.id}' input_schema: {exc.message}",
        )
        self.metrics.incr("executions_dropped")

    # -- publish entrypoint used by REST POST /api/v1/event/ --------------------------------------

    def publish(self, envelope: dict[str, Any]) -> None:
        self.broker.publish(envelope["topic"], envelope)

    # -- live config reload side-effects -----------------------------------------------------------

    def _on_config_reload(self, old: Settings, new: Settings) -> None:
        if old.execution.queue_size != new.execution.queue_size or old.execution.max_workers != new.execution.max_workers:
            self.executor.resize(new.execution.queue_size, new.execution.max_workers)
        if old.zeromq.max_event_bytes != new.zeromq.max_event_bytes:
            self.broker.update_max_event_bytes(new.zeromq.max_event_bytes)
        if old.zeromq.publisher_queue_size != new.zeromq.publisher_queue_size:
            self.broker.update_publisher_queue_size(new.zeromq.publisher_queue_size)

    # -- retention cleanup ---------------------------------------------------------------------------

    def _retention_loop(self) -> None:
        while not self._retention_stop.wait(timeout=RETENTION_INTERVAL_SECONDS):
            try:
                self.db.cleanup_retention(self.config.settings.persistence.retention_days)
            except Exception:
                logger.exception("retention cleanup failed")

    # -- readiness -------------------------------------------------------------------------------

    def is_database_ready(self) -> bool:
        """Constant-cost SQLite reachability probe (``SELECT 1`` — no event-history scan)."""
        try:
            self.db.ping()
            return True
        except Exception:
            return False

    def is_ready(self) -> bool:
        """Authoritative readiness: the service can safely accept and process publications only
        when the broker is running, the executor worker pool is healthy, and SQLite answers."""
        return self.broker.running and self.executor.healthy and self.is_database_ready()

    async def watch_config_file(self) -> None:
        """Watches the YAML config file on disk and hot-reloads on change. Runs as an asyncio task
        for the lifetime of the app; invalid edits are logged and ignored, keeping last-good config
        active (see :meth:`ConfigStore.reload_from_disk`)."""
        import watchfiles

        async for _changes in watchfiles.awatch(str(self.config.path)):
            await asyncio.get_event_loop().run_in_executor(None, self.config.reload_from_disk)
