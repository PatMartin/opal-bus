# Profile Migration

How `opal-bus` participates in the OPAL suite's namespaced profile model, and how
earlier profile shapes map onto the current kernel v0.5.0 schema.

## Compartment model (kernel v0.5.0)

Profiles are shared, version-controllable presets of portable settings. A profile
record carries three compartment objects:

| Compartment | Schema | Semantics |
|---|---|---|
| `shared` | `OpalProfileShared` | Closed empty object. Fields land here only after two or more module contracts accept them with identical name, type and meaning. Until a promotion is recorded below, any member is rejected with `422`. |
| `modules["opal-bus"]` | `OpalBusProfileNamespace` | This module's own compartment. Closed empty schema: it reserves the namespace for future fields; any member is rejected with `422`. |
| `modules["<other>"]` | per-module | Foreign modules' compartments. `opal-bus` preserves them **verbatim** — it never interprets, rewrites or drops them — but rejects `PATCH` writes targeted at them with `422`. |

`modules["opal-bus"]` is the only compartment this service writes. The CLI's
`profile add/update --module FILE` reads a compartment document and stores it under
that key.

## Migration map

| Old shape | Kernel v0.5.0 destination | Notes |
|---|---|---|
| `opal_event` v0.1.0 `modules["opal-event"]` compartment | `modules["opal-bus"]` | Stored records keep the old key verbatim (foreign namespace, preserved on read); new writes go to `opal-bus`. The old key's contents are never auto-migrated — copy them into a `modules["opal-bus"]` document yourself if a future schema adds fields. |
| v2 flat profile union | `shared` + `modules` compartments (v3.0.0) | Replaced by the namespaced model; the runtime persists records as received and returns them intact. |
| `settings` map on profile create | `--shared FILE` / `--module FILE` compartment files | A preset of portable settings for this module belongs in `modules["opal-bus"]`; suite-wide promoted fields belong in `shared`. |

## Runtime persistence obligations

- Reads return stored compartments verbatim, including foreign namespaces such as
  `modules["opal-event"]`.
- `POST /api/v1/profile/` and `PATCH /api/v1/profile/{id}` enforce the closed
  `opal-bus` compartment schema and reject writes to foreign namespaces (`422`).
- `POST /api/v1/profile/{id}/activate` applies the active profile atomically and
  clears `is_active` on all others; at most one profile is active locally.

## Promotion record

No fields are currently promoted to `shared`. When a promotion happens it will be
recorded here with: field name, JSON type, units, accepted values, consuming
modules, and the compartment mapping each module uses.
