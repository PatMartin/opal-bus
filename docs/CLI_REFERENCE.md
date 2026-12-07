# OPAL Bus CLI Reference

The `opal bus` CLI manages OPAL Bus through its REST API. The shorter
`opal-bus` executable is the standalone alias.

```bash
opal bus --help
opal-bus --help
opal bus tree --ascii
```

Use the top-level command tree for the exact commands and options in the
installed version:

```text
opal bus
|-- log [--lines] [--follow]
|-- tree [--ascii]
|-- event publish|list|get|remove|clear|topics
|-- rules list|create|get|update|delete|test
|-- actions list|create|get|update|delete|execute
|-- executions list|get
|-- config save|load|validate|setting
|-- profile list|add|show|update|remove|activate
`-- service start|stop|log|view
```

## Global options

Global options belong immediately after `bus`:

```bash
opal bus --api-url http://127.0.0.1:8080 event topics
opal bus --json event list --limit 5
```

| Option | Environment variable | Default / purpose |
|---|---|---|
| `--api-url <url>` | `OPAL_BUS_API_URL` | `http://127.0.0.1:8080` |
| `--token <token>` | `OPAL_BUS_API_TOKEN` | Bearer token |
| `--json` | - | Print raw JSON instead of a table |
| `--timeout <seconds>` | - | HTTP timeout; default `30.0` |
| `--opal-session-id <id>` | `OPAL_SESSION_ID` | Add `X-Opal-Session-Id` |
| `--opal-transaction-id <id>` | `OPAL_TRANSACTION_ID` | Add `X-Opal-Transaction-Id` |
| `--opal-causation-id <id>` | `OPAL_CAUSATION_ID` | Add `X-Opal-Causation-Id` |
| `--env-file <path>` | - | Load a specific dotenv file instead of `./.env` |
| `--no-env-file` | - | Skip dotenv loading |

## Input and output

Commands that accept a JSON or YAML document support:

```bash
opal bus rules create --json '{"id":"rule1","enabled":true,"topic":"demo.event","conditions":[],"actions":[]}'
opal bus rules create --file rule.json
cat rule.json | opal bus rules create
```

Stdin is used only when neither `--json` nor `--file` is supplied and stdin is
not a terminal. Configuration and profile files may be JSON or YAML.

Add `--json` before the subcommand to emit raw JSON. ETags protect writes:
update and delete commands normally fetch the current ETag automatically, while
`--if-match` can supply it explicitly.

## Events

| Command | Purpose |
|---|---|
| `opal bus event publish <topic> --data-json <json>` | Publish a normalized event |
| `opal bus event list [--limit] [--topic] [--source] [--from] [--to]` | List stored events |
| `opal bus event get <event_id>` | Get one stored event |
| `opal bus event remove <event_id>` | Delete one stored event |
| `opal bus event clear` | Delete all stored events |
| `opal bus event topics` | List observed topics |

```bash
opal bus event publish demo.hello \
  --source quickstart \
  --id 8e9c6f20-8d9d-4c7a-a96d-0bf10cae67d9 \
  --timestamp 2026-11-30T17:47:45Z \
  --data-json '{"message":"world"}'

opal bus event list --topic demo.hello --limit 20
opal bus event get 8e9c6f20-8d9d-4c7a-a96d-0bf10cae67d9
opal bus event topics
```

`202 Accepted` means the REST ingress accepted the event and applied local
routing/persistence policy. ZeroMQ fan-out is best effort and may be missed
while a subscriber is disconnected or joining.

## Rules

| Command | Purpose |
|---|---|
| `opal bus rules list` | List the complete bounded rule catalog |
| `opal bus rules get <rule_id>` | Get a rule |
| `opal bus rules create [--json|--file]` | Create a rule |
| `opal bus rules update <rule_id> [--json|--file] [--if-match]` | Partially update a rule |
| `opal bus rules delete <rule_id> [--if-match]` | Delete a rule |
| `opal bus rules test <rule_id> --event-json <json>` | Match a sample event without executing actions |

```bash
opal bus rules create --json '{
  "id":"greeting",
  "enabled":true,
  "topic":"demo.greeting",
  "conditions":[{"path":"data.name","operator":"exists","value":true}],
  "actions":["greeter"]
}'

opal bus rules test greeting --event-json \
  '{"topic":"demo.greeting","data":{"name":"Ada"}}'

opal bus rules update greeting --json '{"enabled":false}'
opal bus rules delete greeting
```

Conditions on a rule are AND-ed. Exact topics and wildcard patterns follow the
topic semantics in [the ZeroMQ protocol](../specs/zeromq_protocol.md).

## Actions

| Command | Purpose |
|---|---|
| `opal bus actions list` | List the complete bounded action catalog |
| `opal bus actions get <action_id>` | Get an action |
| `opal bus actions create [--json|--file]` | Create a shell, HTTP, or Python action |
| `opal bus actions update <action_id> [--json|--file] [--if-match]` | Partially update an action |
| `opal bus actions delete <action_id> [--if-match]` | Delete an action not referenced by a rule |
| `opal bus actions execute <action_id> --event-json <json> [--idempotency-key]` | Execute an action manually |

```bash
opal bus actions create --json '{
  "id":"greeter",
  "type":"shell",
  "enabled":true,
  "mode":"exec",
  "executable":"/bin/echo",
  "args":["Hello, {{data.name}}!"],
  "stdin":"none",
  "timeout_seconds":10
}'

opal bus actions execute greeter \
  --event-json '{"topic":"demo.manual","data":{"name":"Grace"}}' \
  --idempotency-key retry-001
```

Shell actions use argv without a shell. HTTP destinations must pass the
configured allowlist. Python actions load trusted plugin code; they are not a
hostile-code sandbox.

## Executions

| Command | Purpose |
|---|---|
| `opal bus executions list [--limit] [--status] [--rule-id] [--action-id] [--event-id]` | Filter execution history |
| `opal bus executions get <execution_id>` | Inspect status, timing, and captured output |

```bash
opal bus executions list --status failed
opal bus executions list --rule-id greeting --limit 20
opal bus executions get 2b3e5a8c-0d41-4c9e-bc6f-6a05c7e8d912
```

Typical statuses include `queued`, `running`, `succeeded`, `failed`,
`timed_out`, and `dropped`. Execution history is an audit trail, not a replay
mechanism or delivery acknowledgment.

## Portable settings

The setting commands edit live, portable service settings:

```bash
opal bus config setting list
opal bus config setting show --name execution.queue_size
opal bus config setting set --name execution.queue_size --value 200
opal bus config setting remove --name execution.queue_size
```

`--value` accepts a JSON value or a literal string. Transport bindings and
other restart-owned fields remain in the YAML configuration.

## Configuration snapshots

| Command | Purpose |
|---|---|
| `opal bus config save [--out <file>]` | Save to the managed snapshot or write a JSON file |
| `opal bus config validate [--in <file>]` | Validate a file or the live configuration |
| `opal bus config load [--in <file>] [--if-match]` | Atomically replace persistent portable configuration |

```bash
opal bus config save --out snapshot.json
opal bus config validate --in snapshot.json
opal bus config load --in snapshot.json
```

`config validate` exits with status `1` when the candidate is invalid.

## Profiles

Profiles use namespaced portable documents. The Bus compartment is
`modules["opal-bus"]`; foreign module compartments are preserved on read.

| Command | Purpose |
|---|---|
| `opal bus profile list` | List profiles |
| `opal bus profile add [--in|--name|--description|--is-active|--shared|--module]` | Create a profile |
| `opal bus profile show <profile_id>` | Get a profile |
| `opal bus profile update <profile_id> [fields] [--if-match]` | Patch a profile |
| `opal bus profile remove <profile_id> [--if-match]` | Delete a profile |
| `opal bus profile activate <profile_id> [--if-match]` | Activate one profile locally |

```bash
opal bus profile add --name "Night demo" --description "Example profile"
opal bus profile list
opal bus profile activate <profile_id>
```

## Service lifecycle

| Command | Purpose |
|---|---|
| `opal bus service start [--config] [--append]` | Start or restart the managed service |
| `opal bus service stop` | Stop the managed service |
| `opal bus service log [--lines]` | Read service log lines through the API or local fallback |
| `opal bus service view` | Print the last 100 service log lines |
| `opal bus log [--lines] [--follow|--no-follow]` | Tail `logs/opal_event.log` locally |

The service process uses `logs/opal_event.pid` and `logs/opal_event.log`.
`service start` can cold-start locally when the REST API is unreachable and
can restart the managed process through REST when it is running.

## REST mapping

| CLI | REST operation |
|---|---|
| `opal bus event ...` | `/api/v1/event/` and `/api/v1/topic/` |
| `opal bus rules ...` | `/api/v1/rule/` |
| `opal bus actions ...` | `/api/v1/action/` |
| `opal bus executions ...` | `/api/v1/execution/` |
| `opal bus config setting ...` | `/api/v1/config/setting/{key}` |
| `opal bus config save/load/validate` | `/api/v1/config/*` |
| `opal bus profile ...` | `/api/v1/profile/*` |
| `opal bus service ...` | `/api/v1/service/*` |

The [OpenAPI contract](../openapi/opal_bus_v0.6.0.yaml) is the authoritative
REST interface. For end-to-end workflows, see the [Cookbook](COOKBOOK.md).
