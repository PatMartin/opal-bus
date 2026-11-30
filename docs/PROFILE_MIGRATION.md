# Profile Migration

How `opal-bus` participates in the OPAL suite's namespaced profile model, and how
earlier profile shapes map onto the current kernel v0.6.0 schema.

## Compartment model (kernel v0.6.0)

Profiles are namespaced, version-controllable records. The current Bus and
shared compartments have no settings. To tune the service, use
[`opal bus config setting`](CLI.md#11-config-setting-portable-service-settings);
to move portable configuration, use a configuration snapshot. A profile
record can carry these compartments:

| Compartment | Schema | Semantics |
|---|---|---|
| `shared` | `OpalProfileShared` | Closed empty object. Fields land here only after two or more module contracts accept them with identical name, type and meaning. Until a promotion is recorded below, any member is rejected with `422`. |
| `modules["opal-bus"]` | `OpalBusProfileNamespace` | This module's own compartment. Closed empty schema: it reserves the namespace for future fields; any member is rejected with `422`. |
| `modules["<other>"]` | per-module | Foreign modules' compartments. They can be carried on create and in portable snapshots; Bus preserves them on read but rejects `PATCH` edits to them with `422`. |

`modules["opal-bus"]` is the only module compartment this service lets clients
edit. The CLI's `profile add/update --module FILE` reads a YAML or JSON
compartment document and places it under that key. Today both `--module` and
`--shared` accept empty objects for their respective compartments.

## Migration map

| Old shape | Kernel v0.6.0 destination | Notes |
|---|---|---|
| `opal_event` v0.1.0 `modules["opal-event"]` compartment | `modules["opal-bus"]` | Stored records keep the old key verbatim (foreign namespace, preserved on read); new writes go to `opal-bus`. The old key's contents are never auto-migrated — copy them into a `modules["opal-bus"]` document yourself if a future schema adds fields. |
| v2 flat profile union | `shared` + `modules` compartments (v3.0.0) | Replaced by the namespaced model; the runtime persists records as received and returns them intact. |
| Legacy `settings` map on a stored profile | None | The legacy map is dropped on read and integer IDs are converted to strings. Move any values you still need to service settings manually; neither current Bus profile compartment accepts them. |

## Runtime persistence obligations

- Reads return stored compartments verbatim, including foreign namespaces such as
  `modules["opal-event"]`.
- `POST /api/v1/profile/` and `PATCH /api/v1/profile/{profile_id}` enforce the
  closed local and shared schemas. Only `PATCH` rejects foreign module entries.
- `POST /api/v1/profile/{profile_id}/activate` sets the active flag and clears it
  on all other profiles atomically. It does not change execution or persistence settings.
- Profile writes require the current revision in `If-Match`. The CLI fetches
  it automatically unless you pass `--if-match`.

## Promotion record

No fields are currently promoted to `shared`. When a promotion happens it will be
recorded here with: field name, JSON type, units, accepted values, consuming
modules, and the compartment mapping each module uses.
