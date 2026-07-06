# Onboarding — Talend Job Generator

New here? Read this top to bottom once. It covers **what the framework is**, **what
you need installed**, **how a job flows from a JSON file to a runnable Talend job**,
and **every field you can put in a job config**. For the terse field tables see
[CONFIG_REFERENCE.md](CONFIG_REFERENCE.md); for build/deploy commands see
[RUNBOOK.md](RUNBOOK.md).

---

## 1. What this is (in one paragraph)

You describe a job in a small JSON file (`metadata/jobs/<Job>.json`). The framework
turns it into a real Talend `.item` + `.properties` pair that opens and runs in
Studio — either by **generating** it from scratch against your installed component
catalog, or by **reusing a certified golden job** (a template) and swapping only the
connection / query / target. Every job gets the standard "house wrapper" (prejob,
context load, begin/end stats, success + error joblets) automatically. You never
hand-edit XML.

```
metadata/jobs/Load_Orders.json                 you write this
        │
        ▼   talend-gen
generated/Load_Orders_0.1.item / .properties   framework builds this
        │
        ▼   talend-deploy
<workspace>/process/demo/Load_Orders_0.1.*     opens in Studio, runnable
```

---

## 2. Prerequisites & dependencies

| Need | Why | How |
|------|-----|-----|
| **Python 3.11+** | runs the framework | `python --version` |
| **The Python libs** | XML build, DB introspection | `pip install -e .` (installs lxml, SQLAlchemy, pandas + the `talend-*` commands) |
| **Talend Studio install** | source of the component catalog + deploy target | path set in `metadata/framework.json` → `studio_install` |
| **A component catalog** | the parameter list for every component | `talend-extract` (writes `metadata/component_catalog.json`) — re-run after a Studio upgrade |
| **DB drivers** *(only if introspecting a DB live)* | fetch table schemas | extras: `pip install -e ".[mysql]"` / `[oracle]` / `[postgres]` / `[mssql]`, or `[jdbc]` (needs **Java** on PATH) for any JDBC driver jar |
| **Context property files** | host/user/paths at run time | owned externally (admin + developer) — see §6 |

**One command to check all of it:** `talend-doctor` — verifies Python, libs, paths,
catalog, connections, Java (if a JDBC connection exists), context files, and lists
templates + job configs. Run it before you generate anything.

```
pip install -e ".[jdbc,dev]"     # first-time setup (jdbc optional)
talend-extract                   # build the catalog from your Studio install
talend-doctor                    # confirm the environment is sane
```

---

## 3. The four ways to define a job

Pick the first that fits. All four are just a JSON file in `metadata/jobs/`.

| Form | Marker key | Use when |
|------|-----------|----------|
| **Preset** | `"preset": "..."` | Most jobs. 3–6 fields + a named pattern → generated. |
| **Template** | `"template": "..."` | You have a **certified/golden job** and want the exact proven shape, swapping only connection/query/target. Required for TCK (JDBC) and S3 jobs. |
| **Full** | `"components": [...]` | Total control — every component and setting by hand. |
| **CSV registry** | *(a row in `jobs_registry.csv`)* | Many simple jobs managed in Excel; compiled into preset JSONs. |

**Preset vs Template — the key distinction:**
- **Preset** = *generate from scratch*. Flexible schema (any table's columns adapt).
- **Template** = *reuse a real job file* and substitute the variable bits. The new
  query must return the **template's columns** (unless the template opts into
  schema-swap). Best when the exact job is certified and you don't want it rebuilt.

List available templates: `talend-templates`. Describe a preset's fields:
`python scripts/presets.py db_to_file`.

---

## 4. The kitchen-sink sample (every possible key)

This is **not a real config** — it's annotated JSONC (with `//` comments) showing
*everything* you could put in a job, so you know what exists. Real configs use only
the handful of keys they need, and the three forms below are **mutually exclusive**
(a file is preset **or** template **or** full, never a mix). Runnable, valid copies
of each form live in [`metadata/jobs/samples/`](../metadata/jobs/samples).

```jsonc
// ─────────────────────────────────────────────────────────────────────────
// FORM A — PRESET  (the common case: pick a pattern, fill a few fields)
// ─────────────────────────────────────────────────────────────────────────
{
  "job": "Load_Orders",              // * job name = output file name
  "preset": "db_to_parquet_s3",      // * one of: file_to_file | db_to_file |
                                     //   db_to_db | file_to_db |
                                     //   db_to_parquet_s3 | file_to_parquet_s3
  "enabled": true,                   // default true; false parks it (not generated)
  "version": "0.1",                  // default "0.1"
  "repository_path": "demo",         // Studio folder under process/ (default "demo")
  "success_flow": true,              // default true — the SUCCESS joblet after stats
  "error_tracing": true,             // default true — the ERROR_TRACING joblet
  "multi_thread": false,             // default false — Job > Extra "Multi thread execution"
  "parallelize_unit_size": 25000,    // default 25000 — rows per parallel unit

  "from": {                          // SOURCE — fields depend on the preset:
    "connection": "mysql",           //   * DB name from db_connections.json (db_* presets)
    "table": "orders",               //   * table name
    "query_mode": "AUTO",            //   AUTO (SELECT listed cols) | TABLE (SELECT *) | CUSTOM
    "custom_sql": "SELECT ...",      //   required when query_mode = CUSTOM
    "schema_source": "auto",         //   auto | live (force DB) | repo (force Talend metadata)
    // file presets use these instead of connection/table:
    "path": "context.inDir+\"/in.csv\"",  //   Java expr for the source file
    "delimiter": "\",\"",            //   field separator (default ",")
    "header": 1                      //   header rows (default 1)
  },

  "to": {                            // TARGET — fields depend on the preset:
    // file target:
    "path": "context.outDir+\"/orders.csv\"",
    "delimiter": "\",\"",
    // DB target (db_to_db / file_to_db):
    "connection": "mysql_sales",
    "table": "orders_stg",
    "data_action": "INSERT",         //   INSERT | UPDATE | INSERT_OR_UPDATE | DELETE
    "table_action": "CREATE",        //   NONE | CREATE | DROP_CREATE | CLEAR
    // S3 target (db_to_parquet_s3 / file_to_parquet_s3):
    "bucket": "my-lake",             //   * S3 bucket
    "prefix": "raw/orders",          //   * key prefix
    "region": "us-east-1",           //   default us-east-1
    "auth": "iam",                   //   iam | profile
    "compression": "SNAPPY"          //   Parquet codec (default SNAPPY)
  },

  "options": {                       // full-spec blocks passed straight through:
    "reconcile": {                   //   fail the job if too many rows dropped
      "enabled": true,
      "max_rejects": 0,              //   tolerated src-vs-tgt diff before failing
      "exit_code": 1                 //   JVM exit code on failure (Autosys/TAC sees it)
    },
    "runtime": {                     //   knobs attached only to components that support them
      "commitEvery": 5000,           //   DB output COMMIT_EVERY
      "batchSize": 1000,             //   DB output BATCH_SIZE (+ enables batching)
      "rowLimit": 0,                 //   source LIMIT (0 = unlimited)
      "threads": 4,                  //   run-script thread default
      "jvm_xmx": "2g", "jvm_xms": "512m",   //   JVM heap -> generated run wrapper's JAVA_OPTS (env-overridable)
      "logLevel": "INFO"
    },
    // NOTE: "multi_thread" / "parallelize_unit_size" go at the TOP of options (peers
    // of runtime), not inside runtime — they set the job flag, not a run-script knob.
    "delta_type": "watermark",       //   full (default) | watermark (incremental by timestamp)
    "watermark": {
      "column": "LastModified",      //   the timestamp column to compare
      "param": "lastWatermark",      //   context var holding the last high-water mark
      "new_param": "newWatermark",
      "store": "file",
      "file": "context.controlDir+\"/orders.wm\"",
      "pattern": "yyyy-MM-dd HH:mm:ss",
      "default": "1900-01-01 00:00:00"
    },
    "s3": { "bucket": "my-lake", "prefix": "raw/orders", "region": "us-east-1", "auth": "iam" }
  }
}
```

```jsonc
// ─────────────────────────────────────────────────────────────────────────
// FORM B — TEMPLATE  (reuse a certified golden job; swap only the variables)
// ─────────────────────────────────────────────────────────────────────────
{
  "job": "Orders_FromTemplate",      // * new job name
  "template": "db_jdbc_to_file",     // * a name from `talend-templates`
  "version": "0.1",
  "replace_schema": false,           // opt in to adapt the template to a different
                                     //   table's columns (else keep template's schema)
  "from": {
    "connection": "chinook_jdbc",    // swap the source connection
    "table": "Album",                // swap the table (query rebuilt for it)
    "custom_sql": "SELECT ..."       // OR give explicit SQL instead of a table
  },
  "to": {
    "path": "context.outDir+\"/orders.csv\"",  // swap the output file, OR
    "table": "orders_copy"                      // swap the JDBC output table (db->db templates)
  }
}
```

```jsonc
// ─────────────────────────────────────────────────────────────────────────
// FORM C — FULL  (declare every component yourself; note: job_name, not job)
// ─────────────────────────────────────────────────────────────────────────
{
  "job_name": "Load_Clients",        // * (full form uses job_name)
  "version": "0.1",
  "repository_path": "demo",
  "wrapper": "scaffold_house",       // default; "wrapper": false = bare job, no house scaffold
  "schema_mode": "dynamic",          // optional: one id_Dynamic column, schema-agnostic pass-through
  "components": [
    { "type": "tMysqlInput", "role": "SOURCE", "name": "tMysqlInput_1",
      "schema_from_db": { "connection": "mysql", "table": "clients", "source": "auto" },
      "query_mode": "AUTO",
      "settings": { "QUERY": "\"SELECT id, name FROM clients\"" }   // explicit QUERY wins over query_mode
    },
    { "type": "tMap", "role": "TRANSFORM", "name": "tMap_1" },      // optional transform
    { "type": "tFileOutputDelimited", "role": "TARGET", "name": "tFileOutputDelimited_1",
      "settings": { "FILENAME": "context.outDir+\"/clients.csv\"", "INCLUDEHEADER": "true" }
    }
  ],
  // supply a schema explicitly, OR let schema_from_db / infer_schema_from fill it:
  "schema": [
    { "name": "id",   "type": "id_Integer", "length": 10, "precision": 0, "key": true,  "nullable": false },
    { "name": "name", "type": "id_String",  "length": 255, "precision": 0, "key": false, "nullable": true }
  ],
  "options": { "reconcile": { "enabled": true, "max_rejects": 0 } }
}
```

> `role` values: **SOURCE**, **TARGET**, **LOOKUP** (extra tMap input), **TRANSFORM** (the tMap).
> A component's real parameter names for `settings`: `python scripts/describe_component.py tMysqlInput`.
> Column `type` values are Talend `id_*` names: `id_String`, `id_Integer`, `id_Long`,
> `id_BigDecimal`, `id_Boolean`, `id_Date`, `id_Dynamic`, …

---

## 5. Where a schema comes from (you rarely write columns by hand)

For DB sources you almost never list columns — the framework fetches them:

1. **`schema_from_db: {connection, table, source}`** — `source` is `auto` (try live DB,
   fall back to Talend repository metadata), `live` (must reach the DB), or `repo`.
2. **`infer_schema_from: "<file.csv>"`** — read the header + sample rows, guess types.
3. **Explicit `schema: [...]`** — you list the columns (full form).
4. **`schema_mode: "dynamic"`** — a single `id_Dynamic` column carries any layout
   straight through (great for file→Parquet where the schema drifts).

Presets pick option 1 or 4 for you. The SELECT query is auto-built from the fetched
columns unless you set `query_mode`/`custom_sql` or an explicit `QUERY`.

**Sample data with `tRowGenerator`.** For a runnable job that needs no live source,
use a `tRowGenerator` SOURCE and give each column a `generator` (Studio's
RowGenerator functions). Three ways to write one:

```jsonc
// raw expression (simplest — used verbatim; any valid Talend Java works):
{"name": "EMAIL", "type": "string",  "generator": "TalendDataGenerator.getFirstName().toLowerCase()+\"@x.com\""}
// structured (full editor fidelity):
{"name": "DEPT",  "type": "integer", "generator": {"class": "Numeric", "name": "random",
   "params": [{"name": "min value", "value": "1 "}, {"name": "max value", "value": "10 "}]}}
// omitted -> a sensible default is chosen by type (sequence for the key, random,
//            getFirstName, getRandomDate, ...).
```

Set the row count with `"settings": {"NB_ROWS": "100"}`. See the worked example
[`metadata/examples/Oracle_Employees_RowGen_to_File.json`](../metadata/examples/Oracle_Employees_RowGen_to_File.json)
— `tRowGenerator → tMap → file`, same 10-field mapping as the Oracle job but runs with no DB.

---

## 6. Runtime config the job does NOT contain (context files)

Secrets and environment specifics never live in the `.item`. They come from **context
property files that the framework READS but does not own**:

- **connections** (host, port, user, password) — maintained by an **admin**
- **runtime** (inDir, outDir, thread count, batch size, …) — maintained by a **developer**

You point the framework at them in `metadata/framework.json`:

```json
"context_dir": "//config-share/talend",                       // all files here, OR
"connections_context_file": "//share/admin/connections_context.properties",
"runtime_context_file": "D:/dev/runtime_context.properties"
```

`TALEND_CONTEXT_DIR` env var overrides `context_dir`. Check what resolves with
`talend-context --paths`. DB credentials in `db_connections.json` use `${ENV}` /
`${ENV:-default}` placeholders — **never commit real passwords** (that file is
gitignored; commit `db_connections.example.json`).

Per-environment overrides: `metadata/env/<env>.json` (activate with `--env prod` or
`TALEND_ENV=prod`). See `metadata/env/prod.json.example`.

---

## 7. The everyday workflow

```
# 1. describe / discover
talend-templates                       # list golden templates
python scripts/presets.py db_to_file   # what fields a preset needs

# 2. write metadata/jobs/My_Job.json   (copy a file from metadata/jobs/samples/)

# 3. validate + preflight
python scripts/validate_config.py metadata/jobs/My_Job.json
talend-doctor

# 4. generate  (writes generated/My_Job_0.1.item + .properties)
talend-gen metadata/jobs/My_Job.json
talend-gen                             # or: generate every config in metadata/jobs/
talend-gen --env prod --fail-fast      # prod overlay, stop on first failure

# 5. deploy into the Studio workspace, then refresh Studio
talend-deploy
```

`enabled: false` parks a job (skipped + its stale artifacts pruned). `--enabled-only`
generates *only* jobs explicitly `enabled: true`. Non-zero exit on any failure so a
scheduler (Autosys/TAC) sees it.

---

## 8. Gotchas a new joiner hits

- **"String cannot be cast to ComponentProperties"** — you tried to generate a JDBC
  (`tJDBCInput/Output`) or other TCK component in **preset/full** form. Those only
  work through a **template** (`V_REF_JDBCOutput`, `db_jdbc_to_file`) or a JDBC
  *connection* (which the framework builds via its TCK writer automatically). The
  generator refuses classic TCK components loudly rather than emit a broken job.
- **Template schema mismatch** — a template keeps its own columns; your new query must
  return them. Need different columns? Set `replace_schema: true` (if the template
  supports it) or use a preset.
- **Setting silently ignored** — if a `settings` key isn't a real parameter of that
  component you get a `WARNING: ... will be ignored`. Check names with
  `describe_component.py`.
- **Stale catalog** after a Studio upgrade — re-run `talend-extract`.
- **`job` vs `job_name`** — preset/template forms use `job`; full form uses `job_name`.

---

## 9. Where things live

| Path | What |
|------|------|
| `metadata/jobs/*.json` | your job configs (top level = auto-generated) |
| `metadata/jobs/samples/` | copy-me starting points, one per form |
| `metadata/examples/` | worked end-to-end showcase configs |
| `metadata/templates/` | template descriptors (`.json`) + seed `.item`s |
| `metadata/db_connections.json` | DB connections (`${ENV}` secrets; gitignored) |
| `metadata/framework.json` | paths: Studio, workspace, deploy folder, context files |
| `generated/` | build output (`.item` / `.properties`) |
| `scripts/` | the framework itself |
| `docs/CONFIG_REFERENCE.md` | terse field-by-field tables |
| `docs/RUNBOOK.md` | build/deploy command cookbook |

Still stuck? `talend-doctor` first, then read the error — they're written to be
actionable.
