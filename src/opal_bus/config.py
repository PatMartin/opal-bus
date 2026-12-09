"""YAML-backed configuration loading, atomic persistence, and hot reload.

The on-disk YAML file is the single authoritative source for :class:`~opal_bus.models.Settings`
(server/zeromq/security/execution/persistence/actions/rules). Network bindings, REST auth, CURVE
credentials, and the SQLite path require a process restart to take effect; rules/actions/execution/
persistence (portable) fields apply live. See zeromq_protocol.md and opal_event.yaml for the exact
reload semantics this module implements.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

import yaml

from opal_bus.models import Settings

logger = logging.getLogger("opal_bus.config")

# Fields that only take effect after a process restart.
RESTART_ONLY_PATHS: tuple[tuple[str, ...], ...] = (
    ("server",),
    ("zeromq", "publishers"),
    ("zeromq", "subscribers"),
    ("zeromq", "curve"),
    ("security", "rest_auth"),
    ("persistence", "database"),
)


def _revision_of(raw_text: str) -> str:
    return hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:16]


def _get_path(data: dict, path: tuple[str, ...]):
    current = data
    for part in path:
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


# Environment bindings: process-level env/.env overlays for restart-owned config fields.
# Each maps an env var to a (section, field) path in the raw YAML document. Overlays are
# applied to the *document* and schema-validated like stored values — and, because only
# the stored document is persisted, a deployment override can never leak into the file.
_ENV_BINDINGS: tuple[tuple[str, tuple[str, str], type], ...] = (
    ("OPAL_BUS_HOST", ("server", "host"), str),
    ("OPAL_BUS_PORT", ("server", "port"), int),
    ("OPAL_BUS_ZMQ_PUBLISHERS", ("zeromq", "publishers"), str),
    ("OPAL_BUS_ZMQ_SUBSCRIBERS", ("zeromq", "subscribers"), str),
    ("OPAL_BUS_DATABASE", ("persistence", "database"), str),
)


def _apply_environment(raw: dict) -> dict:
    """Copy of the stored document with env/.env overlays applied. Used to build the
    *effective* configuration; the stored document itself stays env-free."""
    out = copy.deepcopy(raw)
    for var, (section, field), cast in _ENV_BINDINGS:
        value = os.environ.get(var)
        if value is None:
            continue
        try:
            value = cast(value)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"invalid value for {var}: {value!r}") from exc
        sect = out.get(section)
        if not isinstance(sect, dict):
            sect = {}
            out[section] = sect
        sect[field] = value
    return out


def dotenv_baseline(path: str | Path | None) -> dict[str, object]:
    config_path = Path(path or "config/opal_event.yaml")
    values: dict[str, object] = {
        "OPAL_BUS_CONFIG": str(config_path),
        "OPAL_BUS_HOST": "127.0.0.1",
        "OPAL_BUS_PORT": 8080,
        "OPAL_BUS_ZMQ_PUBLISHERS": "tcp://127.0.0.1:5555",
        "OPAL_BUS_ZMQ_SUBSCRIBERS": "tcp://127.0.0.1:5556",
        "OPAL_BUS_DATABASE": "var/opal_event.db",
        "OPAL_BUS_API_TOKEN": "<set-a-token>",
    }
    try:
        settings = Settings.model_validate(yaml.safe_load(config_path.read_text(encoding="utf-8")) or {})
    except (OSError, ValueError):
        return values
    values.update(
        {
            "OPAL_BUS_HOST": settings.server.host,
            "OPAL_BUS_PORT": settings.server.port,
            "OPAL_BUS_ZMQ_PUBLISHERS": settings.zeromq.publishers,
            "OPAL_BUS_ZMQ_SUBSCRIBERS": settings.zeromq.subscribers,
            "OPAL_BUS_DATABASE": settings.persistence.database,
        }
    )
    return values


def _restart_only_snapshot(settings: Settings) -> dict:
    """Restart-only values extracted from a *validated* settings dict (defaults normalized)."""
    raw = settings.model_dump(mode="json")
    return {path: _get_path(raw, path) for path in RESTART_ONLY_PATHS}


class ConfigError(Exception):
    """Raised when the YAML configuration file is structurally or semantically invalid."""


class ConfigStore:
    """Loads, validates, persists, and hot-reloads the single YAML configuration file.

    Thread-safe: all reads/writes take an internal lock so REST handlers and the filesystem
    watcher never observe a half-written file or race on the revision counter.
    """

    def __init__(self, path: str | Path, on_reload: Callable[[Settings, Settings], None] | None = None):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._on_reload = on_reload
        self._settings: Settings
        self._revision: str
        self._raw_at_load: dict
        self._pending_restart = False
        self._reload_failed = False
        self._load_initial()

    # -- loading -------------------------------------------------------------------

    def _load_initial(self) -> None:
        if not self.path.exists():
            raise ConfigError(f"configuration file not found: {self.path}")
        text = self.path.read_text(encoding="utf-8")
        raw = yaml.safe_load(text) or {}
        settings = Settings.model_validate(_apply_environment(raw))
        self._settings = settings
        self._raw_at_load = raw
        self._revision = _revision_of(text)
        # The effective startup values of restart-only settings: the baseline pending_restart is
        # always measured against, so reverting a change clears the flag again.
        self._restart_baseline = _restart_only_snapshot(settings)

    @property
    def settings(self) -> Settings:
        with self._lock:
            return self._settings

    @property
    def revision(self) -> str:
        with self._lock:
            return self._revision

    @property
    def raw_at_load(self) -> dict:
        """Deep copy of the last successfully validated YAML document (persistent desired
        configuration before environment overlays)."""
        with self._lock:
            return copy.deepcopy(self._raw_at_load)

    @property
    def pending_restart(self) -> bool:
        with self._lock:
            return self._pending_restart

    @property
    def pending_restart_fields(self) -> list[str]:
        """Dotted restart-only setting paths whose desired value diverges from the running baseline."""
        with self._lock:
            current = _restart_only_snapshot(self._settings)
            return [".".join(path) for path, base_value in self._restart_baseline.items() if current.get(path) != base_value]

    @property
    def reload_failed(self) -> bool:
        """True when the most recent attempted configuration reload (file edit or API write) was
        rejected as invalid and the last-good configuration is still the one in effect."""
        with self._lock:
            return self._reload_failed

    def set_reload_callback(self, callback: Callable[[Settings, Settings], None] | None) -> None:
        """Registers (or replaces) the callback invoked with (old, new) settings after any reload,
        whether triggered by a REST write, a direct YAML edit, or a snapshot load."""
        with self._lock:
            self._on_reload = callback

    # -- reload (filesystem watcher or explicit poke) ------------------------------

    def reload_from_disk(self) -> bool:
        """Re-reads the YAML file. Invalid content is logged and ignored; last-good stays active.

        Returns True if the active settings changed.
        """
        with self._lock:
            try:
                text = self.path.read_text(encoding="utf-8")
                new_revision = _revision_of(text)
                if new_revision == self._revision:
                    self._reload_failed = False  # file reverted to the active config
                    return False
                raw = yaml.safe_load(text) or {}
                new_settings = Settings.model_validate(_apply_environment(raw))
            except Exception:
                logger.exception("rejected invalid configuration reload from %s; keeping last-good config", self.path)
                self._reload_failed = True
                return False
            old_settings = self._settings
            self._settings = new_settings
            self._raw_at_load = raw
            self._revision = new_revision
            self._reload_failed = False
            self._pending_restart = _restart_only_snapshot(new_settings) != self._restart_baseline
            if self._on_reload is not None:
                self._on_reload(old_settings, new_settings)
            return True

    # -- persistence -----------------------------------------------------------------

    def _write_atomic(self, raw: dict) -> str:
        text = yaml.safe_dump(raw, sort_keys=False)
        fd, tmp_path = tempfile.mkstemp(prefix=".opal_event_config_", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
            raise
        return _revision_of(text)

    def update(self, mutate: Callable[[dict], dict], expected_revision: str | None = None) -> Settings:
        """Applies ``mutate`` to a copy of the raw YAML dict and persists it atomically.

        Raises :class:`ConcurrentUpdateError` if ``expected_revision`` is given and does not match
        the current on-disk revision (optimistic concurrency per ``If-Match``).
        """
        with self._lock:
            if expected_revision is not None and expected_revision != self._revision:
                raise ConcurrentUpdateError(self._revision)
            new_raw = mutate(dict(self._raw_at_load))
            try:
                # Stored document validated env-free (deployment overlays never persist);
                # the effective settings get the validated env overlay on top.
                stored_dump = Settings.model_validate(new_raw).model_dump(mode="json")
                new_settings = Settings.model_validate(_apply_environment(stored_dump))
            except Exception:
                self._reload_failed = True
                raise
            new_revision = self._write_atomic(stored_dump)
            old_settings = self._settings
            self._settings = new_settings
            self._raw_at_load = stored_dump
            self._revision = new_revision
            self._reload_failed = False
            self._pending_restart = _restart_only_snapshot(new_settings) != self._restart_baseline
            if self._on_reload is not None:
                self._on_reload(old_settings, new_settings)
            return new_settings


class ConcurrentUpdateError(Exception):
    """Raised when an update's ``If-Match`` revision no longer matches the file on disk."""

    def __init__(self, current_revision: str):
        super().__init__(f"configuration revision mismatch; current revision is {current_revision}")
        self.current_revision = current_revision
