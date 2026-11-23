#!/usr/bin/env bash
# ==============================================================================
# OPAL Bus CLI Test Suite (scripts/test-events.sh)
# ==============================================================================
#
# DESCRIPTION:
#   Comprehensive automated integration and end-to-end regression test suite
#   for the OPAL Bus command-line interface (`opal-bus`).
#
# CLI INVOCATION PATTERN:
#   opal-bus <arguments>
#
# CAPABILITIES TESTED:
#   1. CLI Discovery & Help Commands
#      - opal-bus --help
#      - Subcommand help: event, rules, actions, executions, config
#   2. Service Health, Readiness & Diagnostics
#      - opal-bus service health
#      - opal-bus service health --live (unauthenticated liveness probe)
#      - opal-bus service health --ready (unauthenticated readiness probe)
#      - opal-bus tree --ascii
#   3. Portable Service Settings
#      - opal-bus config setting list & opal-bus --json config setting list
#      - opal-bus config setting set --name '<key>' --value '<value>'
#      - opal-bus config setting show --name '<key>'
#   4. Action Management Lifecycle
#      - opal-bus actions list
#      - opal-bus actions create --json '<action>'
#      - opal-bus actions create --file '<path>'
#      - opal-bus actions get <action_id>
#      - opal-bus actions execute <action_id> --event-json '<event>'
#      - opal-bus actions update <action_id> --json '<patch>'
#      - opal-bus actions delete <action_id>
#   5. Rule Management Lifecycle
#      - opal-bus rules list
#      - opal-bus rules create --json '<rule>'
#      - opal-bus rules create --file '<path>'
#      - opal-bus rules get <rule_id>
#      - opal-bus rules test <rule_id> --event-json '<event>' (matching & non-matching)
#      - opal-bus rules update <rule_id> --json '<patch>'
#      - opal-bus rules delete <rule_id>
#   6. Precondition & Dependency Conflict Enforcement
#      - opal-bus actions delete <action_id> (fails with HTTP 409 when rule references action)
#   7. Event Bus Publishing & Inspection
#      - opal-bus event publish <topic> --data-json '<data>'
#      - opal-bus event publish with custom --id, --source, and --timestamp
#      - opal-bus event list
#      - opal-bus event list with filters: --topic, --source, --limit
#      - opal-bus event get <event_id>
#      - opal-bus event topics
#      - opal-bus event remove <event_id>
#      - opal-bus event clear
#   8. Action Execution History
#      - opal-bus executions list
#      - opal-bus executions list with filters: --status, --action-id
#      - opal-bus executions get <execution_id>
#   9. Configuration Snapshot Lifecycle
#      - opal-bus config save --out '<file>'
#      - opal-bus config validate --in '<file>'
#      - opal-bus config validate --in '<invalid-file>' (verify '"valid": false')
#      - opal-bus config load --in '<file>'
#   10. Global Options & Correlation Context Headers
#      - opal-bus --json <command>
#      - opal-bus --timeout <seconds> <command>
#      - opal-bus --opal-session-id <id> --opal-transaction-id <id> --opal-causation-id <id> <command>
#   11. Error Handling & Exit Codes
#      - HTTP 404 resource not found -> exit code 1
#      - HTTP 422 payload validation error -> exit code 1
#      - CLI option/syntax errors -> exit code 2
#      - Unreachable service -> exit code 2
#
# RUNNING THE TEST SUITE:
#   bash scripts/test-events.sh
#   ./scripts/test-events.sh
#
# PREREQUISITES:
#   The Python virtual environment must contain `opal-bus` and `opal-bus-svc`.
#   This script activates .venv if not already active. If no running server is
#   detected, an isolated temporary test service instance is automatically
#   started on ephemeral ports with a clean temporary SQLite database, and
#   shut down cleanly on script completion.
# ==============================================================================

set -euo pipefail

# ------------------------------------------------------------------------------
# 1. Virtual Environment Activation
# ------------------------------------------------------------------------------
REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

# Platform detection: Git Bash / MSYS2 / Cygwin report MINGW*/MSYS*/CYGWIN*.
# The only differences that matter below are the venv layout (Scripts/ vs bin/),
# the `python` binary name (python3 doesn't exist on Windows), paths handed to
# native Windows .exe files, and the lack of /bin/echo.
UNAME_S="$(uname -s 2>/dev/null || echo unknown)"
case "${UNAME_S}" in
    MINGW*|MSYS*|CYGWIN*) IS_WINDOWS_BASH=1 ;;
    *)                    IS_WINDOWS_BASH=0 ;;
esac

if [ -z "${VIRTUAL_ENV:-}" ] || ! command -v opal-bus >/dev/null 2>&1; then
    if [ -f "${REPO_ROOT}/.venv/Scripts/activate" ]; then
        # Windows venv layout
        # shellcheck disable=SC1091
        source "${REPO_ROOT}/.venv/Scripts/activate"
    elif [ -f "${REPO_ROOT}/.venv/bin/activate" ]; then
        # Unix venv layout
        # shellcheck disable=SC1091
        source "${REPO_ROOT}/.venv/bin/activate"
    else
        echo "Error: Python virtual environment not found (.venv/{Scripts,bin}/activate)." >&2
        exit 1
    fi
fi

if ! command -v opal-bus >/dev/null 2>&1; then
    echo "Error: 'opal-bus' CLI executable not found in PATH after virtualenv activation." >&2
    exit 1
fi

# `python` exists in every venv on both platforms; `python3` is Unix-only (on
# Windows the name resolves to the Microsoft Store stub). `py` is the last resort.
if command -v python >/dev/null 2>&1; then
    PYTHON=python
elif command -v python3 >/dev/null 2>&1; then
    PYTHON=python3
elif command -v py >/dev/null 2>&1; then
    PYTHON="py -3"
else
    echo "Error: no Python interpreter found." >&2
    exit 1
fi

# native_path converts a bash path for a native .exe argument. On Git Bash,
# cygpath -m gives C:/... which Windows APIs, Python open() and YAML all accept
# (unlike backslash paths, which break when embedded in Python/YAML strings).
if command -v cygpath >/dev/null 2>&1; then
    native_path() { cygpath -m "$1"; }
else
    native_path() { printf '%s' "$1"; }
fi

# /bin/echo does not exist on Windows; use `cmd /c echo` there so that actions
# can still actually execute.
if [ "${IS_WINDOWS_BASH}" -eq 1 ]; then
    ECHO_EXEC="cmd"
    ECHO_ARGS_JSON='"/c", "echo", '
else
    ECHO_EXEC="/bin/echo"
    ECHO_ARGS_JSON=''
fi

# ------------------------------------------------------------------------------
# 2. Test Harness & State Tracking
# ------------------------------------------------------------------------------
PASSED=0
FAILED=0
TOTAL=0

assert_success() {
    local test_name="$1"
    shift
    TOTAL=$((TOTAL + 1))
    echo -n "  [TEST $((TOTAL))] ${test_name} ... "
    local output
    if output="$("$@" 2>&1)"; then
        echo "PASS"
        PASSED=$((PASSED + 1))
        return 0
    else
        echo "FAIL (unexpected exit $?)"
        echo "         Command: $*"
        echo "         Output:  ${output}"
        FAILED=$((FAILED + 1))
        return 1
    fi
}

assert_exit_code() {
    local expected_code="$1"
    local test_name="$2"
    shift 2
    TOTAL=$((TOTAL + 1))
    echo -n "  [TEST $((TOTAL))] ${test_name} ... "
    local output
    set +e
    output="$("$@" 2>&1)"
    local actual_code=$?
    set -e
    if [ "${actual_code}" -eq "${expected_code}" ]; then
        echo "PASS"
        PASSED=$((PASSED + 1))
        return 0
    else
        echo "FAIL (expected exit ${expected_code}, got ${actual_code})"
        echo "         Command: $*"
        echo "         Output:  ${output}"
        FAILED=$((FAILED + 1))
        return 1
    fi
}

assert_contains() {
    local substring="$1"
    local test_name="$2"
    shift 2
    TOTAL=$((TOTAL + 1))
    echo -n "  [TEST $((TOTAL))] ${test_name} ... "
    local output
    set +e
    output="$("$@" 2>&1)"
    local actual_code=$?
    set -e
    if [ "${actual_code}" -eq 0 ] && [[ "${output}" == *"${substring}"* ]]; then
        echo "PASS"
        PASSED=$((PASSED + 1))
        return 0
    else
        echo "FAIL (output did not contain expected text, or exited ${actual_code})"
        echo "         Command:  $*"
        echo "         Expected: ${substring}"
        echo "         Output:   ${output}"
        FAILED=$((FAILED + 1))
        return 1
    fi
}

assert_json() {
    local test_name="$1"
    shift
    TOTAL=$((TOTAL + 1))
    echo -n "  [TEST $((TOTAL))] ${test_name} ... "
    local output
    set +e
    output="$("$@" 2>&1)"
    local actual_code=$?
    set -e
    if [ "${actual_code}" -eq 0 ] && echo "${output}" | ${PYTHON} -m json.tool >/dev/null 2>&1; then
        echo "PASS"
        PASSED=$((PASSED + 1))
        return 0
    else
        echo "FAIL (output was not valid JSON or command exited ${actual_code})"
        echo "         Command: $*"
        echo "         Output:  ${output}"
        FAILED=$((FAILED + 1))
        return 1
    fi
}

# ------------------------------------------------------------------------------
# 3. Isolated Test Server Provisioning
# ------------------------------------------------------------------------------
TEST_TMPDIR="$(mktemp -d /tmp/opal_cli_test_XXXXXX)"
TEST_TMPDIR_NATIVE="$(native_path "${TEST_TMPDIR}")"
SERVER_PID=""

cleanup() {
    local exit_code=$?
    if [ -n "${SERVER_PID}" ]; then
        echo ""
        echo "Shutting down isolated test service (PID: ${SERVER_PID})..."
        kill -TERM "${SERVER_PID}" 2>/dev/null || true
        wait "${SERVER_PID}" 2>/dev/null || true
    fi
    if [ -d "${TEST_TMPDIR}" ]; then
        # On Windows, SQLite/log files can stay locked briefly after kill; don't fail the trap on it
        rm -rf "${TEST_TMPDIR}" 2>/dev/null || true
    fi
    exit "${exit_code}"
}
trap cleanup EXIT INT TERM

echo "=============================================================================="
echo "OPAL Bus CLI Test Suite"
echo "=============================================================================="

# Generate an isolated YAML configuration bound to ephemeral localhost ports
${PYTHON} -c "
import socket, yaml, os

def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]

tmpdir = '${TEST_TMPDIR_NATIVE}'
p_server = free_port()
p_pub = free_port()
p_sub = free_port()
echo_exec, echo_args = ('cmd', ['/c', 'echo']) if os.name == 'nt' else ('/bin/echo', [])

cfg = {
    'version': 1,
    'server': {'host': '127.0.0.1', 'port': p_server},
    'zeromq': {
        'publishers': f'tcp://127.0.0.1:{p_pub}',
        'subscribers': f'tcp://127.0.0.1:{p_sub}',
        'max_event_bytes': 1048576,
        'publisher_queue_size': 1000
    },
    'security': {
        'rest_auth': {'enabled': False}
    },
    'execution': {
        'max_workers': 2,
        'queue_size': 50,
        'default_timeout_seconds': 5,
        'overflow': 'drop_and_log',
        'retry_enabled': False,
        'max_output_bytes': 65536
    },
    'persistence': {
        'database': os.path.join(tmpdir, 'test.db'),
        'event_mode': 'all',
        'execution_history_enabled': True
    },
    'actions': [
        {
            'id': 'bootstrap_action',
            'type': 'shell',
            'enabled': True,
            'mode': 'exec',
            'executable': echo_exec,
            'args': echo_args + ['bootstrap: {{data.msg}}'],
            'stdin': 'none',
            'timeout_seconds': 5
        }
    ],
    'rules': [
        {
            'id': 'bootstrap_rule',
            'enabled': True,
            'topic': 'bootstrap.*',
            'conditions': [],
            'actions': ['bootstrap_action']
        }
    ]
}

with open(os.path.join(tmpdir, 'config.yaml'), 'w') as f:
    yaml.dump(cfg, f)

with open(os.path.join(tmpdir, 'server_port.txt'), 'w') as f:
    f.write(str(p_server))
"

SERVER_PORT="$(cat "${TEST_TMPDIR}/server_port.txt")"
export OPAL_EVENT_API_URL="http://127.0.0.1:${SERVER_PORT}"

echo "Starting isolated test service on port ${SERVER_PORT}..."
# --no-env-file keeps ./.env from overriding the isolated config (OPAL_EVENT_HOST/
# PORT/ZMQ_*/DATABASE would otherwise steal the service from the ephemeral ports).
env -u OPAL_EVENT_CONFIG -u OPAL_EVENT_HOST -u OPAL_EVENT_PORT \
    -u OPAL_EVENT_ZMQ_PUBLISHERS -u OPAL_EVENT_ZMQ_SUBSCRIBERS -u OPAL_EVENT_DATABASE \
    opal-bus-svc --no-env-file --config "$(native_path "${TEST_TMPDIR}/config.yaml")" --log-level error &
SERVER_PID=$!

READY=0
for _ in {1..40}; do
    if opal-bus service health --ready >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 0.1
done

if [ "${READY}" -ne 1 ]; then
    echo "Error: Timed out waiting for test server to respond on ${OPAL_EVENT_API_URL}." >&2
    exit 1
fi
echo "Service ready (PID: ${SERVER_PID}, Base URL: ${OPAL_EVENT_API_URL})"
echo ""

# ------------------------------------------------------------------------------
# 4. CLI Test Suite Execution
# ------------------------------------------------------------------------------

echo "--- 1. CLI Discovery & Help Commands ---"
assert_contains "event bus, rules, and action execution" "Top-level help" opal-bus --help
assert_contains "Manage rules that match events to actions" "Rules subcommand help" opal-bus rules --help
assert_contains "Manage registered actions" "Actions subcommand help" opal-bus actions --help
assert_contains "Inspect action execution history" "Executions subcommand help" opal-bus executions --help
assert_contains "Portable, live-adjustable service settings" "Config subcommand help" opal-bus config --help
assert_contains "Stored events" "Event subcommand help" opal-bus event --help

echo ""
echo "--- 2. Service Health, Readiness & Diagnostics ---"
assert_contains "status" "Health summary check" opal-bus service health
assert_contains "ok" "Liveness probe (service health --live)" opal-bus service health --live
assert_contains "ok" "Readiness probe (service health --ready)" opal-bus service health --ready
assert_contains "observed_events" "Stats summary" opal-bus service health
assert_json "Health formatted as JSON" opal-bus --json service health
assert_contains "publish" "Command tree renders (ASCII)" opal-bus tree --ascii

echo ""
echo "--- 3. Portable Settings Management ---"
assert_contains "max_event_bytes" "List portable settings" opal-bus config setting list
assert_json "List portable settings as JSON" opal-bus --json config setting list
assert_success "Set portable setting (zeromq.max_event_bytes)" opal-bus config setting set --name zeromq.max_event_bytes --value 524288
assert_contains "524288" "Verify updated setting" opal-bus config setting show --name zeromq.max_event_bytes

echo ""
echo "--- 4. Action Management Lifecycle ---"
assert_contains "bootstrap_action" "List registered actions" opal-bus actions list
assert_json "List actions as JSON" opal-bus --json actions list

ACTION_PAYLOAD='{
  "id": "cli_shell_action",
  "type": "shell",
  "enabled": true,
  "mode": "exec",
  "executable": "'"${ECHO_EXEC}"'",
  "args": ['"${ECHO_ARGS_JSON}"'"{{data.msg}}"],
  "stdin": "none",
  "timeout_seconds": 5
}'
assert_success "Create action with --json" opal-bus actions create --json "${ACTION_PAYLOAD}"
assert_contains "cli_shell_action" "Get action by ID" opal-bus actions get cli_shell_action

# Create action using --file
FILE_ACTION_PATH="${TEST_TMPDIR}/file_action.json"
cat <<EOF > "${FILE_ACTION_PATH}"
{
  "id": "cli_file_action",
  "type": "shell",
  "enabled": true,
  "mode": "exec",
  "executable": "${ECHO_EXEC}",
  "args": [${ECHO_ARGS_JSON}"hello file"],
  "stdin": "none",
  "timeout_seconds": 5
}
EOF
assert_success "Create action with --file" opal-bus actions create --file "$(native_path "${FILE_ACTION_PATH}")"
assert_contains "cli_file_action" "Get file-created action" opal-bus actions get cli_file_action

assert_success "Update action (disable)" opal-bus actions update cli_shell_action --json '{"enabled": false}'
assert_contains "no" "Verify action disabled" opal-bus actions get cli_shell_action
assert_success "Update action (re-enable)" opal-bus actions update cli_shell_action --json '{"enabled": true}'

assert_success "Execute action manually" opal-bus actions execute cli_shell_action --event-json '{"topic": "cli.manual", "data": {"msg": "exec_test"}}'
assert_success "Delete standalone action" opal-bus actions delete cli_file_action

echo ""
echo "--- 5. Rule Management Lifecycle ---"
assert_contains "bootstrap_rule" "List rules" opal-bus rules list
assert_json "List rules as JSON" opal-bus --json rules list

RULE_PAYLOAD='{
  "id": "cli_test_rule",
  "enabled": true,
  "topic": "cli.test.*",
  "conditions": [
    {
      "path": "data.trigger",
      "operator": "eq",
      "value": "now"
    }
  ],
  "actions": [
    "cli_shell_action"
  ]
}'
assert_success "Create rule with --json" opal-bus rules create --json "${RULE_PAYLOAD}"
assert_contains "cli_test_rule" "Get rule by ID" opal-bus rules get cli_test_rule

# Create rule using --file
FILE_RULE_PATH="${TEST_TMPDIR}/file_rule.json"
cat <<'EOF' > "${FILE_RULE_PATH}"
{
  "id": "cli_file_rule",
  "enabled": true,
  "topic": "cli.temp.*",
  "conditions": [],
  "actions": ["cli_shell_action"]
}
EOF
assert_success "Create rule with --file" opal-bus rules create --file "$(native_path "${FILE_RULE_PATH}")"
assert_contains "cli_file_rule" "Get file-created rule" opal-bus rules get cli_file_rule

assert_contains '"matched": true' "Test rule with matching event" opal-bus rules test cli_test_rule --event-json '{"topic": "cli.test.run", "data": {"trigger": "now"}}'
assert_contains '"matched": false' "Test rule with non-matching event" opal-bus rules test cli_test_rule --event-json '{"topic": "cli.test.run", "data": {"trigger": "later"}}'

assert_success "Update rule (disable)" opal-bus rules update cli_test_rule --json '{"enabled": false}'
assert_contains "no" "Verify rule disabled" opal-bus rules get cli_test_rule
assert_success "Update rule (re-enable)" opal-bus rules update cli_test_rule --json '{"enabled": true}'
assert_success "Delete standalone rule" opal-bus rules delete cli_file_rule

echo ""
echo "--- 6. Action-Rule Dependency Enforcement ---"
# Deleting an action currently referenced by an active rule must fail with HTTP 409 conflict (exit code 1)
assert_exit_code 1 "Reject action deletion when referenced by rule (409 Conflict)" opal-bus actions delete cli_shell_action

echo ""
echo "--- 7. Event Bus Publishing & Inspection ---"
CUSTOM_EVENT_ID="123e4567-e89b-42d3-a456-426614174000"
assert_success "Publish event" opal-bus event publish cli.test.event --data-json '{"trigger": "now", "msg": "hello from publish"}'
assert_success "Publish event with custom ID, source, timestamp" opal-bus event publish cli.custom.event --data-json '{"foo": "bar"}' --id "${CUSTOM_EVENT_ID}" --source "cli-suite" --timestamp "2026-10-24T20:00:00Z"
assert_exit_code 1 "Reject publish with non-UUID --id (422)" opal-bus event publish cli.custom.event --data-json '{"foo": "bar"}' --id "not-a-uuid"

# Wait briefly for persistence
sleep 0.4

assert_contains "${CUSTOM_EVENT_ID}" "List events" opal-bus event list
assert_json "List events as JSON" opal-bus --json event list
assert_contains "${CUSTOM_EVENT_ID}" "List events filtered by topic" opal-bus event list --topic cli.custom.event
assert_contains "${CUSTOM_EVENT_ID}" "List events filtered by source" opal-bus event list --source cli-suite
assert_success "List events with limit" opal-bus event list --limit 1
assert_contains "${CUSTOM_EVENT_ID}" "Get event by ID" opal-bus event get "${CUSTOM_EVENT_ID}"
assert_contains "cli." "List observed topics" opal-bus event topics
assert_success "Delete event by ID" opal-bus event remove "${CUSTOM_EVENT_ID}"
assert_exit_code 1 "Get deleted event returns 404" opal-bus event get "${CUSTOM_EVENT_ID}"
assert_success "Clear all events" opal-bus event clear

echo ""
echo "--- 8. Action Execution History ---"
assert_success "List action executions" opal-bus executions list
assert_json "List executions as JSON" opal-bus --json executions list
assert_success "List executions filtered by status" opal-bus executions list --status succeeded
assert_success "List executions filtered by action ID" opal-bus executions list --action-id cli_shell_action

# Fetch execution ID from JSON list
EXECUTION_ID="$(opal-bus --json executions list | ${PYTHON} -c "import sys, json; data = json.load(sys.stdin); print(data[0]['id'] if data else '')")"
if [ -n "${EXECUTION_ID}" ]; then
    assert_contains "${EXECUTION_ID}" "Get execution details by ID" opal-bus executions get "${EXECUTION_ID}"
else
    echo "  [SKIP] Executions list empty; skipping executions get"
fi

echo ""
echo "--- 9. Configuration Snapshot Lifecycle ---"
SNAPSHOT_FILE="${TEST_TMPDIR}/snapshot.json"
assert_success "Save configuration snapshot to file" opal-bus config save --out "$(native_path "${SNAPSHOT_FILE}")"

assert_contains '"valid": true' "Validate saved snapshot file" opal-bus config validate --in "$(native_path "${SNAPSHOT_FILE}")"

INVALID_SNAPSHOT="${TEST_TMPDIR}/invalid_snapshot.json"
cat <<'EOF' > "${INVALID_SNAPSHOT}"
{"snapshot": {"invalid": true}}
EOF
assert_contains '"valid": false' "Reject invalid snapshot" opal-bus config validate --in "$(native_path "${INVALID_SNAPSHOT}")"

# Wrap the saved snapshot in the load envelope {"snapshot": ...}
LOAD_FILE="${TEST_TMPDIR}/load_snapshot.json"
"${PYTHON}" - "${SNAPSHOT_FILE}" "${LOAD_FILE}" <<'PY'
import json, sys
snap = json.load(open(sys.argv[1]))
json.dump({"snapshot": snap}, open(sys.argv[2], "w"))
PY
assert_success "Load configuration snapshot from file" opal-bus config load --in "$(native_path "${LOAD_FILE}")"

echo ""
echo "--- 10. Rule and Action Cleanup ---"
assert_success "Delete rule" opal-bus rules delete cli_test_rule
assert_success "Delete action after rule removal" opal-bus actions delete cli_shell_action

echo ""
echo "--- 11. Global Options & Correlation Context Headers ---"
assert_json "Global --json flag output" opal-bus --json service health
assert_success "Global --timeout option" opal-bus --timeout 15.0 service health
assert_success "Global correlation headers (session, transaction, causation)" opal-bus --opal-session-id "sess-123" --opal-transaction-id "tx-456" --opal-causation-id "cause-789" service health

echo ""
echo "--- 12. Error Handling & Exit Codes ---"
assert_exit_code 1 "HTTP 404 for nonexistent event" opal-bus event get nonexistent-event-id-999
assert_exit_code 1 "HTTP 404 for nonexistent rule" opal-bus rules get nonexistent-rule-id-999
assert_exit_code 1 "HTTP 404 for nonexistent action" opal-bus actions get nonexistent-action-id-999
assert_exit_code 1 "HTTP 422 for malformed rule payload" opal-bus rules create --json '{"id": "bad", "actions": "not-a-list"}'
assert_exit_code 2 "Exit 2 for invalid CLI option" opal-bus --invalid-flag-xyz
assert_exit_code 2 "Exit 2 for unknown subcommand" opal-bus nonexistent-subcommand-xyz
assert_exit_code 2 "Exit 2 when API service is unreachable" opal-bus --api-url "http://127.0.0.1:1" --timeout 0.1 service health

# ------------------------------------------------------------------------------
# 5. Summary and Results
# ------------------------------------------------------------------------------
echo ""
echo "=============================================================================="
echo "TEST SUMMARY: ${PASSED}/${TOTAL} passed, ${FAILED} failed"
echo "=============================================================================="

if [ "${FAILED}" -eq 0 ]; then
    echo "All OPAL Bus CLI capability tests passed successfully."
    exit 0
else
    echo "Some tests failed. Review the output above."
    exit 1
fi
