"""``/api/v1/event`` and ``/api/v1/topic``: publish (ZeroMQ handoff) and inspect stored history."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError

from opal_bus.auth import require_auth
from opal_bus.db import _ts_to_us
from opal_bus.deps import get_config, get_service
from opal_bus.errors import (
    ChainDepthExceededError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    OpalContextualError,
    PayloadTooLargeError,
    ServiceUnavailableError,
)
from opal_bus.models import Event, EventInput, EventList, PublishReceipt, TopicList
from opal_bus.normalization import is_rfc3339_datetime, normalize_event, parse_chain_depth
from opal_bus.opal_context import get_opal_context, is_valid_opal_id
from opal_bus.service import EventService
from opal_bus.zeromq_broker import PublisherQueueFullError

router = APIRouter(dependencies=[Depends(require_auth)])

logger = logging.getLogger(__name__)

CHAIN_DEPTH_HEADER = "X-Opal-Chain-Depth"


def _enforce_chain_depth(request: Request, max_depth: int) -> int | None:
    """Suite hop limit: trusted producers declare derived-chain depth via X-Opal-Chain-Depth
    (chain root = transaction_id, parent = causation_id). Depth >= the configured limit
    rejects the admission; malformed values are 422 rather than silently treated as root."""
    raw = request.headers.get(CHAIN_DEPTH_HEADER)
    if raw is None:
        return None
    try:
        depth = parse_chain_depth(raw)
    except ValueError as exc:
        raise OpalContextualError(422, "invalid_header", f"{CHAIN_DEPTH_HEADER}: {exc}") from exc
    if depth is not None and depth >= max_depth:
        raise ChainDepthExceededError(f"declared chain depth {depth} reaches the limit of {max_depth}")
    return depth


def _check_time_filters(from_: str | None, to: str | None) -> None:
    """Validates ``from``/``to`` at the REST boundary — full RFC3339 parse (not just the textual
    pattern), preserving offsets and microsecond precision, plus reversed-range rejection.
    Failures surface in the same FastAPI ``{"detail": [...]}`` shape as other 422s."""
    for name, value in (("from", from_), ("to", to)):
        if value is not None and not is_rfc3339_datetime(value):
            raise RequestValidationError(
                [{"type": "value_error", "loc": ("query", name), "msg": "invalid RFC3339 date-time", "input": value}]
            )
    if from_ is not None and to is not None and _ts_to_us(from_) > _ts_to_us(to):  # type: ignore[operator]
        raise RequestValidationError(
            [{"type": "value_error", "loc": ("query", "from"), "msg": "'from' must not be after 'to'", "input": from_}]
        )


def _publish_caller_key(request: Request, idem_key: str) -> str:
    """Caller-scoped dedup identity for REST admissions: principal scope (or ``admin`` for
    the full token) plus a credential hash — callers can never collide on each other's keys."""
    p = getattr(request.state, "principal", None)
    scope = getattr(p, "scope", "admin") or "admin"
    credential = request.headers.get("authorization", "")
    cred_hash = hashlib.sha256(credential.encode("utf-8")).hexdigest()[:12] if credential else "anon"
    return f"publish:{scope}:{cred_hash}:{idem_key}"


@router.post("/api/v1/event/", status_code=202, response_model=PublishReceipt)
def publish_event(
    event_input: EventInput,
    request: Request,
    service: Annotated[EventService, Depends(get_service)],
    config=Depends(get_config),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not service.is_ready():
        raise ServiceUnavailableError("ZeroMQ broker is not running")
    # Publish-scoped principals may only admit events under their configured prefixes.
    p = getattr(request.state, "principal", None)
    if p is not None and p.scope == "publish" and not any(event_input.topic.startswith(prefix) for prefix in p.topic_prefixes):
        raise ForbiddenError(f"publish-scoped principal '{p.name}' may not publish to topic '{event_input.topic}'")
    chain_depth = _enforce_chain_depth(request, config.settings.security.max_chain_depth)
    if idempotency_key is not None and not is_valid_opal_id(idempotency_key):
        raise OpalContextualError(422, "invalid_header", "Idempotency-Key must be 1-128 printable ASCII characters")
    envelope = normalize_event(event_input)
    wire_size = len(envelope["topic"].encode("utf-8")) + len(json.dumps(envelope).encode("utf-8"))
    if wire_size > config.settings.zeromq.max_event_bytes:
        raise PayloadTooLargeError()

    # Optional caller-scoped dedup: a retry carrying the same Idempotency-Key and an
    # identical body replays the original receipt; a reused key with a different body is
    # a 409 conflict. The raw input is fingerprinted, not the normalized envelope, so a
    # byte-identical retry hashes identically. The claim is taken only after every
    # admission precondition passes.
    if idempotency_key is not None:
        fingerprint = hashlib.sha256(
            json.dumps(event_input.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        decision, existing = service.db.admit_idempotency(
            _publish_caller_key(request, idempotency_key), fingerprint, envelope["id"]
        )
        if decision == "duplicate":
            stored = service.db.get_event(existing)
            return PublishReceipt(
                id=existing,
                status="accepted",
                published_at=stored["timestamp"] if stored else envelope["timestamp"],
            )
        if decision == "conflict":
            raise ConflictError(
                f"Idempotency-Key '{idempotency_key}' was already used with a different request body (event {existing})"
            )

    # Suite standard v1.2: "Propagate them into derived ZeroMQ envelope metadata." Additive-only
    # optional keys on the outbound two-frame envelope (zeromq_protocol.md permits extra optional
    # keys beyond id/source/timestamp); never added to the stored/REST Event shape, which forbids
    # additional properties. Best-effort: dropped if it would push the envelope over the byte cap.
    context = get_opal_context(request)
    enrichment = {
        "session_id": context.session_id,
        "transaction_id": context.transaction_id,
        "causation_id": context.causation_id,
        "opal_session_id": context.session_id,
        "opal_transaction_id": context.transaction_id,
        "opal_causation_id": context.causation_id,
    }
    if chain_depth is not None:
        enrichment["opal_chain_depth"] = chain_depth
    enrichment = {k: v for k, v in enrichment.items() if v is not None}
    if enrichment:
        enriched_envelope = {**envelope, **enrichment}
        enriched_size = len(envelope["topic"].encode("utf-8")) + len(json.dumps(enriched_envelope).encode("utf-8"))
        if enriched_size <= config.settings.zeromq.max_event_bytes:
            envelope = enriched_envelope

    # Bounded admission: route matching rules now (single entry point shared with the
    # observer) and persist with the match disposition; the marker makes the broker echo
    # inert so the event cannot run its own rules again.
    service.admit_rest_event(envelope)
    # ZeroMQ fan-out stays best effort: external subscribers lose a saturated publish,
    # but the admission contract (rules routed, event persisted, receipt traceable via
    # /api/v1/event/{id} and /api/v1/execution/?event_id=) is already fulfilled.
    try:
        service.publish(envelope)
    except PublisherQueueFullError:
        service.metrics.incr("fanout_dropped")
        logger.warning("publisher queue saturated; event %s routed but not fanned out", envelope["id"])
    return PublishReceipt(id=envelope["id"], status="accepted", published_at=envelope["timestamp"])


@router.get("/api/v1/event/", response_model=EventList)
def list_events(
    service: Annotated[EventService, Depends(get_service)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    topic: str | None = None,
    source: str | None = None,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
):
    _check_time_filters(from_, to)
    items = service.db.list_events(limit=limit, topic=topic, source=source, time_from=from_, time_to=to)
    return [Event.model_validate(item) for item in items]


@router.get("/api/v1/event/{event_id}", response_model=Event)
def get_event(event_id: str, service: Annotated[EventService, Depends(get_service)]):
    event = service.db.get_event(event_id)
    if event is None:
        raise NotFoundError(f"event '{event_id}' not found")
    return Event.model_validate(event)


@router.delete("/api/v1/event/{event_id}", status_code=204)
def delete_event(event_id: str, service: Annotated[EventService, Depends(get_service)]):
    if not service.db.delete_event(event_id):
        raise NotFoundError(f"event '{event_id}' not found")
    return Response(status_code=204)


@router.get("/api/v1/topic/", response_model=TopicList)
def list_topics(service: Annotated[EventService, Depends(get_service)], response: Response, config=Depends(get_config)):
    response.headers["ETag"] = config.revision
    return service.db.list_topics()


@router.delete("/api/v1/event/", status_code=204)
def clear_events(service: Annotated[EventService, Depends(get_service)]):
    service.db.clear_events()
    return Response(status_code=204)
