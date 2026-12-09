![OPAL Bus — event bus, rules, and actions](opal-bus.png)

# OPAL Bus
### When something happens, make something useful happen.

A camera spots a person. A microphone hears an intent. A sensor crosses a threshold. Something in your software says, **"Hey, this just happened."**

**OPAL Bus** takes it from there: it moves events between services, checks simple rules, and kicks off useful actions. Think of it as the nervous system of [OPAL](https://github.com/PatMartin/opal)—a project building computing and intelligence that can perceive, respond, and help through natural interaction. Event is a small, fast, understandable bridge between **noticing** and **doing**: valuable on its own for any event-driven automation, and the piece that lets the other OPAL modules react to each other.

~~~text
opal-look notices a person ───┐
opal-listen recognizes intent ├──▶ OPAL EVENT ──▶ match rule ──▶ run action
a sensor reports a reading ──┘         │                          │
                                       ├── ZeroMQ event bus        ├── shell command
                                       ├── REST API + Typer CLI    ├── HTTP webhook
                                       └── SQLite history         └── Python function
~~~

OPAL Bus is deliberately practical:

- **Publish once, let interested services listen.** ZeroMQ XSUB/XPUB provides a lightweight topic-based bus.
- **Express behavior as data.** Match an exact topic or a `prefix.*` pattern, optionally with conditions on JSON fields.
- **Choose your action.** Launch a registered executable/script, call an allowlisted HTTP endpoint, or invoke a Python plugin.
- **See what happened.** Inspect event history, rule tests, and execution results.
- **Operate it your way.** REST-first FastAPI service, a Typer CLI, and a browser-based SPA all work with the same API.
- **Keep the brakes.** Bounded workers and queues, timeouts, restricted HTTP destinations, and no automatic retries.

> **Design promise:** It is a *best-effort* event bus, not a durable job queue. A `202 Accepted` publish receipt does **not** mean every subscriber received the event or an action finished. Use execution history to check what actually ran.

## Development status

> **Work in progress.** I'm actively building OPAL and will break things often. Expect breaking changes to commands, configuration, and interfaces. No stability or backward-compatibility guarantees are made.

Two things worth knowing today:

- **No configuration file ships in this repository.** `config/opal_event.yaml` is gitignored and required at startup—[installation step 2](#2-create-your-configuration-file) provides a ready-to-use starter.

**Contents:** [Installation](#installation) · [Command tree](#the-complete-typer-command-tree) · [CLI guide](#cli-guide-from-first-event-to-useful-automations) · [How it works](#how-it-works-under-the-hood) · [Configuration](#configuration-safety-and-operations) · [Troubleshooting](#troubleshooting) · [Develop & test](#develop-test-and-measure) · [Documentation](#further-documentation) · [Contributing & license](#contributing-and-license)

**What you can do with it:**

- **Turn any event into a local action**—publish a topic, match it with a rule, run a script. [Try the hello →](#use-case-1-give-your-event-bus-a-voice-a-harmless-hello)
- **Turn a sensor reading into an outbound webhook**—threshold rules plus allowlisted HTTP actions. [Heat alert →](#use-case-3-a-garage-sensor-raises-an-alert-above-a-threshold) [Webhook →](#use-case-5-call-an-http-webhook-when-a-rule-matches)
- **Wire OPAL modules together**—with OPAL Look and OPAL Listen running, camera detections and voice intents drive real automations. [Front door →](#use-case-2-your-camera-sees-someone-at-the-front-door) [Voice intent →](#use-case-4-route-an-opal-listen-intent-into-an-automation)

## Installation

Requires **Python 3.11+**. The optional web UI also needs **Node.js and npm**. Examples below use Linux/macOS; Windows PowerShell instructions follow.

### 1. Get the code and install the CLI + service

~~~bash
git clone https://github.com/PatMartin/opal-bus.git
cd opal-bus

python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

mkdir -p config var
~~~

For Windows PowerShell, substitute:

~~~powershell
git clone https://github.com/PatMartin/opal-bus.git
cd opal-bus

py -3 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

New-Item -ItemType Directory -Force -Path config,var
~~~

The install gives you **three commands**:

| Command | What it does |
| --- | --- |
| `opal-bus-svc` | Runs the FastAPI + ZeroMQ service |
| `opal bus ...` | Unified OPAL Typer command group |
| `opal-bus ...` | Shorter alias for the same Bus CLI |

The Python package and the OpenAPI contract are both at **0.7.0** (`pyproject.toml` for the distribution, `openapi/opal_bus_v0.7.0.yaml` for the REST contract).

[`openapi/opal_bus_v0.7.0.yaml`](openapi/opal_bus_v0.7.0.yaml) is the authoritative REST contract, with [`openapi/shared/opal_kernel.yaml`](openapi/shared/opal_kernel.yaml) as the shared OPAL suite kernel. Bus profiles preserve suite metadata and allow one active profile at a time; the current Bus compartment has no settings, so activation does not tune the service. Configuration snapshots and managed service lifecycle are separate APIs.

### 2. Create your configuration file

The service refuses to start without a YAML config, and none ships in the repo—`config/opal_event.yaml` is deliberately gitignored so your local settings stay yours. Save this starter as `config/opal_event.yaml`:

~~~yaml
version: 1

server:
  host: 127.0.0.1
  port: 8080

zeromq:
  publishers: tcp://127.0.0.1:5555   # producers (PUB) connect here
  subscribers: tcp://127.0.0.1:5556  # consumers (SUB) connect here
  max_event_bytes: 1048576
  curve:
    enabled: false
    server_public_key_file: null
    server_secret_key_file: null
    authorized_client_keys_file: null

security:
  rest_auth:
    enabled: false
    token_env: OPAL_BUS_API_TOKEN
  http_action_allowlist:
    - host: 127.0.0.1
      ports: [9000]
      schemes: [http]

execution:
  max_workers: 4
  queue_size: 100
  default_timeout_seconds: 30
  overflow: drop_and_log
  retry_enabled: false
  max_output_bytes: 65536

persistence:
  database: var/opal_event.db        # the only strictly required field
  event_mode: all
  retention_days: 7
  execution_history_enabled: true

actions:
  - id: announce_person
    type: shell
    enabled: true
    mode: exec
    executable: /bin/echo            # Windows: use "powershell" with args ["-c","echo ..."]
    args: ["person detected at {{data.camera}}"]
    stdin: none
    timeout_seconds: 10

  - id: send_notification
    type: http
    enabled: true
    method: POST
    url: http://127.0.0.1:9000/notify
    body_mode: template
    body:
      camera: "{{data.camera}}"
      event: "{{event}}"
    timeout_seconds: 15

  - id: process_detection
    type: python
    enabled: true
    module: opal_bus.plugins.example
    function: handle_event
    timeout_seconds: 10

rules:
  - id: front_door_alert
    enabled: true
    topic: vision.*
    conditions:
      - path: data.object
        operator: eq
        value: person
    actions:
      - announce_person
      - send_notification
~~~

Only `persistence.database` is strictly required—everything else falls back to the defaults shown in [Configuration](#configuration-safety-and-operations). The starter's `front_door_alert` rule and three actions are what the examples below build on. Network bindings, REST auth, CURVE credentials, and the database path need a restart to take effect; execution, persistence modes, rules, and actions hot-reload.

### 3. Start the service

~~~bash
opal-bus-svc --config config/opal_event.yaml --log-level info
~~~

Keep that terminal open. In a **second terminal**, activate the virtual environment from the repository directory and check that it answers:

~~~bash
source .venv/bin/activate
opal bus event topics
opal bus rules list
~~~

Default local endpoints:

| Purpose | Address |
| --- | --- |
| REST API | `http://127.0.0.1:8080` |
| Swagger UI | `http://127.0.0.1:8080/docs` |
| ZeroMQ producer connection (PUB → XSUB) | `tcp://127.0.0.1:5555` |
| ZeroMQ consumer connection (SUB ← XPUB) | `tcp://127.0.0.1:5556` |

Those ZeroMQ addresses are **not HTTP URLs**. You can change them in your [configuration](#2-create-your-configuration-file).

You can manage the service from the CLI: `opal bus service start` (works cold or as a restart), `opal bus service stop`, `opal bus service log`, and `opal bus log --follow`. It tracks the process via `logs/opal_event.pid` and writes `logs/opal_event.log`.

### 4. Publish your first event

~~~bash
opal bus event publish workshop.hello \
  --data-json '{"message":"The nervous system is awake!"}' \
  --source quickstart

opal bus event list --topic workshop.hello
opal bus event topics
~~~

The starter configuration stores observed events (`persistence.event_mode: all`). Event delivery and observation are asynchronous, so history may not appear instantly.

> **Heads-up:** The starter YAML already registers a `front_door_alert` rule and three example actions. Explore them with `opal bus rules list` and `opal bus actions list`; do not recreate those IDs unless you first remove the existing definitions.

### 5. Optional: run the web console

~~~bash
cd spa
npm ci
npm run dev
~~~

Open `http://localhost:5173`. The Vite dev server proxies `/api` to `http://127.0.0.1:8080` by default; set `OPAL_BUS_API_URL` before starting Vite to use another backend. Build with `npm run build` (output: `spa/dist`); a production host must also route `/api` to the backend.

## The complete Typer command tree

Everything under `opal bus` is also available under **`opal-bus`**. This tree reflects [the actual Typer implementation](src/opal_bus/cli/main.py), not a proposed future interface.

~~~text
opal
└── bus                                       (alias: opal-bus)
    │
    │  GLOBAL OPTIONS (place after "bus", before the subcommand)
    ├── --api-url URL                           default: http://127.0.0.1:8080
    ├── --token TOKEN                           bearer auth, when enabled
    ├── --json                                  raw JSON output
    ├── --timeout SECONDS                       default: 30
    ├── --opal-session-id ID                    correlation header
    ├── --opal-transaction-id ID                correlation header
    ├── --opal-causation-id ID                  correlation header
    ├── --env-file PATH                         load this dotenv file instead of ./.env
    ├── --no-env-file                           disable dotenv loading
    │
    ├── event                                   stored events & topics
    │   ├── publish TOPIC --data-json JSON      [--id UUID] [--source TEXT]
    │   │                                       [--timestamp RFC3339]
    │   ├── list                                [--limit 50] [--topic TOPIC]
    │   │                                       [--source TEXT] [--from RFC3339]
    │   │                                       [--to RFC3339]
    │   ├── get EVENT_ID
    │   ├── remove EVENT_ID
    │   ├── clear                               delete ALL stored events
    │   └── topics
    │
    ├── rules
    │   ├── list
    │   ├── get RULE_ID
    │   ├── create                              [--json JSON | --file PATH | stdin]
    │   ├── update RULE_ID                      [--json JSON | --file PATH | stdin]
    │   │                                       [--if-match ETAG]
    │   ├── delete RULE_ID                      [--if-match ETAG]
    │   └── test RULE_ID --event-json JSON
    │
    ├── actions
    │   ├── list
    │   ├── get ACTION_ID
    │   ├── create                              [--json JSON | --file PATH | stdin]
    │   ├── update ACTION_ID                    [--json JSON | --file PATH | stdin]
    │   │                                       [--if-match ETAG]
    │   ├── delete ACTION_ID                    [--if-match ETAG]
    │   └── execute ACTION_ID --event-json JSON
    │                                           [--idempotency-key KEY]
    │
    ├── executions
    │   ├── list                                [--limit 100] [--status STATUS]
    │   │                                       [--rule-id ID] [--action-id ID]
    │   │                                       [--event-id ID]
    │   └── get EXECUTION_ID
    │
    ├── config
    │   ├── save                                [--out PATH]
    │   ├── load                                [--in PATH] [--if-match ETAG]
    │   ├── validate                            [--in PATH]
    │   └── setting                             portable, live-adjustable settings
    │       ├── list
    │       ├── show --name KEY
    │       ├── set --name KEY --value VALUE    [--if-match ETAG]
    │       └── remove --name KEY               [--if-match ETAG]
    │
    ├── profile                                 named setting profiles
    │   ├── list
    │   ├── add                                 [--in PATH] [--name TEXT]
    │   │                                       [--description TEXT] [--is-active]
    │   │                                       [--shared] [--module PATH]
    │   ├── show PROFILE_ID
    │   ├── update PROFILE_ID                   [--in PATH] ... [--if-match ETAG]
    │   ├── remove PROFILE_ID                   [--if-match ETAG]
    │   └── activate PROFILE_ID                 [--if-match ETAG]
    │
    ├── service                                 manage the local opal-bus-svc
    │   ├── start                               restart/start the managed server
    │   │                                       [--config PATH] [--append]
    │   ├── stop
    │   ├── log                                 [--lines 10]
    │   └── view
    │
    ├── log                                     [--lines 20] [--follow]
    └── tree                                    [--ascii]  print this tree, live
~~~

`opal bus tree` prints this same tree generated live from the installed Typer app—it is the definitive reference for your version.

Every level supports `--help`:

~~~bash
opal bus --help
opal bus rules --help
opal bus actions execute --help
opal-bus --help
~~~

**Global option gotcha:** `opal bus --json rules list` requests machine-readable output; `opal bus rules create --json '{"id":...}'` sends a JSON *payload*. The same flag name serves two different purposes depending on its position.

## CLI guide: from first event to useful automations

### Learn the three building blocks

| Building block | Think of it as | Example |
| --- | --- | --- |
| **Event** | "Something happened." | `vision.object.detected` with `{"object":"person"}` |
| **Rule** | "When this event matches these conditions…" | A person appears on a `vision.*` topic |
| **Action** | "…do this." | Run a script, POST a webhook, call Python |

An event is a **topic** and a JSON **data** value, with optional ID, source, and timestamp. A rule combines a topic match with zero or more **AND** conditions. Each matching rule schedules its referenced enabled actions independently.

You don't need to register topics first. Choose descriptive lower-case dotted names like `intent.recognized`, `vision.object.detected`, and `sensor.temperature.reading`.

### Connect to a different service

~~~bash
# Instead of typing the URL for every command:
export OPAL_BUS_API_URL=http://127.0.0.1:8080
# Only set a token if REST bearer authentication is enabled:
# export OPAL_BUS_API_TOKEN='your-token'

opal bus event topics

# Or override the endpoint for one call:
opal bus --api-url http://127.0.0.1:8080 --timeout 10 event topics

# Use raw JSON output when scripting:
opal bus --json rules list
~~~

Supported variables: `OPAL_BUS_API_URL`, `OPAL_BUS_API_TOKEN`, `OPAL_SESSION_ID`, `OPAL_TRANSACTION_ID`, and `OPAL_CAUSATION_ID`.

For rule and action create/update requests, supply a JSON body three ways:

~~~bash
opal bus rules create --json '{"id":"example","enabled":false,"topic":"demo.test","conditions":[],"actions":["announce_person"]}'
opal bus rules create --file my-rule.json
cat my-rule.json | opal bus rules create
~~~

These are **alternative** ways to send a payload; don't run all three with the same rule ID.

### Use case 1: Give your event bus a voice (a harmless hello)

Let's connect a real event to a real action. First register an action that runs `/bin/echo`. Then add a rule that calls it when someone is greeted.

~~~bash
# Register an action. Shell mode "exec" uses an argv array, not a shell command string.
opal bus actions create --json '{
  "id": "demo_greet",
  "type": "shell",
  "enabled": true,
  "mode": "exec",
  "executable": "/bin/echo",
  "args": ["Hello, {{data.name}}!"],
  "stdin": "none",
  "timeout_seconds": 10
}'

# Connect that action to a topic with a simple condition.
opal bus rules create --json '{
  "id": "demo_greeting_rule",
  "enabled": true,
  "topic": "demo.greeting",
  "conditions": [
    {"path":"data.name","operator":"exists","value":true}
  ],
  "actions": ["demo_greet"]
}'

# Dry-run the rule: check the match WITHOUT running the action.
opal bus rules test demo_greeting_rule \
  --event-json '{"topic":"demo.greeting","data":{"name":"Ada"}}'

# Now make it happen.
opal bus event publish demo.greeting --data-json '{"name":"Ada"}' --source demo

# Observe the execution record (it may arrive shortly after publishing).
opal bus executions list --rule-id demo_greeting_rule
~~~

You should see a rule-test result with `"matched": true`, followed by an execution record. Use `opal bus executions get EXECUTION_ID` to inspect the exact status, output, and any error.

Or invoke the action directly—no matching rule needed:

~~~bash
opal bus actions execute demo_greet \
  --event-json '{"topic":"demo.manual","data":{"name":"Grace"}}'
~~~

An execute request **schedules** work; the returned execution record and its later status tell you how it went.

When you're finished:

~~~bash
opal bus rules delete demo_greeting_rule
opal bus actions delete demo_greet
~~~

Delete the rule first because it references the action. These cleanup commands leave unrelated events intact.

### Use case 2: Your camera sees someone at the front door

The starter configuration comes with an illustrative OPAL Look → OPAL Bus path: `front_door_alert` matches `vision.*` events when `data.object` is `person`.

~~~bash
# Inspect the preconfigured pieces.
opal bus rules get front_door_alert
opal bus actions get announce_person
opal bus actions get send_notification

# Test the rule safely.
opal bus rules test front_door_alert --event-json '{
  "topic": "vision.object.detected",
  "source": "opal-look",
  "data": {"object":"person","camera":"front_door","confidence":0.94}
}'

# Publish a simulated detection.
opal bus event publish vision.object.detected \
  --source opal-look \
  --data-json '{"object":"person","camera":"front_door","confidence":0.94}'

# Inspect activity and failures, if any.
opal bus executions list --rule-id front_door_alert
opal bus executions list --status failed
~~~

The sample `announce_person` action writes a message with `/bin/echo`; the sample `send_notification` action POSTs to `http://127.0.0.1:9000/notify`. **That receiver isn't included or started by this project.** The HTTP execution may fail until you run a receiver there. A successful rule match does not guarantee successful actions.

This is the same flow you can use with a genuine OPAL Look producer—just send the real camera's normalized event instead of the CLI simulation.

### Use case 3: A garage sensor raises an alert above a threshold

Make an independent rule that reacts only to a sufficiently hot garage. This shows **numeric comparisons**, **multiple conditions**, and **topic specificity**.

~~~bash
opal bus actions create --json '{
  "id":"demo_heat_log",
  "type":"shell",
  "enabled":true,
  "mode":"exec",
  "executable":"/bin/echo",
  "args":["Garage heat alert: {{data.celsius}} C"],
  "stdin":"none"
}'

opal bus rules create --json '{
  "id":"demo_garage_hot",
  "enabled":true,
  "topic":"sensor.temperature.reading",
  "conditions":[
    {"path":"data.zone","operator":"eq","value":"garage"},
    {"path":"data.celsius","operator":"gte","value":35}
  ],
  "actions":["demo_heat_log"]
}'

# This should NOT match.
opal bus rules test demo_garage_hot \
  --event-json '{"topic":"sensor.temperature.reading","data":{"zone":"garage","celsius":24}}'

# This should match, still without executing anything.
opal bus rules test demo_garage_hot \
  --event-json '{"topic":"sensor.temperature.reading","data":{"zone":"garage","celsius":38.5}}'

# Live event: now the action can run.
opal bus event publish sensor.temperature.reading \
  --source garage-sensor \
  --data-json '{"zone":"garage","celsius":38.5}'
~~~

Need to quiet it temporarily? Disable the rule without deleting it:

~~~bash
opal bus rules update demo_garage_hot --json '{"enabled":false}'
opal bus rules get demo_garage_hot
# When ready: opal bus rules update demo_garage_hot --json '{"enabled":true}'
~~~

Clean up by deleting `demo_garage_hot` and then `demo_heat_log`.

### Use case 4: Route an OPAL Listen intent into an automation

Voice is more useful when a recognized phrase can *cause* something. Suppose OPAL Listen emits `intent.recognized` with the structured intent `lights.turn_on`.

~~~bash
opal bus actions create --json '{
  "id":"demo_voice_ack",
  "type":"shell",
  "enabled":true,
  "mode":"exec",
  "executable":"/bin/echo",
  "args":["Recognized intent: {{data.intent}}"],
  "stdin":"none"
}'

opal bus rules create --json '{
  "id":"demo_lights_intent",
  "enabled":true,
  "topic":"intent.recognized",
  "conditions":[
    {"path":"data.intent","operator":"eq","value":"lights.turn_on"}
  ],
  "actions":["demo_voice_ack"]
}'

opal bus event publish intent.recognized --source opal-listen \
  --data-json '{"intent":"lights.turn_on","room":"office"}'

opal bus executions list --rule-id demo_lights_intent
~~~

The example *acknowledges* the intent with an echo. It does **not** actually switch on a light. To do that, replace the action with a trusted local script, an HTTP action targeting your own approved home-automation endpoint, or a Python plugin. This separation is intentional: **recognition, decision, execution** stay independently testable.

### Use case 5: Call an HTTP webhook when a rule matches

HTTP actions are great for a home-automation service, dashboard, notification gateway, or another OPAL component.

~~~bash
opal bus actions create --json '{
  "id":"demo_notify_webhook",
  "type":"http",
  "enabled":true,
  "method":"POST",
  "url":"http://127.0.0.1:9000/notify",
  "body_mode":"template",
  "body":{
    "kind":"heat_alert",
    "zone":"{{data.zone}}",
    "celsius":"{{data.celsius}}"
  },
  "timeout_seconds":15
}'

# Try it manually with sample event data.
opal bus actions execute demo_notify_webhook --event-json '{
  "topic":"sensor.temperature.reading",
  "data":{"zone":"garage","celsius":38.5}
}'
~~~

The starter configuration **allows HTTP actions only to** `http://127.0.0.1:9000`. You must supply a server handling `POST /notify` for success. To route this action automatically, add its ID to a matching rule's `actions` list, e.g. the garage rule from Use case 3, and re-enable that rule.

> Template values like `{{data.celsius}}` preserve their JSON number type when they occupy the entire string. Text such as `"Alert: {{data.celsius}}"` is rendered as a string. Missing fields cause a template error rather than silently inventing a value.

### Use case 6: Use Python instead of shell or HTTP

The repository includes a small runnable example module:

~~~bash
opal bus actions get process_detection

opal bus actions execute process_detection --event-json '{
  "topic":"vision.object.detected",
  "data":{"object":"person","camera":"driveway"}
}'
~~~

The preconfigured `process_detection` action calls `opal_bus.plugins.example.handle_event`. Custom Python actions register an importable `module` and `function`, with the function receiving the event dictionary and returning JSON-serializable output. They run in a separate child interpreter; that is **process isolation, not a sandbox** for untrusted code.

### Use case 7: Explore what happened (and why)

The CLI is also a compact troubleshooting console.

~~~bash
# Recent observed events
opal bus event list --limit 20
opal bus event list --topic vision.object.detected --source opal-look
opal bus event topics

# Recent action runs
opal bus executions list --limit 20
opal bus executions list --status failed
opal bus executions list --action-id announce_person
opal bus executions get EXECUTION_ID

# Operational view
opal bus event topics
opal bus service log
opal bus config setting list
~~~

Useful details:

- Event history supports `--limit` (1–200, default 50), `--topic`, `--source`, `--from`, and `--to`. Timestamps use RFC3339.
- Execution history supports `--limit` (1–500, default 100), `--status`, `--rule-id`, `--action-id`, and `--event-id`.
- Rules and actions are **bounded catalogs**, not cursor-paginated lists.
- `opal bus --json executions list` and the other formatted collection commands print JSON arrays, making them convenient for `jq` pipelines.
- `opal bus event clear` deletes **all stored event history**. It does not disable rules; use it cautiously.

With `jq` installed:

~~~bash
opal bus --json executions list | jq '.[] | {id, action_id, status}'
opal bus --json rules list | jq '.[] | select(.enabled) | .id'
~~~

If the rule never matches, start with `rules test`. If it matches but nothing runs, inspect whether its actions are enabled and whether executions were dropped. If an action runs but fails, inspect its execution record and the server logs.

### Use case 8: Tune the service while it's running

Portable settings can be updated through the REST API without editing YAML by hand.

~~~bash
opal bus config setting list

# Increase the number of execution workers and change timeout.
opal bus config setting set --name execution.max_workers --value 6
opal bus config setting set --name execution.default_timeout_seconds --value 20

# Record only events that matched rules.
opal bus config setting set --name persistence.event_mode --value '"matched"'
~~~

`event_mode` supports `all`, `matched`, or `none`. Execution history is a separate setting. Updates to workers, queues, rules, actions, and other portable settings are applied live; changes to network bindings, REST authorization, CURVE credentials, or the SQLite path need a restart.

**Concurrency protection:** `rules update/delete`, `actions update/delete`, `config setting set/remove`, and `config load` use strong ETags. The CLI normally fetches the current ETag for you. Use `--if-match ETAG` when you specifically need to reject a change if someone else edited the resource.

### Use case 9: Take a configuration snapshot before experimenting

~~~bash
# Save a portable snapshot (profiles, rules, actions, portable setting overrides).
opal bus config save --out opal-bus-snapshot.json

# Check that the snapshot is structurally valid; makes no changes.
opal bus config validate --in opal-bus-snapshot.json
~~~

To **load**, the API expects a wrapper shaped `{"snapshot": <saved-config>}`, not the raw snapshot. For example, with `jq`:

~~~bash
jq -n --slurpfile s opal-bus-snapshot.json '{snapshot:$s[0]}' \
  > opal-bus-load.json

opal bus config load --in opal-bus-load.json
~~~

**Important:** Load atomically replaces portable setting overrides, profiles, rules, and actions. The snapshot **does not** include database history, bearer tokens, CURVE secrets, network bindings, or the database path. Treat it as a *configuration* snapshot, not a full disaster-recovery backup.

### A quick rule-writing cheat sheet

| Feature | Meaning | Example |
| --- | --- | --- |
| Exact topic | One topic only | `vision.object.detected` |
| Hierarchical wildcard | Descendant topics; not the bare prefix | `vision.*` |
| Field path | Dotted path within event JSON | `data.camera` |
| `eq` / `ne` | Strict equality / inequality | Person vs. vehicle |
| `gt` / `gte` / `lt` / `lte` | Numeric comparison | Temperature ≥ 35 |
| `in` / `not_in` | Membership in a list | One of several intents |
| `exists` | Field present or absent | `{"value":true}` |
| `contains` | String substring or array element | A tag or message fragment |

All conditions in a rule must pass. There is no OR expression language in the current rule model; split different scenarios into separate rules.

## How it works under the hood

~~~text
             external ZeroMQ PUB clients
                        │
                        ▼  port 5555 (default)
                      XSUB  ─────── ZeroMQ proxy ─────── XPUB ──▶ external SUB clients
                                                    port 5556
     XPUB ──▶ internal observer ──▶ validate + normalize ──┐
                                                        ├─▶ match rules + queue actions
     REST POST /api/v1/event/ ──▶ validate + normalize ───┘   and store history per policy
                              └─▶ best-effort PUB ──▶ XSUB
     Typer CLI ──────────────────▶ REST API
     React SPA ──────────────────▶ REST API
~~~

The ZeroMQ proxy is a best-effort transport; it forwards frames unchanged and never runs actions. The shipped `opal-bus-svc` also includes a rule engine and executor, separate from the transport boundary described in [AGENTS.md](AGENTS.md). Direct ZeroMQ events are processed by an internal observer. REST admission routes matching rules and stores events according to `persistence.event_mode` before best-effort ZeroMQ fan-out. The observer doesn't dispatch the REST echo again. `202 Accepted` does not guarantee delivery or action completion.

### REST-first by design

The [OpenAPI contract](openapi/opal_bus_v0.7.0.yaml) describes the interface. The CLI and SPA are API clients—not independent implementations of business logic. You can use Swagger UI at `/docs`, or build another client against the same API.

| Interface | Role |
| --- | --- |
| `/api/v1/event/` | Publish and inspect stored events |
| `/api/v1/topic/` | List observed topics |
| `/api/v1/rule/` | Manage and test rules |
| `/api/v1/action/` | Manage and manually execute actions |
| `/api/v1/execution/` | Inspect execution history |
| `/api/v1/config/setting/` | Read/update portable settings |
| `/api/v1/config/save`, `load`, `validate` | Portable configuration snapshots |
| `/api/v1/profile/` | Namespaced profiles and local activation |
| `/api/v1/service/*` | Managed service lifecycle and logs |

### If you publish or subscribe over raw ZeroMQ

The wire format is **two multipart frames**: an ASCII topic and a UTF-8 JSON envelope. For example:

~~~text
frame 1: vision.object.detected
frame 2: {"topic":"vision.object.detected","source":"opal-look","data":{"object":"person","camera":"front_door"}}
~~~

A publisher connects a ZeroMQ `PUB` socket to `tcp://127.0.0.1:5555`; a subscriber connects `SUB` to `tcp://127.0.0.1:5556`. Raw SUB filtering is **byte-prefix-based** (subscribe to `vision.`), whereas OPAL rules use application patterns like `vision.*`. Those are related, but **not identical**.

Messages have a 1 MiB ceiling across both frames; `zeromq.max_event_bytes` can lower the limit. There are no subscriber acknowledgments, replay guarantees, exactly-once delivery semantics, or automatic retries. A newly connected PUB/SUB peer can lose early messages while subscriptions propagate ("slow joiner"). See the [wire protocol](specs/zeromq_protocol.md) for framing, security, and Python examples.

## Configuration, safety, and operations

The [starter YAML](#2-create-your-configuration-file) has the main knobs in one place:

~~~yaml
server:
  host: 127.0.0.1
  port: 8080
execution:
  max_workers: 4
  queue_size: 100
  default_timeout_seconds: 30
  overflow: drop_and_log
  retry_enabled: false
persistence:
  database: var/opal_event.db
  event_mode: all
  retention_days: 7
  execution_history_enabled: true
~~~

### Environment and `.env` overrides

Both `opal-bus-svc` and `opal bus` load `./.env` at startup (override with `--env-file PATH`, opt out with `--no-env-file`). If `./.env` doesn't exist, startup creates one pre-filled with a snapshot of the effective settings. Real environment variables always win over `.env` values—including empty strings. See [.env.example](.env.example) for the annotated template.

| Variable | What it controls |
| --- | --- |
| `OPAL_BUS_CONFIG` | Path to the YAML file (default `config/opal_event.yaml`) |
| `OPAL_BUS_HOST` / `OPAL_BUS_PORT` | `server.host` / `server.port` |
| `OPAL_BUS_ZMQ_PUBLISHERS` / `OPAL_BUS_ZMQ_SUBSCRIBERS` | `zeromq.publishers` / `zeromq.subscribers` |
| `OPAL_BUS_DATABASE` | `persistence.database` |
| `OPAL_BUS_API_TOKEN` | Bearer credential—checked by the server when REST auth is enabled, sent by the CLI as `--token` |
| `OPAL_BUS_API_URL` | CLI's REST base URL (default `http://127.0.0.1:8080`) |
| `OPAL_SESSION_ID`, `OPAL_TRANSACTION_ID`, `OPAL_CAUSATION_ID` | CLI correlation headers |

**Precedence:** CLI flag → real environment variable → `.env` file → YAML config → built-in defaults. The `OPAL_BUS_*` overrides apply only to the restart-owned fields above; portable settings change via YAML hot-reload or `opal bus config setting set`.

Environment and `.env` overrides affect only the *effective* (running) configuration — they are schema-validated like stored values but are **never written back** to the YAML file, so a deployment override can't leak into the portable configuration. Overridden values are also covered by the non-loopback safety check (`server.host` non-loopback ⇒ `security.rest_auth.enabled` required).

- **Keep external access deliberate.** Default bindings are loopback-only. Exposing the service beyond localhost requires REST bearer authentication; secure external ZeroMQ access with CURVE and trusted client keys.
- **Shell actions use argv, not an interpolated shell command.** The `exec` mode uses a registered executable; interpreter modes use a registered script path. Event text must not become executable code.
- **HTTP actions use destination allowlists.** A URL must pass scheme/host/port and address checks. An arbitrary event cannot select an arbitrary internet destination.
- **Python plugins are trusted code.** A child process is not a hostile-code sandbox.
- **The queue has limits.** Excess work can be recorded as `dropped` (`queue_full`). Action execution can fail or time out; it is not automatically retried.
- **History is observability, not replay.** SQLite holds observed events according to the persistence mode and records executions separately; retention cleanup runs periodically.
- **Reload behavior matters.** Rule/action and portable changes can take effect live. Transport bindings, CURVE settings, REST auth, and database path changes require a restart.

For deployments and troubleshooting, see [the full user guide](docs/USER_GUIDE.md), [CLI reference](docs/CLI_REFERENCE.md), and [ZeroMQ specification](specs/zeromq_protocol.md).

## Troubleshooting

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| `Error: cannot reach Opal Bus API` (exit 2) | The service isn't running, or the CLI points at the wrong URL | Start it: `opal bus service start` (or `opal-bus-svc --config config/opal_event.yaml` in the foreground). Check `--api-url` / `OPAL_BUS_API_URL`. |
| `ConfigError: configuration file not found` | `config/opal_event.yaml` doesn't exist | Create it per [installation step 2](#2-create-your-configuration-file), or pass `--config PATH` / set `OPAL_BUS_CONFIG`. |
| Published event never appears in `opal bus event list` | Persistence is disabled, or the event did not match a rule in `matched` mode | Check `persistence.event_mode` with `opal bus config setting list`. For direct ZeroMQ publications also check connection and subscription timing. |
| Rule matches in `rules test` but nothing runs | Referenced action is disabled/missing, or the bounded queue dropped it | `opal bus executions list --status dropped` and `--status failed`; verify the action is enabled. |
| HTTP action fails immediately | Destination isn't in `security.http_action_allowlist` | Add the host/port/scheme to the allowlist in your YAML; inspect the exact error with `opal bus executions get EXECUTION_ID`. |
| `HTTP 401` on every call | `security.rest_auth.enabled: true` and no token sent | Export `OPAL_BUS_API_TOKEN` or pass `--token`. |

Deeper diagnostics live in the [user guide](docs/USER_GUIDE.md) and [CLI reference](docs/CLI_REFERENCE.md).

## Develop, test, and measure

~~~bash
# Python tests, branch coverage, and static checks
python -m pip install -e ".[dev]" pytest-cov
python -m pytest --cov=opal_bus --cov-branch --cov-report=term-missing --cov-report=html
ruff check .
ruff format --check .

# Standalone regression on a disposable service (requires Bash)
bash scripts/e2e-regression.sh

# Optional isolated performance probe (not part of normal CI)
python benchmark.py --duration 15 --rule-counts 1,25

# Frontend checks
cd spa
npm ci
npm test
npm run typecheck
npm run build
~~~

The test suite has unit, integration, contract, security, and end-to-end coverage. The benchmarking script measures publication, observation, matching, execution, and queue pressure; throughput is host-dependent.

See the [user guide's testing section](docs/USER_GUIDE.md#11-testing) for SPA coverage, Chromium setup, and platform-specific skips. Run live regressions only against disposable services: the tests rewrite configuration and clear event history.

### Event → Say smoke test

`tests/integration/test_event_say_smoke.py` routes a synthetic `say.request` event through a Bus rule to the bundled `opal_bus.plugins.say_request` action. The action POSTs a `GenerateRequest` to a speech endpoint and writes the returned WAV. The test traces the event ID to a `completed` execution and validates the WAV (RIFF header, positive frame count).

- **Self-contained variant** (always runs): a stub endpoint synthesizes a WAV — covers event→rule→action→receipt plumbing, with the speech engine itself faked.
- **Live variant** (skipped unless `OPAL_SAY_URL` is set): run a real `opal-say` service with Piper or Kokoro installed, a voice + profile configured, and set `OPAL_SAY_URL`/`OPAL_SAY_VOICE`/`OPAL_SAY_ENGINE`, e.g. `OPAL_SAY_URL=http://127.0.0.1:8002 pytest tests/integration/test_event_say_smoke.py`. No ports conflict with Event's defaults (REST 8080, ZMQ 5555/5556).

## Project map

~~~text
opal-bus/
├── opal-bus.png                 project artwork
├── README.md                      this guide
├── LICENSE                        Apache-2.0
├── pyproject.toml                 package + CLI entry points
├── openapi/opal_bus_v0.7.0.yaml  OpenAPI contract (+ shared/opal_kernel.yaml)
├── .env.example                   annotated dotenv template
├── config/opal_event.yaml         your config (gitignored—see installation step 2)
├── examples/                      sample JSON payloads
├── docs/CLI_REFERENCE.md          detailed command reference
├── docs/COOKBOOK.md               standalone + suite recipes
├── docs/USER_GUIDE.md             extended operator guide
├── specs/zeromq_protocol.md       wire protocol and delivery semantics
├── src/opal_bus/
│   ├── cli/                       Typer REST client
│   ├── routers/                   FastAPI routes
│   ├── zeromq_broker.py           event transport and observer
│   ├── rules.py                   topic/condition matching
│   ├── actions/                   shell, HTTP, Python runners
│   ├── executor.py                bounded work pool
│   ├── config.py                  YAML settings and reload
│   └── db.py                      SQLite persistence
├── spa/                           React + TypeScript + Vite
└── tests/                         unit, integration, contract, security, E2E
~~~

## Further documentation

- [CLI reference](docs/CLI_REFERENCE.md)—every command, option, and payload in detail
- [Cookbook](docs/COOKBOOK.md)—standalone one-liners plus OPAL suite integration recipes
- [User guide](docs/USER_GUIDE.md)—deployment, security, REST usage, and operations
- [Profile migration](docs/PROFILE_MIGRATION.md)—compartments, activation, and legacy records
- [OpenAPI contract](openapi/opal_bus_v0.7.0.yaml)—the authoritative REST interface (shared kernel: `openapi/shared/opal_kernel.yaml`)
- [ZeroMQ wire protocol](specs/zeromq_protocol.md)—framing, delivery semantics, raw PUB/SUB examples
- [Interactive API docs](http://127.0.0.1:8080/docs)—Swagger UI, while the service is running

## Contributing and license

Issues and pull requests are welcome on [GitHub](https://github.com/PatMartin/opal-bus). Before submitting, run the applicable checks in [Develop, test, and measure](#develop-test-and-measure).

Licensed under the [Apache License, Version 2.0](LICENSE).

---

**OPAL Bus doesn't need to be the smartest service in the room.** It just needs to reliably connect the services that notice things with the ones that can do something useful about them—while making every rule, action, and failure easy to understand.

**Explore the rest of OPAL:** [OPAL](https://github.com/PatMartin/opal) · [OPAL Look](https://github.com/PatMartin/opal-look) · [OPAL Listen](https://github.com/PatMartin/opal-listen) · [OPAL Talk](https://github.com/PatMartin/opal-talk) · [OPAL Think](https://github.com/PatMartin/opal-think)
