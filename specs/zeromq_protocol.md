# Opal Bus v1 — ZeroMQ Wire Protocol

**Status:** v1 wire protocol for the [Opal Bus v0.7.0 REST contract](../openapi/opal_bus_v0.7.0.yaml). ZeroMQ is a separate transport, not an HTTP API.

## Architecture

- `opal-bus-svc` binds an **XSUB** inbound endpoint (default `tcp://127.0.0.1:5555`) and an **XPUB** outbound endpoint (default `tcp://127.0.0.1:5556`). Producers use PUB and connect to XSUB; consumers use SUB and connect to XPUB. Names in the YAML configuration are `zeromq.publishers` (inbound producers) and `zeromq.subscribers` (outbound subscribers).
- The proxy forwards multipart messages unchanged and propagates downstream subscriptions upstream. The service's all-topics SUB observer processes a separate copy; delivery to it is best effort. Validation, rule matching, and action execution are not proxy responsibilities.
- `POST /api/v1/event/` validates and admits the event locally, then attempts best-effort fan-out through the service-owned PUB connector. An internal `opal_rest_routed` marker tells the observer to skip reprocessing the REST echo; direct producers should not set it.
- Connecting does not imply all subscriptions have propagated. PUB/SUB suffers **slow-joiner** loss. There are no producer or consumer acknowledgments, durable queues, automatic replay, or delivery ordering guarantees across publishers.

## Message framing

Exactly **two** multipart frames:

1. UTF-8 topic, ASCII restricted: `^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*)*$`, at most 255 characters. The topic MUST match the JSON envelope `topic` exactly.
2. UTF-8 JSON object envelope, minimal required keys `topic` (string), `data` (any JSON value). Optional `id` (UUID), `source` (nonempty string), `timestamp` (RFC3339 date-time).

**Total payload cap:** frame-1 bytes + frame-2 bytes must not exceed `zeromq.max_event_bytes` (default and ceiling: **1,048,576 bytes**, excluding transport overhead). Producers SHALL respect the limit. The internal observer rejects oversize or malformed events and increments `invalid_events`. The forwarding proxy may still pass the original frames through, so external subscribers MUST validate their inputs. Publish compact summaries or references, not raw audio, video, or images.

```text
Frame 1: vision.object.detected
Frame 2: {"topic":"vision.object.detected","source":"opal-look","data":{"object":"person","camera":"front_door","confidence":0.94}}
```

### Topic behavior

- ZeroMQ SUB filters are **byte prefixes**, not application wildcard expressions. A raw subscription for `vision.` matches all descendant `vision.*` topics and excludes `vision` itself. A subscription for `vision` also matches `visionary` and is not the same as an application rule.
- The **rule engine** implements two kinds of matches independently of SUB filters: exact (`vision.object.detected`) and hierarchical prefix with a terminal `.*` (`vision.*`). Thus `vision.*` matches `vision.object.detected`, but does not match bare `vision` or `visionary`.
- Topics do not need to be registered. Use lower-case dot-separated namespaces. Suggested conventions: `intent.recognized`, `vision.object.detected`, `service.health.changed`.

## Metadata normalization and REST distinctions

- For REST ingress, `id` defaults to a new UUID, `source` defaults to `opal-bus-rest`, and `timestamp` defaults to UTC publication time; the **normalized event is what REST publishes** on ZeroMQ.
- Direct ZeroMQ producers may omit optional metadata. The transparent proxy forwards them unchanged. An internal observer assigns defaults to its **own stored/processed copy** (`source=unknown` when absent), not to forwarded frames. Two different observers may therefore assign different generated IDs for the same minimally framed message. For event correlation between services, producers SHOULD supply a stable UUID and timestamp.
- The transport does not deduplicate. The service uses a stable event ID to deduplicate local admission of the same event/rule/action combination; reuse the same event ID on retries, not for unrelated events. Invalid events are excluded from local rule processing and history.
- REST `202 Accepted` means local admission, not subscriber acknowledgement or action completion. Rule routing and persistence policy are applied on admission even if the fan-out queue is full. REST callers can use an optional `Idempotency-Key` to avoid repeating admission.
- REST can copy session, transaction, and causation identifiers into optional envelope metadata when it fits. A derived hop can declare `X-Opal-Chain-Depth` in REST or `opal_chain_depth` on the wire. At or above `security.max_chain_depth` (default 16), REST rejects the request; the direct observer skips dispatch and retains the event only as allowed by persistence policy. Invalid wire depth metadata is dropped.

## Subscription and publishing examples (PyZMQ)

Publisher:

```python
import json
import uuid

import zmq

ctx = zmq.Context.instance()
with ctx.socket(zmq.XPUB) as pub:
    pub.connect("tcp://127.0.0.1:5555")
    # With the default local service running, its observer subscribes to all topics.
    if not pub.poll(5000, zmq.POLLIN) or pub.recv() != b"\x01":
        raise RuntimeError("No all-topics subscription from the local service")
    event = {"id": str(uuid.uuid4()), "topic": "intent.recognized",
             "source": "demo", "data": {"intent": "lights.turn_on"}}
    pub.send_multipart([event["topic"].encode("utf-8"), json.dumps(event).encode("utf-8")])
```

Subscriber:

```python
import json
import zmq

ctx = zmq.Context.instance()
sub = ctx.socket(zmq.SUB)
sub.connect("tcp://127.0.0.1:5556")
sub.setsockopt(zmq.SUBSCRIBE, b"intent.")
while True:
    frames = sub.recv_multipart()
    if len(frames) != 2 or sum(map(len, frames)) > 1_048_576:
        continue
    topic, payload = frames
    try:
        event = json.loads(payload.decode("utf-8"))
        name = topic.decode("ascii")
    except (UnicodeError, json.JSONDecodeError):
        continue
    if not isinstance(event, dict) or event.get("topic") != name or "data" not in event:
        continue
    print(event)
```

## Security and deployment

- Bind defaults: localhost only. LAN deployment: configure explicit interface/IP and require REST bearer authorization and **ZeroMQ CURVE** on external-facing sockets. Configuration references secrets by protected file paths or environment variables, not inline literal secrets.
- CURVE authenticates peers cryptographically only when peer public keys are explicitly checked/authorized; merely enabling CURVE encryption is **not** a publisher allowlist. Configure trusted client public keys for both publisher and subscriber sides. CURVE is not an application permission system; v1 has no fine-grained per-topic publisher ACL.
- CURVE server keys, trust lists, REST bearer changes, bound addresses/ports require service restart; rule/action YAML changes apply live.
- Untrusted publisher payloads must never become unescaped shell code, unapproved HTTP hostnames/ports, filesystem paths for executables, or Python module names.
- HTTP actions use configured host/port allowlist, DNS and address checks, and no redirects. Disallow link-local metadata and other unapproved addresses.
- Shell actions can opt into `sh`, `bash`, `cmd`, or `powershell` script execution; all scripts are registered statically. Pass event values as independent argv entries or JSON on stdin; never interpolate event text into executable script source.
- Python plugin function contract: `def handle_event(event: dict) -> JSON-serializable value`. The trusted runner imports a registered module in a child Python interpreter, loads event JSON from stdin, writes a single JSON result to stdout, and reports non-zero exit/timeout as a failure. Plugin prints/debug output must go to stderr to avoid corrupting the output protocol.
- Run subprocess workers unprivileged, with controlled environment, working directory, PATH, output capture limits, execution timeouts, and process tree cleanup. Subprocess isolation is **not** a strong security sandbox for malicious plugins.

## Execution and retention

- Local rule routing matches enabled rules; each rule's conditions use AND semantics. Matching actions queue independently (default pool: 4 workers), with no completion order guarantee.
- When the bounded execution queue (default size 100) is full, the service records `dropped` with `queue_full`. No automatic retries for failure or drop.
- Event history follows `persistence.event_mode`: `all`, `matched`, or `none`; execution history remains enabled. Default retention is seven days, with startup and periodic cleanup. `GET /api/v1/event/` is for inspection, not replay.
- Shell exit code, HTTP status and response summary, Python result/error, runtime, captured output, action config revision are recorded on execution. Request and output values may be redacted/truncated according to configuration.

## Configuration and reload semantics

- Use per-resource REST writes with `If-Match`, portable snapshot load, or direct YAML edits. The file watcher validates changes before switching configuration; invalid edits leave the last good configuration running and log a reload error.
- Network bindings, CURVE, REST auth, and the database path require a restart. Rules and actions update live. In-flight jobs keep the action configuration captured when queued.
- See the [starter YAML](../README.md#2-create-your-configuration-file) and [REST API reference](../docs/USER_GUIDE.md#5-rest-api-reference).

## Limitations explicitly outside v1

Durable queues, replay, message acknowledgments, transactional action execution, event aggregations, chained rules, complex Boolean rule expressions, exactly-once semantics, broker-side event transformations, and arbitrary network-reachable action destinations.
