# TalendFramework — Runbook

Operational guide for generating, deploying, and running Talend jobs from
config. If you only read one page, read this.

---

## 0. What this framework is (one paragraph)

A set of Python scripts that **generate Talend Standard jobs** (`.item` +
`.properties`) from small JSON configs, using the *real* component definitions
from your Talend install. You describe a job (source, target, schema, options);
the framework writes the Talend job files, deploys them into the Studio
workspace, and emits run scripts for Autosys/TAC. No hand-building jobs in the
Studio GUI.

```
JSON config  ──►  Python generator  ──►  <Job>.item / .properties  ──►  Studio workspace  ──►  build & run
```

---

## 0.1 The edit → run loop (cheat sheet)

You changed a job. Re-run just these. (`py` = `venv\Scripts\python.exe`, CWD =
`C:\TalendFramework_bkp`.)

**Path A — you edited a per-job JSON** (`metadata\jobs\<Job>.json`):
```
py scripts\generate_jobs_generic.py metadata\jobs\<Job>.json   # one job (omit path = all)
py scripts\deploy_jobs.py <Job>                                # one job (omit name = all)
```

**Path B — you edited the CSV registry** (`metadata\jobs_registry.csv`, in Excel):
```
py scripts\jobs_registry.py compile        # CSV rows -> metadata\jobs\*.json (validated)
py scripts\generate_jobs_generic.py        # JSON     -> generated\*.item/.properties
py scripts\deploy_jobs.py                   # generated -> Studio workspace\demo
py scripts\jobs_registry.py index           # (optional) refresh the jobs_index.csv overview
```

**Same commands for ALL config kinds.** The driver auto-routes per config — you
never pick a mode. A `metadata\jobs\*.json` config is built by whichever it
declares:

| Config declares… | Driver does… | Run log shows |
|------------------|--------------|---------------|
| `"template": "V_..."` | reuse the certified golden job; swap connection/query/output (+ schema-swap if enabled) | `(template: V_...)` |
| `"preset": "..."` / `components` | generate from the catalog + scaffold wrapper | plain / `(TCK JDBC)` |

So `generate_jobs_generic.py` (no path = all) happily builds template jobs and
generated jobs side-by-side, and `deploy_jobs.py` ships them all to `demo`.
Template/DB jobs need the source DB reachable at generate time (live schema
fetch); pure file presets don't. List templates with `py scripts\template_mode.py`.

Then in **Studio**: fully restart → **F5** on the Repository → open the job under
`demo`. To actually *run* it on a schedule, see §5.

---

## 0.2 Generate only the jobs you flag (the `enabled` switch)

For a big catalog (say 100 jobs) where you only want to build a few right now,
flag jobs and use `--enabled-only` — only flagged jobs produce `.item`/
`.properties`; the rest are skipped and any stale artifacts pruned.

- **Per-job JSON:** add `"enabled": true` (or `false` to park it).
- **CSV registry:** fill the **`enabled`** column with `y` / `n`.

```
py scripts\jobs_registry.py compile               # if using the CSV
py scripts\generate_jobs_generic.py --enabled-only # ONLY enabled=true jobs build
py scripts\deploy_jobs.py                           # deploy the built set
```

Flag semantics:

| `enabled` value | normal run | with `--enabled-only` |
|-----------------|-----------|------------------------|
| `true` / `y`    | builds | **builds** |
| *unset / blank* | builds | **skipped** |
| `false` / `n`   | **skipped** (parked) | skipped |

So `--enabled-only` is the master switch: nothing builds unless you opted it in.
Without the switch, everything builds except jobs explicitly set to `false`/`n`.
Either way, `false`/`n` is the durable "park this job" marker — its row/file
stays for reference but never generates. See the live state anytime with
`py scripts\jobs_registry.py index` → `metadata\jobs_index.csv` (an `enabled`
column shows y/n per job).

**Scaling to ~100 jobs:** keep all 100 rows in `jobs_registry.csv` (or 100 JSON
files), set `enabled=y` on the batch you want this run, then the three commands
above. Re-run is idempotent; deploy backs up anything it overwrites.

---

## 1. Prerequisites

| Need | Detail |
|------|--------|
| Python | Use the bundled venv: `C:\TalendFramework_bkp\venv\Scripts\python.exe` |
| Libraries | `pandas`, `lxml`, `sqlalchemy` (already installed). DB drivers per engine: `pymysql` / `oracledb` / `pyodbc` / `psycopg2-binary` |
| Talend install | `C:\TOS_DI-V8.0.120250226\Talend-Studio-...` (for the component catalog + deploy target) |
| Workspace | `...\workspace\TalendCloud-908685576\TALENDCLOUD\process` (jobs deploy here) |

All commands below assume CWD = `C:\TalendFramework_bkp` and `py` =
`venv\Scripts\python.exe`.

---

## 2. Folder map

```
TalendFramework_bkp/
├─ scripts/                         # the engine
│  ├─ extract_components.py         #  1. build the component catalog from the install
│  ├─ generate_jobs_generic.py      #  2. driver: read configs -> generate jobs
│  ├─ talend_job_builder.py         #     core builder (imported by the driver)
│  ├─ deploy_jobs.py                #  3. copy generated jobs into the Studio workspace
│  ├─ db_schema.py                  #     live DB schema fetch (SQLAlchemy)
│  ├─ repo_metadata.py              #     offline DB schema from Talend repo metadata
│  ├─ describe_component.py         #     list a component's settable options
│  └─ selftest.py                   #     regenerate everything + assert structure
├─ metadata/
│  ├─ component_catalog.json        # OUTPUT of step 1 (every component's params)
│  ├─ component_index.csv           #   browsable index of the catalog
│  ├─ db_connections.json           # DB connection strings (name -> SQLAlchemy url)
│  └─ jobs/*.json                   # YOUR job configs (one per job)
├─ generated/                       # OUTPUT: <Job>.item/.properties + run/ scripts
│  └─ run/run_<Job>.sh|.bat         #   Autosys/TAC run wrappers
├─ templates/scaffold_house.wrapper.item  # cached house scaffolding (auto-harvested)
└─ docs/                            # this runbook + architecture
```

---

## 3. The pipeline (4 steps)

### Step 1 — Build the component catalog (once per install / after a patch)
```
py scripts\extract_components.py
```
Scans the Talend install, parses every component's `_java.xml`, writes
`metadata/component_catalog.json` (+ `component_index.csv`). ~1,036 components.
Re-run only when the install changes.

### Step 2 — Make a job config (easy path: presets + scaffolder)

**Easiest — let the scaffolder write it:**
```
py scripts\new_job.py                 # interactive wizard (lists DB tables for you)
py scripts\new_job.py --job Load_Album --preset db_to_file --connection sqlite --table Album
```

**Or write a tiny preset config** — pick a pattern, give 3–4 fields:
```json
{ "job": "Load_Orders", "preset": "db_to_parquet_s3",
  "from": { "connection": "mysql", "table": "orders" },
  "to":   { "bucket": "my-lake", "prefix": "raw/orders" } }
```
Presets: `file_to_file`, `db_to_file`, `file_to_parquet_s3`, `db_to_parquet_s3`,
`db_to_db`, `file_to_db`. Runtime knobs (`commitEvery`/`batchSize`/`rowLimit`)
auto-wire onto components that support them (DB output COMMIT_EVERY/BATCH_SIZE,
source LIMIT).
`options` passes any full-spec block through (reconcile, runtime, delta, …).
Configs are **validated up front** — a missing/typo field is reported plainly
(`preset 'db_to_file' requires from.table`). Check one anytime:
```
py scripts\validate_config.py metadata\jobs\Load_Orders.json
```

**Not sure what a preset needs?** Ask it:
```
py scripts\presets.py                 # list all presets
py scripts\presets.py db_to_db        # exact from/to fields (required marked *)
```

**Manage many jobs in one table (Excel):** edit `metadata\jobs_registry.csv`
(one row per job), then compile it to per-job configs:
```
py scripts\jobs_registry.py compile   # CSV rows -> metadata\jobs\*.json
py scripts\jobs_registry.py index     # overview of ALL jobs -> metadata\jobs_index.csv
```
Per-job JSON files remain the source of truth (and handle complex jobs); the CSV
is an optional spreadsheet front-end for the simple ones. The old CSV framework
(table_config/component_mapping/column_mapping + generate_jobs_v1..v8) is
archived under `archive\`.

**Or write a full config** for total control (every component + setting).
Minimal DB→file example:
```json
{
  "job_name": "Load_Clients",
  "components": [
    { "type": "tMysqlInput", "role": "SOURCE", "name": "tMysqlInput_1",
      "schema_from_db": { "connection": "mysql", "table": "clients" } },
    { "type": "tFileOutputDelimited", "role": "TARGET", "name": "tFileOutputDelimited_1",
      "settings": { "FILENAME": "context.outDir+\"/clients.csv\"" } }
  ]
}
```
See `docs/ARCHITECTURE.md` §Config reference and `GENERIC_FRAMEWORK_README.md`
for every option (schema modes, delta, S3, runtime, reconcile, …).

### Step 3 — Generate
```
py scripts\generate_jobs_generic.py                          # all configs
py scripts\generate_jobs_generic.py metadata\jobs\Load_Clients.json   # one
```
Writes `generated/<Job>_<ver>.item` + `.properties` (+ `generated/run/`
wrappers). Validates as it goes.

### Step 4 — Deploy into the Studio workspace
```
py scripts\deploy_jobs.py                 # all
py scripts\deploy_jobs.py Load_Clients    # one
py scripts\deploy_jobs.py --dry-run       # preview, change nothing
```
Copies into `...\process\demo`, backs up anything it overwrites, sets the repo
folder path, and warns on id collisions.

Then in **Talend Studio**: **fully restart Studio** (it caches open jobs), press
**F5** on the Repository, open the job under `demo`.

---

## 4. Common tasks (cookbook)

| Task | Do this |
|------|---------|
| Preflight check (env/catalog/DB/Java/templates) | `py scripts\doctor.py` (or `talend-doctor`); add `--connect <conn>` to live-test a DB |
| List job templates | `py scripts\template_mode.py` (or `talend-templates`) |
| List a DB's tables (live) | `py scripts\db_schema.py <conn>` |
| Show a fetched table schema | `py scripts\db_schema.py <conn> <table>` |
| See a component's options | `py scripts\describe_component.py tFileInputDelimited [--all]` |
| Add a DB connection | edit `metadata/db_connections.json` (`"name": {"url": "<sqlalchemy url>"}`) |
| Add a JDBC connection (schema fetch) | `"name": {"jdbc": {"url": "jdbc:...", "driver": "org.x.Driver", "jars": ["...jar"]}}` — introspects ANY DB via its JDBC jar (needs Java + `pip install -e ".[jdbc]"`). **Fetch only** — see below. |
| Generate a DB job | Use a **native classic** connection (mysql/oracle/sqlite/postgresql/mssql → `tMysqlInput`…). JDBC components (`tJDBCInput`, `tDBInput(JDBC)`) are **TCK** in current Studio and can't be generated classic-style (they'd throw `String → ComponentProperties` and not open) — the generator blocks them with a clear error. |
| Regenerate + verify all | `py scripts\selftest.py` (expect "16/16 checks passed") |
| Preview a deploy | `py scripts\deploy_jobs.py --dry-run` |
| Re-harvest the wrapper | delete `templates/scaffold_house.wrapper.item` (or set `"rebuild_wrapper": true`) |

---

## 5. Running a job (Autosys / TAC)

1. In Studio, **Build Job** (or Talend CommandLine `buildJob`) → standalone zip.
2. Unpack on the run host; point `JOB_HOME` at it.
3. Autosys/cron calls the generated wrapper, overriding values via env:
   ```
   JVM_XMX=4g THREADCOUNT=8 INDIR=/data/in OUTDIR=/data/out \
     generated/run/run_Load_Clients.sh
   ```
   The wrapper forwards each as `--context_param` and sets JVM. Override channels:
   **env → --context_param** (values), **JVM_XMX** (memory), **rebuild** (structure).
4. Exit code drives the schedule: clean = 0; reconciliation failure = the
   configured `exit_code` (default 1).

Runtime values live in context vars, kept in **two externally-owned files** so
connections and runtime stay separate (the framework READS them, doesn't own
them):

| File | Holds | Owner |
|------|-------|-------|
| `connections_context.properties` | per-connection `*_host/_port/_db/_user/_pass`, `SQLiteDBPath` | **admin** |
| `runtime_context.properties` | paths + knobs: `inDir`, `outDir`, `stagingDir`, `controlDir`, `delimiter`, `header`, `threadCount`, `commitEvery`, `batchSize`, `rowLimit`, `maxRejects`, `jvm_xmx/xms`, `logLevel` | **developer** |

**Point the framework at where your team keeps them** (a share, a config repo,
…) in `metadata\framework.json` — they default to `metadata\` only for local
testing:
```jsonc
{ "context_dir": "//config-share/talend" }              // all three together, or per-file:
{ "connections_context_file": "//share/admin/connections_context.properties",
  "runtime_context_file": "D:/dev/runtime_context.properties" }
```
…or the `TALEND_CONTEXT_DIR` env var. Per-env overlays point dev/prod elsewhere.

A job's `tContextLoad` reads **one** file, so combine them for the run host, then
point `context.contextPath` at the result:
```
py scripts\connections.py --paths    # show the configured file locations
py scripts\connections.py --merge    # connections + runtime -> context.properties
py scripts\connections.py --stub     # (bootstrap only) empty stubs for testing/templating
```
(`talend-context` is the same as `connections.py`. The files are gitignored.)

---

## 5.1 Enterprise operations (env, secrets, logs, exit codes)

**Environments.** Select with `TALEND_ENV` (or `--env dev|test|prod`). An overlay
`metadata/env/<env>.json` overrides paths/DB/deploy target for that environment
only (copy `metadata/env/prod.json.example`). So prod never shares config with dev.

**Secrets.** Connection URLs in `db_connections.json` use `${VAR}` /
`${VAR:-default}`, expanded at run time from the environment — no passwords in the
repo. Only the connection a job actually uses is resolved (a missing secret for an
unused DB never blocks a run). The real `db_connections.json` is gitignored; share
`db_connections.example.json`.

**Exit codes (for Autosys/TAC).** Generation/deploy now return **non-zero on any
failure** — a scheduler sees red when something breaks. `talend-gen --fail-fast`
stops at the first failure; `talend-deploy` refuses id collisions (exit 3) unless
`--allow-collision`.

**Logs & audit.** Every run writes `logs/<date>/run_<id>.log` and a JSON manifest
`generated/manifests/manifest_<id>.json` (run id, user/host/env, time, and each
job's result + the SHA-256 of its config) — correlate a scheduler failure to the
exact log + manifest by run id. Set `LOG_LEVEL=DEBUG` for verbose console output.

**Console commands** (after `pip install -e .`): `talend-gen`, `talend-deploy`,
`talend-registry`, `talend-extract` — no more `venv\Scripts\python scripts\...`.

**Dev/CI.** `pip install -e ".[dev]"` then: `ruff check scripts tests`,
`ruff format scripts tests`, `pytest tests/unit`, `mypy scripts`. CI runs lint +
format-check + unit tests on every push/PR (`.github/workflows/ci.yml`). The
`selftest.py` integration check runs locally (needs the Talend install).
See `docs/ENTERPRISE_REVIEW.md` for the full picture.

---

## 6. Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| Changes don't show in Studio | Studio cached the job — **fully restart Studio**, then F5. Deploy when the job's tab is closed. |
| "operator != is undefined for int, null" | A non-nullable lookup key in a null-check; LEFT-OUTER lookups are auto-nullable now — re-generate. |
| tMap mappings blank | Re-generate (fixed: TalendMapper namespace, unique row labels, lineStyle=8 lookups). |
| Can't edit job properties / rename | `.properties` needs the project `author` link — re-generate (auto-added). |
| `String x = SNAPPY` compile error | List value not resolved — re-generate (list options now map to item values). |
| Live DB fetch fails | DB unreachable/creds — it falls back to repo metadata; or set `"source": "repo"`. |
| `Required environment variable ${X} is not set` | A connection URL references a secret with no env value — `export X=...` (or use `${X:-default}`). In `auto` schema mode it falls back to repo metadata. |
| Scheduler shows success but jobs missing | Old behavior — now generation/deploy exit non-zero on failure. Check the run manifest under `generated/manifests/` and the log under `logs/`. |
| id collision warning on deploy | A generated id matches another workspace job — re-generate (the generator scans the workspace). |
| Job fails with "Reconciliation FAILED" | Intended: rejects > `max_rejects`. Inspect counts; relax with `--context_param maxRejects=N`. |

---

## 7. Quick reference — every script

| Script | Run when | Input | Output |
|--------|----------|-------|--------|
| `extract_components.py` | install changes | Talend install | `component_catalog.json`, `component_index.csv` |
| `generate_jobs_generic.py` | per job change | `metadata/jobs/*.json` + catalog | `generated/*.item/.properties` + `run/` |
| `talend_job_builder.py` | (library) | — | — (imported) |
| `deploy_jobs.py` | after generate | `generated/*` | files in `...\process\demo` |
| `db_schema.py` | exploring a DB | `db_connections.json` | prints schema/tables |
| `repo_metadata.py` | offline DB schema | Talend repo metadata | prints schema/tables |
| `describe_component.py` | writing a config | catalog | prints a component's options |
| `selftest.py` | before commit | all configs | pass/fail report |
