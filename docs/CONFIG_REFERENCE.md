# Job config reference — what to provide

> **New to the framework?** Start with [ONBOARDING.md](ONBOARDING.md) — it explains
> what this is, prerequisites, the end-to-end workflow, and has an annotated
> kitchen-sink sample (§4). Copy-me starting files: [`metadata/jobs/samples/`](../metadata/jobs/samples).

Four ways to define a job. Use the first that fits:

| Form | File | Best for |
|------|------|----------|
| **Preset JSON** | `metadata/jobs/<Job>.json` | Most jobs — 3–6 fields + a pattern (generated) |
| **CSV registry** | one row in `metadata/jobs_registry.csv` | Many simple jobs at once (Excel) |
| **Template JSON** | `metadata/jobs/<Job>.json` with `"template"` | Reuse a **certified golden job** (TCK/S3), swap only connection/query/output |
| **Full JSON** | `metadata/jobs/<Job>.json` | Total control (every component + setting) |

**Generate vs template:** a config with `"preset"`/`components` is *generated* from
the catalog + scaffold wrapper. A config with `"template"` *reuses a real job*
(`metadata/templates/<name>.item`) and substitutes only the variable bits — best
for certified or TCK/S3 patterns where you want the exact, proven job. List them:
`talend-templates` (or `py scripts\template_mode.py`).

```json
{ "job": "Load_Orders_Prod", "template": "db_jdbc_to_file",
  "from": { "connection": "mysql_prod", "table": "orders" },
  "to":   { "path": "context.outDir+\"/orders.csv\"" } }
```
The resolver swaps connection/query/target-path/identity, re-IDs internals (no
collision), and keeps the template's schema + mapping verbatim — so the new query
must return the template's columns. For varying schemas, use a preset instead.

`*` = required. Everything else is optional with the default shown.
Ask any preset what it needs: `py scripts\presets.py <preset>`.

---

## 1. Preset JSON

```json
{
  "job": "Load_Orders",            // * job name (also the file name)
  "preset": "db_to_file",          // * one of the 6 presets below
  "enabled": true,                 // default true (gate with --enabled-only)
  "from": { ... },                 // source — fields depend on preset
  "to":   { ... },                 // target — fields depend on preset
  "options": { ... }               // optional: reconcile/runtime/watermark/s3 + flags
}
```

Top-level optional keys: `version` (default `"0.1"`), `repository_path`
(default `"demo"`), `success_flow` (default `true`), `error_tracing`
(default `true`), `multi_thread` (default `false` — Job > Extra "Multi thread
execution"), `parallelize_unit_size` (default `25000`). In preset form put
`multi_thread`/`parallelize_unit_size` inside `options`.

### The 6 presets and their `from`/`to` fields

**file_to_file** — delimited file → delimited file
| side | field | default |
|------|-------|---------|
| from | `path` | `context.inDir+"/in.csv"` |
| from | `delimiter` | `","` |
| from | `header` | `1` |
| to | `path` | `context.outDir+"/out.csv"` |
| to | `delimiter` | `","` |

**db_to_file** — DB table (schema auto-fetched) → delimited file
| side | field | default |
|------|-------|---------|
| from | `connection` * | — (name in `db_connections.json`) |
| from | `table` * | — |
| from | `query_mode` | `AUTO` (`AUTO`/`TABLE`/`CUSTOM`) |
| from | `custom_sql` | — (required if `query_mode=CUSTOM`) |
| to | `path` | `context.outDir+"/<table>.csv"` |

**db_to_db** — DB table → DB table (schema from source)
| side | field | default |
|------|-------|---------|
| from | `connection` * / `table` * | — |
| from | `query_mode` / `custom_sql` | `AUTO` |
| to | `connection` * / `table` * | — |
| to | `data_action` | `INSERT` (`INSERT`/`UPDATE`/`INSERT_OR_UPDATE`/`DELETE`) |
| to | `table_action` | *(none)* (`NONE`/`CREATE`/`DROP_CREATE`/`CLEAR`) |

**file_to_db** — delimited file → DB table
| side | field | default |
|------|-------|---------|
| from | `path` / `delimiter` / `header` | as file_to_file |
| to | `connection` * / `table` * | — |
| to | `data_action` / `table_action` | `INSERT` / *(none)* |

**db_to_parquet_s3** — DB table → Parquet staging → S3
| side | field | default |
|------|-------|---------|
| from | `connection` * / `table` * | — |
| from | `query_mode` / `custom_sql` | `AUTO` |
| to | `bucket` * / `prefix` * | — |
| to | `region` | `us-east-1` |
| to | `auth` | `iam` (`iam`/`profile`) |
| to | `compression` | `SNAPPY` |

**file_to_parquet_s3** — any file (dynamic schema) → Parquet → S3
| side | field | default |
|------|-------|---------|
| from | `path` / `delimiter` / `header` | as file_to_file |
| to | `bucket` * / `prefix` * | — |
| to | `region` / `auth` / `compression` | `us-east-1` / `iam` / `SNAPPY` |

> DB connection settings (host/port/user/pass) are NOT in the job — they come
> from `db_connections.json` as `${ENV}` secrets and per-connection context vars.
> SQLite just uses `context.SQLiteDBPath`.

### The `options` block (all optional)

```json
"options": {
  "reconcile": { "enabled": true, "max_rejects": 0, "exit_code": 1 },
  "runtime":   { "commitEvery": 5000, "batchSize": 1000, "rowLimit": 0,
                 "threads": 4, "jvm_xmx": "2g", "jvm_xms": "512m", "logLevel": "INFO" },
  "delta_type": "watermark",
  "watermark": { "column": "LastModified", "param": "lastWatermark",
                 "store": "file", "file": "context.controlDir+\"/wm.txt\"",
                 "pattern": "yyyy-MM-dd HH:mm:ss", "default": "1900-01-01 00:00:00" },
  "s3": { "bucket": "my-lake", "prefix": "raw/orders", "region": "us-east-1", "auth": "iam" }
}
```

| block | field | default | effect |
|-------|-------|---------|--------|
| reconcile | `enabled` | `false` | adds a tDie gate (non-zero exit when rejects exceed threshold) |
| reconcile | `max_rejects` | `0` | tolerated rejects before failing |
| reconcile | `exit_code` | `1` | exit code on failure (for Autosys/TAC) |
| runtime | `commitEvery` | unset | DB output `COMMIT_EVERY` (only on components that support it) |
| runtime | `batchSize` | unset | DB output `BATCH_SIZE` (+ enables batch) |
| runtime | `rowLimit` | `0` = unlimited | source `LIMIT` |
| runtime | `threads`/`jvm_xmx`/`jvm_xms`/`logLevel` | `2g`/`512m`/`INFO` | run-script defaults (override via env at run time) |
| watermark | (with `delta_type:"watermark"`) | — | incremental load by timestamp; reads/writes the watermark |
| s3 | `bucket`/`prefix` | — | `aws s3 cp` upload from End_Stats (presets set this for you) |

Runtime knobs only attach to components that actually expose the parameter, and
every one is a context var — so it's a generation-time default, overridable at
run time (`--context_param`, `context.properties`, or env via the run script).

---

## 2. CSV registry (one row per job)

`metadata/jobs_registry.csv` — edit in Excel, then:
`py scripts\jobs_registry.py compile` → writes the per-job JSON above.

| column | maps to | default / notes |
|--------|---------|------|
| `job` * | job name | — |
| `preset` * | preset | one of the 6 |
| `enabled` | `enabled` | blank = enabled; `n` parks it |
| `from_connection` | from.connection | DB presets |
| `from_table` | from.table | DB presets |
| `from_path` | from.path | file presets |
| `from_query_mode` | from.query_mode | `AUTO` |
| `from_custom_sql` | from.custom_sql | for `CUSTOM` |
| `from_delimiter` / `from_header` | from.delimiter / .header | `","` / `1` |
| `to_connection` / `to_table` | to.connection / .table | DB targets |
| `to_path` | to.path | file targets |
| `to_bucket` / `to_prefix` / `to_region` | to.bucket / .prefix / .region | S3 targets |
| `to_data_action` / `to_table_action` | to.data_action / .table_action | `INSERT` / none |
| `reconcile` | options.reconcile.enabled | `y`/`n` |
| `max_rejects` | reconcile.max_rejects | `0` |
| `commit_every` / `batch_size` / `row_limit` | runtime.* | unset |

Leave a cell blank to omit it (the default applies). Anything the CSV can't
express (watermark, custom S3 auth, full components) goes in a per-job JSON.

---

## 3. Full JSON (advanced — every component & setting)

```json
{
  "job_name": "Load_Clients",          // * (note: job_name, not job)
  "version": "0.1",
  "repository_path": "demo",
  "components": [
    { "type": "tMysqlInput", "role": "SOURCE", "name": "tMysqlInput_1",
      "schema_from_db": { "connection": "mysql", "table": "clients", "source": "auto" },
      "query_mode": "AUTO" },
    { "type": "tFileOutputDelimited", "role": "TARGET", "name": "tFileOutputDelimited_1",
      "settings": { "FILENAME": "context.outDir+\"/clients.csv\"", "INCLUDEHEADER": "true" } }
  ]
}
```

- `role`: `SOURCE` / `TARGET` / `LOOKUP` / `TRANSFORM` (tMap).
- `schema_from_db: {connection, table, source}` (`source`: `auto`/`live`/`repo`)
  or `infer_schema_from: "<file>"`, or an explicit `schema: [columns]`.
- `settings`: real component parameters (see
  `py scripts\describe_component.py <tComponent>`).
- `options`-block keys (reconcile/runtime/s3/watermark/success_flow/error_tracing)
  also apply at the top level here.

See `docs/RUNBOOK.md` for the build/deploy commands and `GENERIC_FRAMEWORK_README.md`
for the deeper feature notes.
