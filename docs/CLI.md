# `opal bus` CLI Reference

The `opal bus` command (and its standalone alias `opal-bus`) is the terminal interface to the
OPAL Bus service (`opal-bus-svc`). It provides command-line control over event publication,
event and topic inspection, rules and actions catalogs, execution history, live-adjustable portable
settings, configuration snapshots, service health, and operational diagnostics.

The CLI is a thin REST client. **Every command calls the Opal Bus REST API** through the operations
declared in the authoritative OpenAPI 3.1 specification (`openapi/opal_bus_v0.5.0.yaml`). It never accesses
the SQLite database or ZeroMQ sockets directly. The server must therefore be running, either locally or
on a remote host.

---

## Table of contents

1. [Installation and invocation](#1-installation-and-invocation)
2. [Connecting to the server](#2-connecting-to-the-server)
3. [Conventions](#3-conventions)
4. [Command tree](#4-command-tree)
5. [`event publish`: event publication](#5-event-publish-event-publication)
6. [`event list`, `get`, `remove`, & `clear`: event history](#6-event-list-get-remove--clear-event-history)
7. [`event topics`: topic catalog](#7-event-topics-topic-catalog)
8. [`rules`: rule management](#8-rules-rule-management)
9. [`actions`: action management](#9-actions-action-management)
10. [`executions`: execution history](#10-executions-execution-history)
11. [`settings`: portable service settings](#11-settings-portable-service-settings)
12. [`config save`, `load` & `validate`: configuration snapshots](#12-config-save--load--validate-configuration-snapshots)
13. [Health, readiness, and metrics](#13-health-readiness-and-metrics)
14. [Walkthroughs](#14-walkthroughs)
15. [Scripting and automation](#15-scripting-and-automation)
16. [Troubleshooting](#16-troubleshooting)
17. [Appendix: CLI ↔ REST mapping](#17-appendix-cli--rest-mapping)

---

## 1. Installation and invocation

Installing `opal-bus` installs both the unified `opal` command (with the `bus` subcommand group)
and the standalone `opal-bus` shortcut:

```bash
cd /gh/opal/opal-bus
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

You can invoke the CLI in three equivalent ways:

```bash
# 1. Through the unified OPAL entrypoint
opal bus --help

# 2. Through the standalone opal-bus console script
opal-bus --help

# 3. As a Python module
python -m opal_event.cli.main event --help
```

Start the service before running CLI commands:

```bash
opal-bus-svc --config config/opal_event.yaml
```

### Getting help

`--help` is available at every level of the command tree:

```bash
opal --help                       # top level (shows 'event' and sibling suites)
opal bus --help                 # global options and event command groups
opal bus rules --help           # commands in the rules group
opal bus rules create --help    # options for creating a rule
```

Running a subcommand group without a command also displays its help:

```bash
opal bus rules                  # same as: opal bus rules --help
```

### Shell completion

The CLI is built with Typer, which supports native shell completion:

```bash
opal-bus --install-completion bash    # or zsh / fish; restart shell afterwards
opal-bus --show-completion bash       # print completion script to stdout
```

---

## 2. Connecting to the server

### Global options

Global options belong to the `event` group (or the root of `opal-bus`). When invoking `opal bus`,
place global options **after `event` and before the subcommand or group**:

```
opal bus [--api-url URL] [--token TOKEN] [--json] [--timeout SECONDS]
           [--opal-session-id ID] [--opal-transaction-id ID] [--opal-causation-id ID]
           <command | group> [ARGS] [OPTIONS]
```

Or with `opal-bus`:

```
opal-bus [--api-url URL] [--token TOKEN] [--json] [--timeout SECONDS]
           [--opal-session-id ID] [--opal-transaction-id ID] [--opal-causation-id ID]
           <command | group> [ARGS] [OPTIONS]
```

| Option | Default | Meaning |
|---|---|---|
| `--api-url URL` | `$OPAL_EVENT_API_URL`, otherwise `http://127.0.0.1:8080` | Base URL of the Opal Bus REST API |
| `--token TOKEN` | `$OPAL_EVENT_API_TOKEN`, otherwise none | Bearer token sent in `Authorization: ****** |
| `--json` | off | Output raw API JSON instead of formatted tables |
| `--timeout FLOAT` | `30.0` | HTTP request timeout in seconds |
| `--opal-session-id ID` | `$OPAL_SESSION_ID`, otherwise none | Correlation header `X-Opal-Session-Id` sent with every request |
| `--opal-transaction-id ID` | `$OPAL_TRANSACTION_ID`, otherwise none | Correlation header `X-Opal-Transaction-Id` sent with every request |
| `--opal-causation-id ID` | `$OPAL_CAUSATION_ID`, otherwise none | Correlation header `X-Opal-Causation-Id` sent with every request |

```bash
# Correct: global options placed right after 'event'
opal bus --json rules list
opal bus --api-url http://192.168.1.50:8080 --timeout 10 health

# Wrong: global options placed after the command are rejected as unknown options
opal bus rules list --json
```

### Environment variables

Export environment variables in your shell so you do not need to specify connection flags on every call:

| Environment variable | Equivalent CLI option | Purpose |
|---|---|---|
| `OPAL_EVENT_API_URL` | `--api-url` | REST API base URL (default: `http://127.0.0.1:8080`) |
| `OPAL_EVENT_API_TOKEN` | `--token` | REST bearer token when `security.rest_auth.enabled: true` |
| `OPAL_SESSION_ID` | `--opal-session-id` | Default session correlation identifier |
| `OPAL_TRANSACTION_ID` | `--opal-transaction-id` | Default transaction correlation identifier |
| `OPAL_CAUSATION_ID` | `--opal-causation-id` | Default causation correlation identifier |

```bash
export OPAL_EVENT_API_URL=http://192.168.1.50:8080
export OPAL_EVENT_API_TOKEN=secret-token-123
opal bus service health                 # connects to 192.168.1.50 with bearer token

# Override for a single command:
OPAL_EVENT_API_URL=http://pi5.local:8080 opal bus service health

# Explicit CLI flags override environment variables:
opal bus --api-url http://127.0.0.1:8080 health
```

### Checking the connection

Use the health probes to verify connectivity:

```bash
opal bus service health --live          # verifies the process is answering
opal bus service health --ready         # verifies broker and database readiness (exit 1 if not ready)
opal bus service health                 # summary status (status: ok | degraded)
```

If the service cannot be reached, the CLI prints an error and exits with code `2`:

```
Error: cannot reach Opal Bus API: [Errno 111] Connection refused
```

---

## 3. Conventions

### Input payloads (`--json`, `--file`, stdin)

Commands that create or modify rules, actions, settings, profiles, or personas accept structured JSON payloads.
These commands support three input methods, checked in this priority order:

1. `--json '<raw JSON text>'`: Inline JSON string.
2. `--file <path>`: Path to a file containing JSON text.
3. Standard input (stdin): Pipe JSON into the command when stdin is not a TTY.

```bash
# 1. Inline JSON
opal bus rules create --json '{"id":"r1","topic":"vision.*","conditions":[],"actions":["act1"]}'

# 2. File payload
opal bus rules create --file examples/sample_rule.json

# 3. Piped stdin
cat examples/sample_rule.json | opal bus rules create
jq '.enabled = false' rule.json | opal bus rules update r1
```

If no payload is supplied and stdin is a TTY, the CLI fails immediately with:
`Error: Invalid value: provide --json, --file, or pipe JSON on stdin`.

### Strong ETags and optimistic concurrency

Per the OPAL v1.2 standard, mutating operations (`POST`/`PATCH`/`DELETE /api/v1/rule`, `POST`/`PATCH`/`DELETE /api/v1/action`,
`POST`/`PATCH`/`DELETE /api/v1/persona`, `PATCH /api/v1/setting/`, and
`POST /api/v1/config/load`) require an `If-Match` precondition header containing the current strong
`ETag` revision.

The CLI automates this for you:
- When `--if-match` is omitted on `rules create`, `rules update`, `rules delete`, `actions create`,
  `actions update`, `actions delete`, `personas create`, `personas update`, `personas delete`,
  `config setting set`, `config setting remove`, or `config load`, **the CLI
  automatically fetches the resource's current ETag** via a `GET` request immediately before sending the mutation.
- You can provide an explicit `--if-match` if you want strict optimistic concurrency control:

```bash
# Auto-fetches current ETag:
opal bus rules update front_door_alert --json '{"enabled": false}'

# Explicit ETag precondition:
opal bus rules update front_door_alert --json '{"enabled": false}' --if-match '"1-a1b2c3d4"'
```

If the precondition fails on the server, the CLI outputs an error:
- `HTTP 412`: The resource was modified concurrently since the ETag was retrieved.
- `HTTP 428`: Missing precondition header (if an explicit empty value was forced).

### Correlation tracking (OPAL Context Headers)

The OPAL v1.2 specification defines four correlation headers accepted on every request and echoed on
every response:

| Header | Meaning | CLI Option / Source |
|---|---|---|
| `X-Opal-Session-Id` | High-level user or conversational session ID | `--opal-session-id` / `$OPAL_SESSION_ID` |
| `X-Opal-Transaction-Id` | Multi-hop transaction or workflow ID | `--opal-transaction-id` / `$OPAL_TRANSACTION_ID` (generated by server if omitted) |
| `X-Opal-Causation-Id` | Identifier of the message or event that caused this request | `--opal-causation-id` / `$OPAL_CAUSATION_ID` |
| `X-Opal-Request-Id` | Unique ID for the immediate HTTP request hop | Generated fresh by the server for each request |

When passed to the CLI, these headers are included in outgoing requests, allowing end-to-end trace
correlation across the OPAL ecosystem (e.g. tracing an intent from `opal-listen` through `opal-bus`
to an external webhook).

### Output formats

By default, collection queries print clean human-readable tables:

| Command | Default table columns |
|---|---|
| `list` | `ID`, `TOPIC`, `SOURCE`, `TIMESTAMP` |
| `rules list` | `ID`, `ENABLED`, `TOPIC`, `ACTIONS` |
| `actions list` | `ID`, `TYPE`, `ENABLED` |
| `executions list` | `ID`, `ACTION_ID`, `STATUS`, `TRIGGER`, `CREATED_AT` |

In table view:
- Empty/null values display as `-`.
- Boolean values display as `yes` or `no`.
- Lists and dictionaries display as compact JSON.
- An empty result set outputs `(none)`.

Single-resource queries (`get`, `service health`, `event publish`, `rules test`, `actions execute`, etc.)
display formatted, indented JSON.

Passing `--json` forces all commands (including table-formatted lists) to output raw, pretty-printed
JSON suitable for processing with `jq`.

```bash
# Table output
opal bus rules list

# Raw JSON output
opal bus --json rules list
```

### Exit codes

| Exit code | Meaning |
|---|---|
| `0` | Success |
| `1` | API error (`4xx` or `5xx`), validation failure, or `config validate` failed |
| `2` | CLI usage error (invalid arguments/flags, bad JSON syntax) or API unreachable |

---

## 4. Command tree

`opal bus tree` prints this same tree, generated live from the Typer app — it always
reflects the installed version. Positional arguments render as `<name>`, required options
as `--name <type>`, optional options as `[ --name <type> =default ]`.



```text
opal
└── bus (alias: opal-bus)
    │   [Global Options & Flags — place after "bus", before the subcommand]
    │   ├── --api-url <url>                     REST API base URL [env: OPAL_EVENT_API_URL]
    │   ├── --token <token>                     Bearer token [env: OPAL_EVENT_API_TOKEN]
    │   ├── --json                              Output raw JSON (flag)
    │   ├── --timeout <seconds>                 HTTP timeout [default: 30.0]
    │   ├── --opal-session-id <id>              X-Opal-Session-Id header [env: OPAL_SESSION_ID]
    │   ├── --opal-transaction-id <id>          X-Opal-Transaction-Id header [env: OPAL_TRANSACTION_ID]
    │   ├── --opal-causation-id <id>            X-Opal-Causation-Id header [env: OPAL_CAUSATION_ID]
    │   ├── --env-file <path>                   Load this dotenv file instead of ./.env
    │   └── --no-env-file                       Disable dotenv loading and .env initialization
    │
    ├── event                                   Stored events & observed topics
    │   ├── publish <topic>                     Publish event to the bus
    │   │   ├── --data-json <json>              (required) Event data JSON
    │   │   ├── [--id <uuid>]                   Explicit event UUID
    │   │   ├── [--source <src>]                Event source [default: opal-bus-rest]
    │   │   └── [--timestamp <rfc3339>]         Timestamp [default: now]
    │   ├── list                                List stored events
    │   │   ├── [--limit <int>]                 Max items, 1–200 [default: 50]
    │   │   ├── [--topic <topic>]               Topic exact filter
    │   │   ├── [--source <src>]                Source filter
    │   │   ├── [--from <rfc3339>]              Created >= timestamp
    │   │   └── [--to <rfc3339>]                Created <= timestamp
    │   ├── get <event_id>                      Get stored event by ID
    │   ├── remove <event_id>                   Delete stored event by ID
    │   ├── clear                               Clear all stored events
    │   └── topics                              List observed topics
    │
    ├── log                                     Tail the managed service log
    │   ├── [--lines <n>]                       Last N lines [default: 20]
    │   └── [--follow/--no-follow]              Keep tailing (Ctrl+C to exit)
    ├── tree                                    Print this command tree, generated live
    │   └── [--ascii]                           Plain ASCII instead of rich output
    │
    ├── rules
    │   ├── list                                List rules (bounded catalog)
    │   ├── get <rule_id>                       Get rule by ID
    │   ├── create                              Create new rule
    │   │   ├── [--json <json>]                 Full Rule JSON body
    │   │   └── [--file <path>]                 File path containing JSON
    │   ├── update <rule_id>                    Partially update rule
    │   │   ├── [--json <json>]                 Partial RulePatch JSON body
    │   │   ├── [--file <path>]                 File path containing JSON
    │   │   └── [--if-match <etag>]             Precondition ETag (auto-fetched if omitted)
    │   ├── delete <rule_id>                    Delete rule by ID
    │   │   └── [--if-match <etag>]             Precondition ETag (auto-fetched if omitted)
    │   └── test <rule_id>                      Dry-run evaluate rule against event
    │       └── --event-json <json>             (required) Sample event JSON
    │
    ├── actions
    │   ├── list                                List actions (bounded catalog)
    │   ├── get <action_id>                     Get action by ID
    │   ├── create                              Create new action
    │   │   ├── [--json <json>]                 Full Action JSON body
    │   │   └── [--file <path>]                 File path containing JSON
    │   ├── update <action_id>                  Partially update action
    │   │   ├── [--json <json>]                 Partial ActionPatch JSON body
    │   │   ├── [--file <path>]                 File path containing JSON
    │   │   └── [--if-match <etag>]             Precondition ETag (auto-fetched if omitted)
    │   ├── delete <action_id>                  Delete action by ID
    │   │   └── [--if-match <etag>]             Precondition ETag (auto-fetched if omitted)
    │   └── execute <action_id>                 Manually execute action
    │       └── --event-json <json>             (required) Sample event JSON
    │
    ├── executions
    │   ├── list                                List action executions
    │   │   ├── [--limit <int>]                 Max items, 1–500 [default: 100]
    │   │   ├── [--status <status>]             Filter by execution status
    │   │   ├── [--rule-id <rule_id>]           Filter by rule ID
    │   │   ├── [--action-id <action_id>]       Filter by action ID
    │   │   └── [--event-id <event_id>]         Filter by triggering event ID
    │   └── get <execution_id>                  Get execution details by ID
    │
    ├── config                                  Configuration resources
    │   ├── save                                Capture configuration snapshot
    │   │   └── [--out <file>]                  Write snapshot to file (default: managed store)
    │   ├── load                                Load snapshot atomically
    │   │   ├── [--in <file>]                   YAML/JSON snapshot (default: managed snapshot)
    │   │   └── [--if-match <etag>]             Revision ETag (auto-fetched if omitted)
    │   ├── validate                            Validate a snapshot or live config
    │   │   └── [--in <file>]                   Candidate snapshot file
    │   └── setting                             Service-wide portable settings
    │       ├── list                            List portable settings (flat dotted-key map)
    │       ├── show --name <key>               Show one setting record
    │       ├── set --name <key> --value <v>    Set one setting (JSON or literal value)
    │       │   └── [--if-match <etag>]
    │       └── remove --name <key>             Remove a setting override
    │           └── [--if-match <etag>]
    │
    ├── profile                                 Namespaced profiles (shared + module compartments)
    │   ├── list                                List profiles
    │   ├── add                                 Add a profile
    │   │   ├── [--in <file>]                   Whole profile document (YAML/JSON)
    │   │   ├── [--name <name>] [--description <str>]
    │   │   ├── [--is-active | --no-is-active]  Activate immediately
    │   │   ├── [--shared <file>]               Shared-values object file
    │   │   ├── [--module <file>]               opal-bus compartment file
    │   │   └── [--if-match <etag>]
    │   ├── show <profile_id>                   Show one profile
    │   ├── update <profile_id>                 Patch a profile
    │   │   ├── [--in <file>]                   Patch document (YAML/JSON)
    │   │   ├── [--name | --description | --is-active | --shared | --module]
    │   │   └── [--if-match <etag>]
    │   ├── remove <profile_id>                 Remove profile
    │   │   └── [--if-match <etag>]
    │   └── activate <profile_id>               Select it as the active profile (one at a time)
    │       └── [--if-match <etag>]
    │
    ├── personas                                Named automation identities
    │   ├── list                                List personas (bounded catalog)
    │   │   └── [--enabled | --disabled]        Filter by enabled state
    │   ├── get <persona_id>                    Get persona by ID
    │   ├── create                              Register a persona
    │   │   ├── [--json <json>]                 PersonaCreate JSON body
    │   │   ├── [--file <path>]                 File path containing JSON
    │   │   └── [--if-match <etag>]             Revision ETag (auto-fetched if omitted)
    │   ├── update <persona_id>                 Partially update persona
    │   │   ├── [--json <json>]                 PersonaUpdate JSON body
    │   │   ├── [--file <path>]                 File path containing JSON
    │   │   └── [--if-match <etag>]             Precondition ETag (auto-fetched if omitted)
    │   ├── delete <persona_id>                 Delete persona by ID
    │   │   └── [--if-match <etag>]             Precondition ETag (auto-fetched if omitted)
    │   └── validate <persona_id>               Check registration, enabled state, bindings
    │

    └── service                                 Manage the local opal-bus-svc process
        ├── health [--live | --ready]           Health summary, or liveness/readiness probe
        ├── start                               Start (or restart) the managed server
        │   ├── [--config <path>]               YAML config file [env: OPAL_EVENT_CONFIG]
        │   └── [--append]                      Append to log instead of truncating
        ├── stop                                Stop the managed server (not an error if stopped)
        ├── log                                 Tail the service log
        │   └── [--lines <n>]                   Last N lines [default: 10]
        └── view                                Print the last 100 log lines
```

All `service` commands go through the running service's `POST /api/v1/service/*` endpoints
(pidfile-tracked: `logs/opal_event.pid`, log: `logs/opal_event.log`). `service start` works
as a cold-start when the API is down and as a restart when the managed server is already up.

---

## 5. `event publish`: event publication

`opal bus event publish` sends an event to the REST ingress endpoint (`POST /api/v1/event/`). The server
normalizes any missing metadata (generating a UUID `id`, defaulting `source` to `opal-bus-rest`,
and setting `timestamp` to current UTC time), publishes the event onto the internal ZeroMQ event bus
via a service-owned PUB socket, and responds with `202 Accepted`.

> **Note:** A `202 Accepted` response indicates the event was successfully validated and handed off to the
> publishing subsystem. It does **not** guarantee downstream subscriber receipt or action execution completion.

```
opal bus event publish [OPTIONS] TOPIC
```

| Argument / Option | Default | Description |
|---|---|---|
| `TOPIC` | *(required)* | Dotted event topic (e.g. `vision.object.detected`) matching `^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*)*$` |
| `--data-json TEXT` | *(required)* | JSON-encoded string for the event's `data` payload |
| `--id TEXT` | Server-generated UUID | Explicit event UUID |
| `--source TEXT` | `opal-bus-rest` | Logical source identifier (1–128 characters) |
| `--timestamp TEXT` | Current UTC RFC3339 | Explicit ISO 8601 / RFC 3339 timestamp |

### Examples

```bash
# Basic publish
opal bus event publish vision.object.detected --data-json '{"object":"person","camera":"front_door"}'

# Output (202 Accepted receipt):
# {
#   "id": "e4f3a120-8b1e-4c7b-99f2-2a781b0f56d9",
#   "status": "accepted",
#   "published_at": "2026-10-12T15:40:02.123456Z"
# }

# Publish with custom ID and explicit source
opal bus event publish sensor.temperature.reading \
  --data-json '{"room":"living_room","celsius":21.5}' \
  --source "sensor-node-01" \
  --id "11111111-2222-3333-4444-555555555555"

# Publish with correlation IDs
opal bus --opal-session-id "user-sess-42" \
           --opal-transaction-id "txn-99" \
           event publish user.action.clicked --data-json '{"button":"panic"}'
```

---

## 6. `event list`, `get`, `remove`, & `clear`: event history

When `persistence.event_mode` is set to `all` or `matched`, observed events are stored in the SQLite
database and queryable via the CLI.

### `event list`: list stored events

```
opal bus event list [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--limit INT` | `50` | Maximum items to return (1–200) |
| `--topic TEXT` | `None` | Filter by exact topic |
| `--source TEXT` | `None` | Filter by source identifier |
| `--from TEXT` | `None` | Filter events created at or after this RFC 3339 timestamp |
| `--to TEXT` | `None` | Filter events created at or before this RFC 3339 timestamp |

```bash
# List events in table format
opal bus event list

# Filter by topic and limit
opal bus event list --topic vision.object.detected --limit 10

# Filter by time range
opal bus event list --from "2026-10-12T00:00:00Z" --to "2026-10-12T12:00:00Z"

# Get raw JSON output
opal bus --json event list --limit 2
```

### `event get`: get an event by ID

```
opal bus event get EVENT_ID
```

```bash
opal bus event get e4f3a120-8b1e-4c7b-99f2-2a781b0f56d9
```

Output:
```json
{
  "id": "e4f3a120-8b1e-4c7b-99f2-2a781b0f56d9",
  "topic": "vision.object.detected",
  "source": "opal-bus-rest",
  "timestamp": "2026-10-12T15:40:02.123456Z",
  "data": {
    "camera": "front_door",
    "object": "person"
  }
}
```

### `event remove`: delete an individual stored event

Deletes a single stored event by its unique ID. Returns an error if the event does not exist.

```
opal bus event remove <EVENT_ID>
```

```bash
opal bus event remove 7b8d9c2e-4f1a-4e3b-9a8c-1d2e3f4a5b6c
# Output:
# Deleted event '7b8d9c2e-4f1a-4e3b-9a8c-1d2e3f4a5b6c'.
```

With `--json`:
```bash
opal bus event remove 7b8d9c2e-4f1a-4e3b-9a8c-1d2e3f4a5b6c --json
# Output:
# {
#   "deleted": "7b8d9c2e-4f1a-4e3b-9a8c-1d2e3f4a5b6c"
# }
```

### `event clear`: clear all stored events

Deletes all stored events from all topics in the database.

```
opal bus event clear
```

```bash
opal bus event clear
# Output:
# Cleared all events.
```

---

## 7. `event topics`: topic catalog

`opal bus event topics` lists all topics currently observed in stored events or defined across rules.

```bash
opal bus event topics
```

Output:
```json
[
  "intent.recognized",
  "sensor.temperature.reading",
  "vision.object.detected"
]
```

> **Note:** If `persistence.event_mode` is set to `none`, the topic list will reflect topics defined
> in configured rules, as unpersisted ephemeral events are not recorded in the database.

---

## 8. `rules`: rule management

Rules match incoming events by topic pattern and condition expressions, dispatching one or more actions
when all conditions evaluate to true.

### `rules list`

Lists all rules in the bounded configuration catalog (no pagination):

```bash
opal bus rules list
```

Example table output:
```
ID                ENABLED  TOPIC     ACTIONS
front_door_alert  yes      vision.*  ["announce_person", "send_notification"]
temp_alert        no       sensor.*  ["log_alert"]
```

### `rules get`

Retrieves a single rule by ID:

```bash
opal bus rules get front_door_alert
```

Output:
```json
{
  "id": "front_door_alert",
  "enabled": true,
  "topic": "vision.*",
  "conditions": [
    {
      "path": "data.object",
      "operator": "eq",
      "value": "person"
    }
  ],
  "actions": [
    "announce_person",
    "send_notification"
  ]
}
```

### `rules create`

Registers a new rule. The rule payload must be valid JSON:

```
opal bus rules create [--json TEXT | --file PATH]
```

```bash
# Using inline JSON:
opal bus rules create --json '{
  "id": "living_room_temp",
  "enabled": true,
  "topic": "sensor.temperature.reading",
  "conditions": [
    {"path": "data.room", "operator": "eq", "value": "living_room"},
    {"path": "data.celsius", "operator": "gt", "value": 25.0}
  ],
  "actions": ["send_notification"]
}'

# From a file:
opal bus rules create --file examples/sample_rule.json
```

#### Rule schema specification

- `id`: Alphanumeric string matching `^[a-zA-Z][a-zA-Z0-9_-]*$`.
- `enabled`: Boolean (default: `true`).
- `topic`: Topic pattern matching either:
  - Exact topic: e.g. `vision.object.detected`
  - Prefix wildcard: e.g. `vision.*` (matches `vision.object`, `vision.object.detected`; does **not** match bare `vision` or `visionary`)
- `conditions`: List of condition objects evaluated with logical **AND**:
  - `path`: Dotted JSON path into the event (e.g. `data.object`, `data.sensors.0.temp`).
  - `operator`: One of `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `exists`, `contains`.
  - `value`: Target value compared against the resolved path.
- `actions`: List of registered action IDs to execute upon matching.

#### Condition operators

| Operator | Evaluates to true when | Notes |
|---|---|---|
| `eq` | `path_value == value` | Strict type matching |
| `ne` | `path_value != value` | Strict type matching |
| `gt` | `path_value > value` | Numbers only (integers/floats; booleans excluded) |
| `gte` | `path_value >= value` | Numbers only |
| `lt` | `path_value < value` | Numbers only |
| `lte` | `path_value <= value` | Numbers only |
| `in` | `path_value in value` | `value` must be a JSON array |
| `not_in` | `path_value not in value` | `value` must be a JSON array |
| `exists` | `found == bool(value)` | Checks path presence; `value: false` tests absence |
| `contains` | `value in path_value` | Substring match if string; element match if list |

### `rules update`

Partially updates an existing rule. Supports `--if-match` (auto-fetched if omitted):

```
opal bus rules update RULE_ID [--json TEXT | --file PATH] [--if-match TEXT]
```

```bash
# Disable a rule
opal bus rules update front_door_alert --json '{"enabled": false}'

# Update conditions and actions
opal bus rules update front_door_alert --json '{
  "conditions": [{"path": "data.object", "operator": "in", "value": ["person", "vehicle"]}],
  "actions": ["announce_person"]
}'
```

### `rules delete`

Deletes a rule by ID. Supports `--if-match` (auto-fetched if omitted):

```
opal bus rules delete RULE_ID [--if-match TEXT]
```

```bash
opal bus rules delete living_room_temp
# Output: deleted rule living_room_temp
```

### `rules test`

Evaluates a rule against a sample event **without executing any actions** (dry-run mode). This is
invaluable for debugging condition logic before enabling rules in production.

```
opal bus rules test RULE_ID --event-json TEXT
```

```bash
opal bus rules test front_door_alert --event-json '{
  "topic": "vision.object.detected",
  "data": {
    "object": "person",
    "camera": "front_door"
  }
}'
```

Output:
```json
{
  "matched": true,
  "action_ids": [
    "announce_person",
    "send_notification"
  ],
  "checks": [
    {
      "kind": "topic",
      "pattern": "vision.*",
      "matched": true
    },
    {
      "kind": "condition",
      "path": "data.object",
      "operator": "eq",
      "matched": true
    }
  ]
}
```

If a condition fails, `matched` will be `false` and the failing check will report `"matched": false`.

---

## 9. `actions`: action management

Actions define executable tasks triggered by rules or manual invocations. OPAL Bus supports three
polymorphic action types: **shell**, **http**, and **python**.

### `actions list`

Lists all actions in the catalog:

```bash
opal bus actions list
```

Example table output:
```
ID                TYPE    ENABLED
announce_person   shell   yes
send_notification http    yes
process_detection python  yes
```

### `actions get`

Retrieves an action's full configuration:

```bash
opal bus actions get announce_person
```

Output:
```json
{
  "id": "announce_person",
  "type": "shell",
  "enabled": true,
  "mode": "exec",
  "executable": "/bin/echo",
  "args": ["person detected at {{data.camera}}"],
  "stdin": "none",
  "timeout_seconds": 10
}
```

### `actions create`

Creates a new action from inline JSON or a file:

```
opal bus actions create [--json TEXT | --file PATH]
```

#### Action Types & Schemas

#### 1. Shell Actions (`type: "shell"`)

Shell actions run local executables or scripts in an isolated process group. Commands are executed
directly via `argv` lists (`shell=False`), preventing shell injection attacks.

```json
{
  "id": "run_backup_script",
  "type": "shell",
  "enabled": true,
  "mode": "bash",
  "script_path": "/opt/scripts/backup.sh",
  "args": ["--target", "{{data.volume}}"],
  "stdin": "event_json",
  "timeout_seconds": 30
}
```

- `mode`:
  - `"exec"`: Direct binary execution (`executable` required).
  - `"sh"`, `"bash"`, `"cmd"`, `"powershell"`: Interpreter script execution (`script_path` required).
- `executable`: Absolute path to binary (for `exec` mode).
- `script_path`: Absolute path to script (for interpreter modes).
- `args`: List of argument strings. Supports template expressions `{{data.path}}` and `{{event}}`.
- `stdin`:
  - `"event_json"`: Feeds full normalized event JSON to standard input.
  - `"none"`: Detaches stdin (`DEVNULL`).
- `timeout_seconds`: Execution timeout (1–3600 seconds; defaults to service `default_timeout_seconds`).

#### 2. HTTP Actions (`type: "http"`)

HTTP actions send outbound HTTP requests to allowlisted endpoints. Every destination URL is verified
against `security.http_action_allowlist` (matching host, port, and scheme) and DNS-resolved to block
SSRF attacks against link-local and metadata addresses. Redirects are disabled.

```json
{
  "id": "notify_webhook",
  "type": "http",
  "enabled": true,
  "method": "POST",
  "url": "http://127.0.0.1:9000/alerts",
  "headers": {
    "Content-Type": "application/json",
    "X-Alert-Source": "{{event.source}}"
  },
  "body_mode": "template",
  "body": {
    "camera": "{{data.camera}}",
    "alert_time": "{{event.timestamp}}"
  },
  "timeout_seconds": 15
}
```

- `method`: `GET`, `POST`, `PUT`, `PATCH`, or `DELETE`.
- `url`: Target endpoint URL.
- `headers`: Optional key-value header mapping (values can use templates).
- `body_mode`:
  - `"template"`: Body is rendered using `{{data.path}}` templates.
  - `"event_json"`: Sends the entire raw event JSON as request body.
  - `"none"`: No body sent.
- `body`: JSON structure used when `body_mode` is `"template"`.

#### 3. Python Actions (`type: "python"`)

Python actions execute registered Python functions in an isolated child Python process
(`opal_event.plugins.runner`). The target function must accept an event dict and return a JSON-serializable
dict or value:

```python
# In my_module/handler.py:
def handle_event(event: dict) -> dict:
    return {"processed": True, "count": len(event.get("data", {}))}
```

Action definition:
```json
{
  "id": "run_python_handler",
  "type": "python",
  "enabled": true,
  "module": "my_module.handler",
  "function": "handle_event",
  "timeout_seconds": 10
}
```

- `module`: Importable Python module path (`^[a-zA-Z_]\w*(\.[a-zA-Z_]\w*)*$`).
- `function`: Target function name (`^[a-zA-Z_]\w*$`).

### Templating in Actions

Action arguments, headers, and bodies support placeholder templating:
- `{{event}}`: Expands to the entire event dictionary.
- `{{data.field}}`: Expands to a specific field in the event `data` payload.
- Dotted paths navigate nested dictionaries and list indices (e.g. `{{data.cameras.0.id}}`).
- **Type preservation:** When a template string contains *only* a placeholder (e.g. `"{{data.count}}"`),
  the resolved value preserves its original JSON type (integer, float, boolean, list, object).
- **String interpolation:** When placeholders are embedded in surrounding text (e.g. `"prefix_{{data.id}}"`),
  values are converted to strings.

### `actions update`

Partially updates an existing action. Supports `--if-match` (auto-fetched if omitted):

```
opal bus actions update ACTION_ID [--json TEXT | --file PATH] [--if-match TEXT]
```

```bash
# Update timeout and enable flag
opal bus actions update announce_person --json '{"timeout_seconds": 20}'

# Update HTTP action URL
opal bus actions update send_notification --json '{"url": "http://127.0.0.1:9000/v2/notify"}'
```

### `actions delete`

Deletes an action by ID. Supports `--if-match` (auto-fetched if omitted):

```
opal bus actions delete ACTION_ID [--if-match TEXT]
```

```bash
opal bus actions delete announce_person
# Output: deleted action announce_person
```

> **Note:** If an action is currently referenced by any rule, deletion is rejected with `HTTP 409 Conflict`.
> You must remove the action reference from all rules before deleting it.

### `actions execute`

Manually triggers an action with an event payload. The action is executed immediately through the
bounded executor pool, and the resulting execution record is returned:

```
opal bus actions execute ACTION_ID --event-json TEXT
```

```bash
opal bus actions execute announce_person --event-json '{
  "topic": "manual.test",
  "data": {"camera": "front_door"}
}'
```

Output:
```json
{
  "id": "c8b417e9-3891-4cf1-831e-450f381289de",
  "event_id": null,
  "rule_id": null,
  "action_id": "announce_person",
  "status": "completed",
  "trigger": "manual",
  "created_at": "2026-10-12T15:45:00.100000Z",
  "started_at": "2026-10-12T15:45:00.102000Z",
  "finished_at": "2026-10-12T15:45:00.115000Z",
  "duration_ms": 13,
  "exit_code": 0,
  "http_status": null,
  "stdout": "person detected at front_door\n",
  "stderr": "",
  "result": null,
  "error_code": null,
  "error_message": null,
  "action_revision": "\"1-a1b2c3d4\""
}
```

---

## 10. `executions`: execution history

Whenever an action is triggered (by a matching rule or manual execution), an `Execution` record is
created in SQLite to track its progress, lifecycle timestamps, outputs, and errors.

### `executions list`

Lists execution history with optional filtering and pagination:

```
opal bus executions list [OPTIONS]
```

| Option | Default | Description |
|---|---|---|
| `--limit INT` | `100` | Maximum items to return (1–500) |
| `--status TEXT` | `None` | Filter by status (`queued`, `running`, `completed`, `failed`, `timed_out`, `dropped`) |
| `--rule-id TEXT` | `None` | Filter by rule ID |
| `--action-id TEXT` | `None` | Filter by action ID |
| `--event-id TEXT` | `None` | Filter by triggering event ID |

```bash
# List recent executions in table format
opal bus executions list

# Filter by failed executions
opal bus executions list --status failed

# Filter by action ID
opal bus executions list --action-id announce_person --limit 20
```

Example table output:
```
ID                                    ACTION_ID        STATUS     TRIGGER  CREATED_AT
c8b417e9-3891-4cf1-831e-450f381289de  announce_person  completed  manual   2026-10-12T15:45:00.100000Z
a1111111-2222-3333-4444-555555555555  send_notification failed    rule     2026-10-12T15:46:12.450000Z
```

### `executions get`

Retrieves full details for a single execution:

```
opal bus executions get EXECUTION_ID
```

```bash
opal bus executions get a1111111-2222-3333-4444-555555555555
```

Output:
```json
{
  "id": "a1111111-2222-3333-4444-555555555555",
  "event_id": "e4f3a120-8b1e-4c7b-99f2-2a781b0f56d9",
  "rule_id": "front_door_alert",
  "action_id": "send_notification",
  "status": "failed",
  "trigger": "rule",
  "created_at": "2026-10-12T15:46:12.450000Z",
  "started_at": "2026-10-12T15:46:12.455000Z",
  "finished_at": "2026-10-12T15:46:12.490000Z",
  "duration_ms": 35,
  "exit_code": null,
  "http_status": 500,
  "stdout": null,
  "stderr": null,
  "result": {"error": "internal database failure"},
  "error_code": "http_status_error",
  "error_message": "HTTP 500",
  "action_revision": "\"1-a1b2c3d4\""
}
```

### Execution Statuses

| Status | Meaning |
|---|---|
| `queued` | Enqueued in the bounded executor queue waiting for an available worker |
| `running` | Currently executing inside an active worker thread/subprocess |
| `completed` | Completed successfully (shell exit 0, HTTP 2xx, or Python return) |
| `failed` | Execution failed (non-zero exit code, HTTP 4xx/5xx, plugin exception, or template error) |
| `timed_out` | Killed after exceeding the configured timeout |
| `dropped` | Worker queue was full when submitted (`error_code: queue_full`); never executed |

---

## 11. `settings`: portable service settings

The Opal Bus service distinguishes between **restart-only system settings** (such as server host/port,
ZeroMQ network bindings, and database file paths) and **portable runtime settings** that can be modified
live without restarting the service.

### `config setting list`

Inspects the current portable settings as a flat dotted-key map:

```bash
opal bus config setting list
```

Output:
```json
{
  "execution.max_workers": 4,
  "execution.queue_size": 100,
  "execution.default_timeout_seconds": 30,
  "execution.overflow": "drop_and_log",
  "execution.retry_enabled": false,
  "execution.max_output_bytes": 65536,
  "persistence.event_mode": "all",
  "persistence.retention_days": 7,
  "persistence.execution_history_enabled": true,
  "max_event_bytes": 1048576
}
```

### `config setting show` / `set` / `remove`

Read, set, or remove a single portable setting by its dotted key (the same key space
as the Portable Settings Reference below). `set` parses `--value` as JSON first and
falls back to the literal string; `set` and `remove` auto-fetch the current revision
unless `--if-match` is given. `remove` deletes the persistent override — the effective
value falls back to the registered default.

```bash
opal bus config setting show --name execution.queue_size
opal bus config setting set --name execution.queue_size --value 150
opal bus config setting remove --name execution.queue_size
```

#### Portable Settings Reference

| Field | Range / Values | Description |
|---|---|---|
| `execution.max_workers` | 1–128 | Number of worker threads executing actions |
| `execution.queue_size` | 1–100,000 | Depth of the in-memory action execution queue |
| `execution.default_timeout_seconds` | 1–3,600 | Fallback timeout when an action specifies none |
| `execution.overflow` | `"drop_and_log"` | Policy when queue is full (drops action and logs record) |
| `execution.retry_enabled` | `false` | Action retries are not supported in v1 |
| `execution.max_output_bytes` | 0–10,485,760 | Maximum stdout/stderr bytes captured per execution |
| `persistence.event_mode` | `"all"`, `"matched"`, `"none"` | Which events to persist to SQLite |
| `persistence.retention_days` | 1–3,650 | Number of days before expired events are purged |
| `persistence.execution_history_enabled`| `true` | Execution logging is always active |
| `max_event_bytes` | 1–1,048,576 | Maximum payload cap for ZeroMQ and REST events |

---

## 12. `config save` / `load` / `validate`: configuration snapshots

Configuration snapshots are portable `OpalConfigSnapshot` envelopes containing all rules, actions,
personas, profiles, and portable setting overrides. Sensitive local configuration (secrets, database
paths, network bindings) is excluded, making snapshots safe to commit to version control or migrate
across environments.

### `config save`

Captures the persistent configuration. Without `--out` the snapshot is stored in the service's
managed snapshot store; with `--out` it is written to a local file instead:

```
opal bus config save [--out FILE]
```

```bash
# Store in the managed snapshot store
opal bus config save

# Save to a file
opal bus config save --out snapshot.json
# Output: snapshot written to snapshot.json
```

Snapshot envelope format:
```json
{
  "format_version": "1.0.0",
  "module": "opal-bus",
  "created_at": "2026-01-01T00:00:00Z",
  "settings": { "execution.max_workers": 8 },
  "resources": { "profiles": [], "personas": [], "rules": [], "actions": [] }
}
```

### `config validate`

Validates a candidate snapshot — or the live configuration when `--in` is omitted — without applying
any changes:

```
opal bus config validate [--in FILE]
```

```bash
opal bus config validate --in snapshot.json
```

Output on success:
```json
{
  "valid": true,
  "errors": [],
  "warnings": []
}
```

If validation fails (for example, an unknown setting key or resource section), the command outputs
the structured issue list and exits with code `1`:

```json
{
  "valid": false,
  "errors": [
    { "code": "unknown_setting", "path": "settings.nope.key", "message": "unknown setting key 'nope.key'" }
  ],
  "warnings": []
}
```

### `config load`

Atomically replaces the complete portable configuration — setting overrides revert to defaults when
omitted by the snapshot, and omitted resource sections become empty. With `--in` the candidate file
is loaded; without it the managed snapshot is loaded (fails if none exists). Supports `--if-match`
(auto-fetched if omitted):

```
opal bus config load [--in FILE] [--if-match TEXT]
```

```bash
opal bus config load --in snapshot.json
```

Output:
```json
{
  "applied": true,
  "pending_restart_fields": [],
  "warnings": []
}
```

---

## 13. Health, readiness, and metrics

OPAL Bus provides standard endpoints for container orchestration, monitoring, and debugging.

### `service health`

Returns overall system health:

```bash
opal bus service health
```

Output:
```json
{
  "name": "opal-bus-svc",
  "version": "0.5.0",
  "api_version": "v1",
  "status": "ok",
  "live": true,
  "ready": true,
  "details": {
    "broker_running": true,
    "database_ready": true,
    "executor_healthy": true,
    "stats": { "observed_events": 1420, "executions_completed": 348 }
  },
  "active_profile_id": null,
  "checked_at": "2026-01-01T00:00:00Z",
  "uptime_seconds": 61.2,
  "pending_restart": false,
  "pending_restart_fields": []
}
```

- `status`: `"ok"`, `"degraded"`, or `"error"`.
- `details.broker_running`: Indicates the ZeroMQ XSUB/XPUB proxy is healthy.
- `details.database_ready`: Indicates SQLite WAL connection is functional.
- `details.stats`: Runtime metrics (see below).
- `pending_restart`: `true` if changes were made to restart-only YAML settings on disk; `pending_restart_fields` lists the divergent dotted paths.

#### `service health --live` (Liveness Probe)

Fast liveness check intended for Kubernetes or systemd (`GET /api/v1/health/live`). It only confirms
the process is answering HTTP requests. Requires no authentication.

```bash
opal bus service health --live
```

Output:
```json
{
  "status": "ok",
  "details": null
}
```

#### `service health --ready` (Readiness Probe)

Readiness probe intended for load balancers (`GET /api/v1/health/ready`). Checks that the ZeroMQ
broker is running and the database is reachable. Requires no authentication. When either check
fails the server returns `503` and the command exits with status `1`, so it can be used directly in
scripts (e.g. `until opal bus service health --ready; do sleep 1; done`).

```bash
opal bus service health --ready
```

Output:
```json
{
  "status": "ok",
  "details": {
    "broker": "ok",
    "database": "ok"
  }
}
```

`--live` and `--ready` are mutually exclusive.

### Runtime metrics (`details.stats`)

`opal bus service health` embeds the operational counters under `details.stats` (the old
`GET /api/v1/stats/` surface is retired):

- `observed_events`: Total events received by the internal observer.
- `invalid_events`: Events rejected by the internal observer as invalid.
- `matched_events`: Events that matched at least one enabled rule.
- `executions_completed`: Completed actions with successful outcomes.
- `executions_failed`: Actions that returned errors or non-zero status.
- `executions_dropped`: Actions dropped due to queue overflow.
- `queue_depth`: Number of actions currently waiting in the executor queue.
- `active_workers`: Number of worker threads currently executing an action.
- `rejected_publications`: Publications rejected because the publisher queue was full.
- `fanout_dropped`: REST admissions whose best-effort ZeroMQ fan-out was lost to saturation (the admission itself succeeded).

---

## 14. Walkthroughs

### 14.1 Complete CRUD and execution tour

This walkthrough registers an action, creates a rule, tests the rule logic in dry-run mode, triggers
an execution via event publication, inspects the result, and cleans up.

```bash
# 1. Verify service health
opal bus service health

# 2. Create a shell action
opal bus actions create --json '{
  "id": "say_hello",
  "type": "shell",
  "enabled": true,
  "mode": "exec",
  "executable": "/bin/echo",
  "args": ["Hello, {{data.name}}!"],
  "stdin": "none"
}'

# 3. Create a rule referencing the action
opal bus rules create --json '{
  "id": "greet_user",
  "enabled": true,
  "topic": "user.greet",
  "conditions": [
    {"path": "data.name", "operator": "exists", "value": true}
  ],
  "actions": ["say_hello"]
}'

# 4. Dry-run test the rule
opal bus rules test greet_user --event-json '{"topic":"user.greet","data":{"name":"Alice"}}'

# 5. Publish an event to trigger the rule
opal bus event publish user.greet --data-json '{"name":"Alice"}'

# 6. Verify execution outcome
sleep 1
opal bus executions list --rule-id greet_user --limit 1

# 7. Manually execute the action directly
opal bus actions execute say_hello --event-json '{"topic":"manual","data":{"name":"Bob"}}'

# 8. Clean up (delete rule first, action, then clear test events)
opal bus rules delete greet_user
opal bus actions delete say_hello
opal bus event clear
```

### 14.2 Webhook alert configuration

Set up an automated webhook notification when high temperature is detected:

```bash
# 1. Register HTTP webhook action
opal bus actions create --json '{
  "id": "alert_webhook",
  "type": "http",
  "enabled": true,
  "method": "POST",
  "url": "http://127.0.0.1:9000/alerts",
  "headers": {"Content-Type": "application/json"},
  "body_mode": "template",
  "body": {
    "alert": "high_temperature",
    "sensor": "{{data.sensor_id}}",
    "temperature": "{{data.temp_c}}"
  }
}'

# 2. Register rule matching high temperature readings
opal bus rules create --json '{
  "id": "high_temp_rule",
  "enabled": true,
  "topic": "sensor.temperature",
  "conditions": [
    {"path": "data.temp_c", "operator": "gte", "value": 30.0}
  ],
  "actions": ["alert_webhook"]
}'

# 3. Test with a normal temperature reading (should not match)
opal bus rules test high_temp_rule --event-json '{"topic":"sensor.temperature","data":{"temp_c":22.0,"sensor_id":"s1"}}'
# "matched": false

# 4. Test with an alert temperature reading (matches)
opal bus rules test high_temp_rule --event-json '{"topic":"sensor.temperature","data":{"temp_c":32.5,"sensor_id":"s1"}}'
# "matched": true
```

---

## 15. Scripting and automation

### JSON processing with `jq`

Always pass `--json` to `opal bus` when writing shell scripts.

```bash
# Extract all rule IDs
opal bus --json rules list | jq -r '.[].id'

# List IDs of all failed executions in the last hour
opal bus --json executions list --status failed | jq -r '.[].id'

# Count observed events
opal bus --json service health | jq .details.stats.observed_events

# Find all actions referenced by enabled rules
opal bus --json rules list | jq -r '.[] | select(.enabled) | .actions[]' | sort -u
```

### CI/CD configuration guard

Validate configuration snapshots in CI before deploying changes to production:

```bash
#!/usr/bin/env bash
set -euo pipefail

echo "Validating snapshot..."
opal bus config validate --in config/snapshot.json

echo "Deploying to production..."
opal bus --api-url http://prod-bus.local:8080 config load --in config/snapshot.json

echo "Checking health..."
opal bus --api-url http://prod-bus.local:8080 service health --ready
echo "Deployment successful!"
```

### Batch operations

```bash
# Disable all rules matching a pattern
for rule_id in $(opal bus --json rules list | jq -r '.[].id' | grep '^temp_'); do
  echo "Disabling rule: $rule_id"
  opal bus rules update "$rule_id" --json '{"enabled": false}'
done
```

---

## 16. Troubleshooting

| Symptom | Cause / Fix |
|---|---|
| `Error: cannot reach Opal Bus API: ...` | The service is not running or the URL is incorrect. Start `opal-bus-svc` or check `--api-url` / `$OPAL_EVENT_API_URL`. |
| `No such option: --json` | Global options must precede subcommands: use `opal bus --json rules list`. |
| `HTTP 401: unauthorized` | The service has REST authentication enabled. Pass `--token <token>` or set `$OPAL_EVENT_API_TOKEN`. |
| `HTTP 404: not_found` | Resource does not exist. Check `rules list` or `actions list` for valid IDs. |
| `HTTP 409: conflict` on action delete | Action is still referenced by an active rule. Remove the action from all rules before deleting it. |
| `HTTP 412: precondition_failed` | The resource was modified concurrently since the ETag was read. Retry the operation. |
| `HTTP 422: validation_error` | Payload failed schema validation. Check error detail for failing property and type constraints. |
| `HTTP 422: invalid_header` | A context correlation header (`X-Opal-*`) contained invalid characters (must be 1–128 printable ASCII characters). |
| `destination_not_allowed` in HTTP execution | Target URL is not permit-listed in `security.http_action_allowlist` or resolves to a blocked link-local/private address. |
| `template_error` in action execution | The action template referenced a path that does not exist in the event. Verify event structure. |
| Action execution `status: dropped` | Worker pool queue is full (`queue_depth` exceeded `queue_size`). Increase `max_workers` or `queue_size` in settings. |
| `timeout` in execution | Action ran longer than configured `timeout_seconds`. Increase timeout or optimize script/endpoint. |

---

## 17. Appendix: CLI ↔ REST mapping

All REST endpoints reside under `/api/v1`. Collection endpoints use trailing slashes. All OpenAPI
operations declared in `openapi/opal_bus_v0.5.0.yaml` (including `openapi/shared/opal_kernel.yaml`) are
mapped below:

| CLI command | HTTP method | API endpoint | If-Match / ETag |
|---|---|---|---|
| `opal bus event publish` | `POST` | `/api/v1/event/` | None |
| `opal bus event list` | `GET` | `/api/v1/event/` | None |
| `opal bus event clear` | `DELETE` | `/api/v1/event/` | None |
| `opal bus event get` | `GET` | `/api/v1/event/{event_id}` | None |
| `opal bus event remove` | `DELETE` | `/api/v1/event/{event_id}` | None |
| `opal bus event topics` | `GET` | `/api/v1/topic/` | Response carries strong `ETag` |
| `opal bus rules list` | `GET` | `/api/v1/rule/` | Response carries strong `ETag` |
| `opal bus rules create` | `POST` | `/api/v1/rule/` | Required (`If-Match`; auto-fetched) |
| `opal bus rules get` | `GET` | `/api/v1/rule/{rule_id}` | Response carries strong `ETag` |
| `opal bus rules update` | `PATCH` | `/api/v1/rule/{rule_id}` | Required (`If-Match`; auto-fetched) |
| `opal bus rules delete` | `DELETE` | `/api/v1/rule/{rule_id}` | Required (`If-Match`; auto-fetched) |
| `opal bus rules test` | `POST` | `/api/v1/rule/{rule_id}/test` | None |
| `opal bus actions list` | `GET` | `/api/v1/action/` | Response carries strong `ETag` |
| `opal bus actions create` | `POST` | `/api/v1/action/` | Required (`If-Match`; auto-fetched) |
| `opal bus actions get` | `GET` | `/api/v1/action/{action_id}` | Response carries strong `ETag` |
| `opal bus actions update` | `PATCH` | `/api/v1/action/{action_id}` | Required (`If-Match`; auto-fetched) |
| `opal bus actions delete` | `DELETE` | `/api/v1/action/{action_id}` | Required (`If-Match`; auto-fetched) |
| `opal bus actions execute` | `POST` | `/api/v1/action/{action_id}/execute` | None |
| `opal bus executions list` | `GET` | `/api/v1/execution/` | None |
| `opal bus executions get` | `GET` | `/api/v1/execution/{execution_id}` | None |
| `opal bus config setting list` | `GET` | `/api/v1/setting/` | Response carries strong `ETag` |
| `opal bus config setting show` | `GET` | `/api/v1/setting/{key}` | None |
| `opal bus config setting set` | `PUT` | `/api/v1/setting/{key}` | Required (`If-Match`; auto-fetched) |
| `opal bus config setting remove` | `DELETE` | `/api/v1/setting/{key}` | Required (`If-Match`; auto-fetched) |
| `opal bus config save` | `POST` | `/api/v1/config/save` | Response carries captured revision `ETag` |
| `opal bus config load` | `POST` | `/api/v1/config/load` | Required (`If-Match`; auto-fetched) |
| `opal bus config validate` | `POST` | `/api/v1/config/validate` | None |
| `opal bus profile list` | `GET` | `/api/v1/profile/` | Response carries strong `ETag` |
| `opal bus profile add` | `POST` | `/api/v1/profile/` | Required (`If-Match`; auto-fetched) |
| `opal bus profile show` | `GET` | `/api/v1/profile/{profile_id}` | Response carries strong `ETag` |
| `opal bus profile update` | `PATCH` | `/api/v1/profile/{profile_id}` | Required (`If-Match`; auto-fetched) |
| `opal bus profile remove` | `DELETE` | `/api/v1/profile/{profile_id}` | Required (`If-Match`; auto-fetched) |
| `opal bus profile activate` | `POST` | `/api/v1/profile/{profile_id}/activate` | Required (`If-Match`; auto-fetched) |
| `opal bus service health` | `GET` | `/api/v1/health/` | None |
| `opal bus personas list` | `GET` | `/api/v1/persona/` | Response carries strong `ETag` |
| `opal bus personas create` | `POST` | `/api/v1/persona/` | Required (`If-Match`; auto-fetched) |
| `opal bus personas get` | `GET` | `/api/v1/persona/{persona_id}` | Response carries strong `ETag` |
| `opal bus personas update` | `PATCH` | `/api/v1/persona/{persona_id}` | Required (`If-Match`; auto-fetched) |
| `opal bus personas delete` | `DELETE` | `/api/v1/persona/{persona_id}` | Required (`If-Match`; auto-fetched) |
| `opal bus personas validate` | `POST` | `/api/v1/persona/{persona_id}/validate` | None |
| `opal bus service health --live` | `GET` | `/api/v1/health/live` | None (no auth required) |
| `opal bus service health --ready` | `GET` | `/api/v1/health/ready` | None (no auth required) |
| `opal bus service start` | `POST` | `/api/v1/service/start` | None |
| `opal bus service stop` | `POST` | `/api/v1/service/stop` | None |
| `opal bus service log` | `GET` | `/api/v1/service/log` | None |
