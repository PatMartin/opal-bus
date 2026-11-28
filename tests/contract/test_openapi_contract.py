"""Contract tests: the OpenAPI document is authoritative. Every path/method/operationId must be
implemented by the REST app and exposed by the CLI client, with no drift in either direction."""

from __future__ import annotations

import functools
import json
from pathlib import Path

import yaml

from opal_event.cli.client import OPERATIONS as CLI_OPERATIONS

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "openapi" / "opal_bus_v0.6.0.yaml"
SPA_MANIFEST_PATH = Path(__file__).resolve().parents[2] / "spa" / "src" / "api.operations.json"

# Contract operations declared but not yet wired into the REST app — empty; full parity
# is enforced in both directions.
PENDING_OPS: frozenset[str] = frozenset()


@functools.lru_cache(maxsize=1)
def load_contract_operations() -> dict[str, tuple[str, str]]:
    """operationId -> (method, path) for the whole contract. opal_bus_v0.6.0.yaml declares
    shared endpoints as path-level ``$ref`` into ``shared/opal_kernel.yaml``'s
    ``components/pathItems`` — resolve those references so shared ops get the same parity
    checks as service-local ones."""
    spec = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    kernel = yaml.safe_load((CONTRACT_PATH.parent / "shared" / "opal_kernel.yaml").read_text(encoding="utf-8"))
    path_items = kernel.get("components", {}).get("pathItems", {})
    operations: dict[str, tuple[str, str]] = {}
    for path, methods in spec["paths"].items():
        if "$ref" in methods:  # pathItem reference into the kernel
            ref = methods["$ref"]
            assert ref.startswith("./shared/opal_kernel.yaml#/components/pathItems/"), f"unexpected ref {ref}"
            methods = path_items[ref.rsplit("/", 1)[1]]
        for method, operation in methods.items():
            if method not in ("get", "post", "put", "patch", "delete"):
                continue
            operations[operation["operationId"]] = (method.upper(), path)
    return operations


def load_spa_manifest() -> dict[str, dict[str, str]]:
    """The SPA's operationId -> {method, path, client} manifest (spa/src/api.operations.json).
    api.ts builds every request from this file and the `satisfies` clause in api.ts makes tsc
    fail if a named client function is missing, so checking the manifest against the contract
    here verifies real client behavior rather than source text."""
    return json.loads(SPA_MANIFEST_PATH.read_text(encoding="utf-8"))


class TestContractCoverage:
    def test_contract_loads_operations_without_hardcoded_count(self):
        operations = load_contract_operations()
        assert operations, "Contract must define operations"

    def _kernel(self) -> dict:
        return yaml.safe_load((CONTRACT_PATH.parent / "shared" / "opal_kernel.yaml").read_text(encoding="utf-8"))

    def test_v060_module_identity_declarations(self):
        """v0.6.0: document identity, snapshot module and profile compartment
        all declare the opal-bus identity."""
        spec = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
        assert spec["info"]["title"] == "Opal Bus API"
        assert spec["info"]["version"] == "0.6.0"
        assert spec["x-opal-snapshot"]["module"] == "opal-bus"
        assert spec["x-opal-profile-namespace"]["compartment"] == "opal-bus"
        assert spec["x-opal-snapshot"]["resources"] == ["profiles", "rules", "actions"]

    def test_v060_health_and_persona_surface_retired(self):
        """Kernel 0.6.0 removes the health probes and the structured persona registry:
        no health pathItems/schemas, no persona pathItems, and OpalPersona is a bare
        string (the retired CRUD contract is documented by x-opal-persona v2.0)."""
        kernel = self._kernel()
        path_items = kernel["components"]["pathItems"]
        schemas = kernel["components"]["schemas"]
        assert not any("health" in name for name in path_items), "health pathItems remain in kernel"
        assert "persona_item" not in path_items and "personas_collection" not in path_items
        for gone in ("OpalHealthReport", "OpalHealthProbe", "OpalPersonaRead", "OpalPersonaCreate", "OpalPersonaUpdate"):
            assert gone not in schemas, f"{gone} still declared in kernel"
        persona = schemas["OpalPersona"]
        assert persona["type"] == "string", "OpalPersona is a bare string schema in 0.6.0"
        assert kernel["x-opal-persona"]["version"] == "2.0"

        spec = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
        for path in spec["paths"]:
            assert "/health" not in path and "/persona" not in path, f"retired path {path}"

    def test_kernel_cli_bindings_retired(self):
        """The kernel carries no x-opal-cli binding table; neither the format extension
        nor any per-operation binding may remain."""
        kernel = self._kernel()
        assert "x-opal-cli-format" not in kernel

        def walk(node):
            if isinstance(node, dict):
                assert "x-opal-cli" not in node
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(kernel)

    def test_cli_and_contract_operations_match_in_both_directions(self):
        operations = load_contract_operations()
        missing_in_cli = set(operations) - set(CLI_OPERATIONS)
        assert not missing_in_cli, f"CLI is missing operations: {missing_in_cli}"

        missing_in_contract = set(CLI_OPERATIONS) - set(operations)
        assert not missing_in_contract, f"Contract is missing CLI operations: {missing_in_contract}"

    def test_cli_operations_match_contract_method_and_path(self):
        operations = load_contract_operations()
        for op_id, (method, path) in operations.items():
            cli_method, cli_path = CLI_OPERATIONS[op_id]
            assert cli_method == method, f"{op_id}: method mismatch"
            assert cli_path == path, f"{op_id}: path mismatch"

    def test_app_and_contract_operations_match_in_both_directions(self, app_client):
        operations = load_contract_operations()
        contract_paths = set(operations.values())

        openapi = app_client.get("/openapi.json").json()
        app_paths = {
            (method.upper(), path)
            for path, methods in openapi["paths"].items()
            for method in methods
            if method in ("get", "post", "put", "patch", "delete")
        }

        pending_paths = {operations[op] for op in PENDING_OPS}
        missing_in_app = contract_paths - app_paths - pending_paths
        assert not missing_in_app, f"Contract operations missing in app: {missing_in_app}"

        missing_in_contract = app_paths - contract_paths
        assert not missing_in_contract, f"App public operations missing in contract: {missing_in_contract}"

        # No pending op may be silently implemented without removing it from the allowance.
        assert not pending_paths & app_paths, f"Implemented ops still listed in PENDING_OPS: {pending_paths & app_paths}"

    def test_spa_and_contract_operations_match_in_both_directions(self):
        operations = load_contract_operations()
        manifest = load_spa_manifest()
        missing_in_spa = set(operations) - set(manifest)
        assert not missing_in_spa, f"SPA client manifest is missing operations: {missing_in_spa}"
        missing_in_contract = set(manifest) - set(operations)
        assert not missing_in_contract, f"SPA manifest has non-contract operations: {missing_in_contract}"

    def test_spa_operations_match_contract_method_and_path(self):
        operations = load_contract_operations()
        manifest = load_spa_manifest()
        for op_id, (method, path) in operations.items():
            entry = manifest[op_id]
            assert entry["method"] == method, f"{op_id}: SPA method mismatch ({entry['method']} != {method})"
            assert entry["path"] == path, f"{op_id}: SPA path mismatch ({entry['path']} != {path})"

    def test_spa_manifest_entries_map_to_client_functions(self):
        manifest = load_spa_manifest()
        clients = [entry.get("client") for entry in manifest.values()]
        assert all(clients), "every manifest entry must name a client function"
        assert len(clients) == len(set(clients)), f"duplicate client names in manifest: {clients}"

    def test_event_deletion_operations_documented_in_contract(self):
        spec = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))

        clear_op = spec["paths"]["/api/v1/event/"]["delete"]
        assert clear_op["operationId"] == "clear_events"
        assert "204" in clear_op["responses"]
        assert "401" in clear_op["responses"]
        assert "403" in clear_op["responses"]

        delete_single_op = spec["paths"]["/api/v1/event/{event_id}"]["delete"]
        assert delete_single_op["operationId"] == "remove_event"
        assert "204" in delete_single_op["responses"]
        assert "401" in delete_single_op["responses"]
        assert "403" in delete_single_op["responses"]
        assert "404" in delete_single_op["responses"]


class TestSelfDescribingActions:
    """v1.4.1's optional self-description fields carried forward into v0.1.0: every action
    type declares description/input_schema/keywords/suggested_prompts as optional."""

    def _spec(self) -> dict:
        return yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))

    def test_all_action_types_have_four_optional_fields(self) -> None:
        spec = self._spec()
        for action_type in ("ShellAction", "HttpAction", "PythonAction"):
            schema = spec["components"]["schemas"][action_type]
            props, required = schema["properties"], schema.get("required", [])
            for field in ("description", "input_schema", "keywords", "suggested_prompts"):
                assert field in props, f"{action_type} missing {field}"
                assert field not in required, f"{action_type}.{field} must be optional"
            assert props["keywords"]["uniqueItems"] is True
            assert props["keywords"]["maxItems"] == 16
            assert props["suggested_prompts"]["maxItems"] == 8

    def test_v060_paths_and_retired_resources(self) -> None:
        """v0.6.0: the full current path set plus every retired surface — pre-0.5.0
        removals (info/stats/backup/plural collections) and the 0.6.0 removals
        (health probes, persona CRUD, the pre-remount /api/v1/setting/* paths)."""
        spec = self._spec()
        for path in (
            "/api/v1/event/",
            "/api/v1/topic/",
            "/api/v1/rule/",
            "/api/v1/action/",
            "/api/v1/execution/",
            "/api/v1/config/setting/",
            "/api/v1/config/setting/{key}",
            "/api/v1/profile/",
            "/api/v1/profile/{profile_id}",
            "/api/v1/profile/{profile_id}/activate",
            "/api/v1/config/save",
            "/api/v1/config/load",
            "/api/v1/config/validate",
            "/api/v1/service/start",
            "/api/v1/service/stop",
            "/api/v1/service/log",
        ):
            assert path in spec["paths"], f"missing path {path}"
        for retired in (
            "/api/v1/info/",
            "/api/v1/info/ping",
            "/api/v1/stats/",
            "/api/v1/setting/",
            "/api/v1/setting/{key}",
            "/api/v1/health/",
            "/api/v1/health/live",
            "/api/v1/health/ready",
            "/api/v1/persona/",
            "/api/v1/persona/{persona_id}",
            "/api/v1/persona/{persona_id}/validate",
            "/api/v1/backup/list",
            "/api/v1/backup/create",
            "/api/v1/backup/download/{filename}",
            "/api/v1/backup/restore/{filename}",
            "/api/v1/backup/{filename}",
            "/api/v1/backup/export",
            "/api/v1/backup/import",
            "/api/v1/backup/validate",
            "/api/v1/events/",
            "/api/v1/topics/",
            "/api/v1/rules/",
            "/api/v1/actions/",
            "/api/v1/executions/",
            "/api/v1/settings/",
        ):
            assert retired not in spec["paths"], f"retired path still present: {retired}"
