# Talend Generic Job Generator

Generate Talend Standard jobs (`.item` + `.properties`) **from scratch** for
*any* source and *any* target, driven only by a small JSON config. No
hand-built template job per pattern is required — components are built from the
real definitions shipped inside your Talend Studio install.

## How it works (two steps)

```
Talend install ──(extract_components.py)──> metadata/component_catalog.json
job config JSON ──(generate_jobs_generic.py + catalog)──> generated/*.item + *.properties
```

1. **`scripts/extract_components.py`** scans the Talend install's component
   plugins, parses every `<Component>_java.xml`, and writes a catalog of all
   1000+ components: their connectors, parameters, default values, startable
   flag, family, and return variables. For Standard jobs it always prefers the
   core `localprovider` definition over Spark/BigData variants.

   ```
   python scripts/extract_components.py
   # or point at another install:
   python scripts/extract_components.py --studio "D:/Talend-Studio-XYZ"
   ```

   Outputs:
   - `metadata/component_catalog.json` — full catalog (used by the generator)
   - `metadata/component_index.csv` — one row per component for browsing
     (component, role SOURCE/TARGET/TRANSFORM, family, param count, ...)

2. **`scripts/generate_jobs_generic.py`** reads each job config and builds the
   job: one fully-defaulted node per component, schema attached, source→target
   columns auto-mapped, FLOW connections wired (with an optional tMap),
   deterministic collision-free Talend IDs, plus the `.properties`.

   ```
   python scripts/generate_jobs_generic.py                      # all configs in metadata/jobs/
   python scripts/generate_jobs_generic.py metadata/jobs/Load_Customers_File.json
   python scripts/generate_jobs_generic.py --no-collision       # skip workspace id scan
   ```

The engine lives in `scripts/talend_job_builder.py` (imported by the generator).

## Writing a job config

Put a `.json` file under `metadata/jobs/`. You declare the job name, the
components (with their `role`), and the schema. **That's it** — mapping,
connections, IDs, contexts and all the component parameters are generated.

Minimal file → file (schema auto-inferred from a sample CSV header):

```json
{
  "job_name": "Load_Customers_File",
  "version": "0.1",
  "components": [
    {"type": "tFileInputDelimited", "role": "SOURCE", "name": "tFileInputDelimited_1",
     "settings": {"FILENAME": "context.inDir+\"/customers.csv\"", "FIELDSEPARATOR": "\",\"", "HEADER": "1"},
     "infer_schema_from": "metadata/jobs/sample_customers.csv"},
    {"type": "tFileOutputDelimited", "role": "TARGET", "name": "tFileOutputDelimited_1",
     "settings": {"FILENAME": "context.outDir+\"/customers_out.csv\""}}
  ]
}
```

### Config reference

| Key | Where | Meaning |
|-----|-------|---------|
| `job_name`, `version` | top | Output file names and `.properties` label |
| `repository_path` | top | Folder shown in the Studio repository tree (e.g. `"Generated"`) |
| `default_file_dir` | top | Resolves the `__COMP_DEFAULT_FILE_DIR__` placeholder (optional) |
| `components[]` | top | Ordered list; needs ≥1 `SOURCE` and ≥1 `TARGET`, optional `TRANSFORM` (tMap) |
| `type` | component | Any component name from `component_index.csv` (e.g. `tMysqlInput`, `tFileInputExcel`, `tOracleOutput`) |
| `role` | component | `SOURCE`, `TARGET`, or `TRANSFORM` |
| `name` | component | The unique instance name (e.g. `tMysqlInput_1`) |
| `settings` | component | Override any component parameter by its Talend name. Write values as the **Java expression you'd type in Studio** — e.g. `","`, `context.outDir+"/x.csv"`, `"SELECT * FROM t"`. Escaping is handled for you. Booleans: `"true"`/`"false"`. |
| `infer_schema_from` | component | Path to a sample delimited file; schema (names + guessed types) is read from its header |
| `schema` | top | Explicit columns (used for source and target) |
| `source_schema` / `output_schema` | top | Use these instead of `schema` when a tMap changes the shape |

Schema column fields: `name`, `type` (`integer`/`string`/`decimal`/`date`/... or
a raw `id_*`), `length`, `precision`, `key`, `nullable`, `pattern` (for dates),
`comment`, and for tMap outputs `expression` (e.g. `row1.FirstName + " " + row1.LastName`).

## The flow shape adapts to the source/target (per job)

The generated data flow is not fixed — it is shaped by what the source and
target actually are, decided from the component's catalog family:

| Source kind | Generated flow |
|-------------|----------------|
| **FILE** (e.g. `tFileInputDelimited`, `tFileInputExcel`) | `tFileList → ITERATE → source → [tMap] → target` — iterates `context.inDir`; the source reads each current file |
| **DB** (e.g. `tMysqlInput`, `tOracleInput`) | `source(query) → [tMap] → target` — direct, no `tFileList` |

Iteration auto-defaults **on** for file sources and **off** for DB sources.
Override per job on the source component:

```json
{"type": "tFileInputDelimited", "role": "SOURCE", "name": "tFileInputDelimited_2",
 "iterate": false,                       // force a single-file read (no tFileList)
 "iterate_dir": "context.inDir",         // directory to list (default context.inDir)
 "iterate_filemask": "\"*.csv\""}        // file mask (default "*")
```

When iterating, the source `FILENAME` defaults to the current iterated file
(`globalMap … _CURRENT_FILEPATH`) unless you set it explicitly. The flow's
subjob head becomes the `tFileList`, so in wrapper mode the stats bridges bind
to it exactly like the golden job.

## Audit / stats scaffolding (opt-in)

Add `"scaffolding": "audit"` at the top of a config and the job is wrapped with
the house-style stats pattern (self-contained — no external joblets needed):

- a `tPrejob` → `Begin_Stats` (`tJava`) that records `JobName`, `PID`,
  `jobStartTime` and initialises row counters;
- the main `SOURCE → [tMap] → TARGET` subjob;
- an `End_Stats` (`tJava`) fired on `OnSubjobOk` that reads the source/target
  `NB_LINE` returns, computes src/tgt/reject counts and `Job_Status`, and prints
  them;
- the audit context variables (`jobStartTime`, `srcRecordCount`,
  `rejectRecordCount`, `Job_Status`, ...) are declared automatically.

## House scaffolding is the default for EVERY job

Every generated job is wrapped in the common house scaffolding (prejob,
`tContextLoad`, cleanup, begin/end stats, `SUCCESS_FLOW` / `ERROR_TRACING`
joblets) **automatically** — you don't set anything per job. The scaffolding is
identical across all jobs; the **only** thing that changes inside it is the
`NB_LINE` row-count references, which rebind to that job's actual source/target
components:

| Job (source → target) | Stats `NB_LINE` references |
|-----------------------|----------------------------|
| file → file | `tFileInputDelimited_2_NB_LINE`, `tFileOutputDelimited_1_NB_LINE` |
| **DB** → file | `tMysqlInput_1_NB_LINE`, `tFileOutputDelimited_1_NB_LINE` |
| file + lookup → file | `tFileInputDelimited_3_NB_LINE`, `tFileOutputDelimited_3_NB_LINE` |

Opt out / override per job:
- `"wrapper": false` → bare job, no scaffolding.
- `"scaffolding": "audit"` → the lightweight self-contained stats instead.
- `"wrapper": "<other_name>"` → a different harvested wrapper.
Globally: `python scripts/generate_jobs_generic.py --wrapper ''` defaults to bare
jobs; `--wrapper my_house` changes the default wrapper for all jobs.

If a generated component name collides with a scaffolding name (e.g. a source
named `tFileInputDelimited_1`, which the context-reader uses), it is renamed
automatically (logged as `note: renamed ...`).

### How the wrapper is built (once)

Add `"wrapper": "scaffold_house"` is implied; the wrapper is **harvested once**
from a golden job:

```json
{
  "job_name": "Load_Customers_File_Wrapped",
  "wrapper": "scaffold_house",
  "components": [ {source...}, {target...} ],
  "schema": [ ... ]
}
```

How it works:
- The reusable scaffolding is **harvested once** from a golden job
  (`generated/Load_Employee_Dynamic_0.1.item` by default) into
  `templates/scaffold_house.wrapper.item`. The variable flow nodes
  (`tFileList_1`, `tFileInputDelimited_2`, `tFileOutputDelimited_1`) are stripped
  out and replaced with splice markers + bind tokens.
- For each job, the generated `SOURCE → [tMap/lookups] → TARGET` flow is spliced
  in, and the stats bridges (`End_Stats` `OnSubjobOk`, the per-record
  `NB_LINE` counters) are rewired to the generated component names.
- The joblets stay as references — they must already exist in the target
  project's repository (they do, in `TalendCloud-908685576`).

Notes / knobs:
- Your flow component `name`s must not collide with the scaffolding names
  (`tPrejob_1`, `tJava_1/2/4`, `tFileDelete_1`, `tContextLoad_1`,
  `tFileInputDelimited_1`, `SUCCESS_FLOW_1`, `ERROR_TRACING_1`) — the generator
  errors clearly if they do. The samples use `tFileInputDelimited_2` /
  `tFileOutputDelimited_2`.
- Use a different golden job: set `"wrapper_source": "C:/.../Golden_0.1.item"`
  and `"wrapper_flow": {"head": "...", "source": "...", "target": "..."}`, and a
  new `"wrapper": "<name>"`. Re-harvest with `"rebuild_wrapper": true`.
- `scaffolding: "audit"` (below) is the lightweight, self-contained alternative
  that needs no golden job and no joblets.

## Two delta strategies

**Type 1 — comparison (insert/update router).** Compare the source against a
target lookup on the key and route rows to separate outputs. See "Delta router"
below. Update detection today is filter-based (`row2.key != null` etc.); refine
the update filter with a change check or a hash compare.

**Type 2 — watermark (timestamp incremental).** Only process source rows newer
than the last run, and advance the watermark. Add `delta_type: "watermark"` and
a `watermark` block:

```json
"delta_type": "watermark",
"watermark": {
  "column": "LastModified",          // source timestamp column (date type)
  "param": "lastWatermark",          // context var holding the last watermark
  "store": "file",                   // "file" or "parameter"
  "file": "context.controlDir+\"/orders_watermark.txt\"",
  "pattern": "yyyy-MM-dd HH:mm:ss",
  "default": "1900-01-01 00:00:00"   // used on first run / missing file
}
```

What it generates:
- a tMap output filter `row1.LastModified.after(parseDate(pattern, context.lastWatermark))`;
- begin step reads the last watermark (`store:"file"` reads the state file;
  `"parameter"` expects `context.lastWatermark` to be passed in) and stamps the
  new watermark as the **run start time** (so nothing modified mid-run is missed);
- end step persists the new watermark (`file` → overwrites the state file;
  `parameter` → prints it for the caller to store);
- the watermark context vars are declared automatically.

Sample: `Load_Orders_Watermark.json`. To move the watermark to an **audit table**
later, swap the begin/end persistence for a `tDBInput`/`tDBOutput` against your
control table — the filter and run-time logic stay the same.

## Delta router (multi-output tMap: insert / update / reject)

Split a tMap into several filtered outputs, each to its own target — the classic
delta/CDC pattern. Add an `outputs` array and give each `TARGET` an `output`
naming which split it receives:

```json
"components": [
  { "role": "SOURCE", ... },
  { "role": "LOOKUP", "join_type": "LEFT_OUTER", "join_keys": [["EmployeeId","EmployeeId"]],
    "schema": [ {"name":"EmployeeId", ...} ] },
  { "role": "TRANSFORM", "type": "tMap", "name": "tMap_1" },
  { "role": "TARGET", "name": "tFileOutputDelimited_5", "output": "inserts", ... },
  { "role": "TARGET", "name": "tFileOutputDelimited_6", "output": "updates", ... }
],
"outputs": [
  { "name": "inserts", "filter": "row2.EmployeeId == null",
    "columns": [ {"name":"EmployeeId","expression":"row1.EmployeeId", ...}, ... ] },
  { "name": "updates", "filter": "row2.EmployeeId != null",
    "columns": [ ... ] }
]
```

- Use a `LEFT_OUTER` lookup so non-matching source rows pass through with a null
  lookup key — `row2.<key> == null` then routes them to **inserts**, and
  `!= null` to **updates**. Refine the update filter with a change check, e.g.
  `row2.EmployeeId != null && !row1.Hash.equals(row2.Hash)`.
- Each output becomes its own `<outputTables expressionFilter=... activateExpressionFilter="true">`
  and routes to the matching target via a connection whose `metaname` is the
  output name.
- Sample: `Load_Employee_Delta_Router.json`.

## Runtime parameters — one file: context.properties

Job *generation* is driven by the JSON configs. Job *runtime* values (paths,
delimiters, DB file path, etc.) come from a single properties file that the
house wrapper loads at run time via its `tContextLoad` step:

```
C:/TOS_DI-V8.0.120250226/properties/context.properties
```
```properties
inDir=C:/.../TestData
outDir=C:/.../outbox/
SQLiteDBPath=C:/.../Chinook.db
delimiter=,
header=1
controlDir=C:/.../control        # add for watermark jobs
```

How it works:
- Each generated job declares its context parameters in the `.item`, and any
  `context.X` you reference in a component setting is **auto-declared** (so a
  source with `"DBNAME": "context.SQLiteDBPath"` adds `SQLiteDBPath`
  automatically).
- At run time the wrapper reads `context.properties` (its path is the
  `contextPath` context var) and loads every `key=value` into the matching
  context variable.

So to manage parameters you edit **one file** — `context.properties`. To use a
value in a job, reference `context.<Key>` in a setting, matching the key name
**exactly** (it is case-sensitive: `SQLiteDBPath`, not `sqliteDbPath`). Per-job
overrides can still be passed on the command line / by a parent job, which
override the file.

## Many DB connections (different hosts/creds)

`metadata/db_connections.json` is the single registry — one entry per database,
any engine. Context variables are **namespaced per connection**, so multiple
hosts never collide:

```json
{ "mysql_sales": { "url": "mysql+pymysql://u:p@sales-db.corp:3306/sales" },
  "oracle_hr":   { "url": "oracle+oracledb://u:p@hr-ora.corp:1521/?service_name=HR" } }
```
→ the generated job uses `context.mysql_sales_host`, `context.oracle_hr_host`, …
(never a shared `dbhost`). A preset/job just names the connection:
`"from": { "connection": "oracle_hr", "table": "EMPLOYEES" }`.

Manage the runtime values in one place — generate a properties stub
(pre-filled from the urls, passwords blank) and merge it into `context.properties`:
```
python scripts/connections.py            # list connections + their context vars
python scripts/connections.py --stub     # writes metadata/connections_context.properties
```
Adding a database = one registry entry + filling its vars. The url drives the
**schema fetch**; the namespaced context vars drive the **runtime connection**.

## File → Parquet, schema-agnostic, → S3

Read any file layout (no schema, header included) and land it as Parquet, then
push to S3 — driven by `schema_mode: "dynamic"` and an `s3` block:

```json
{
  "job_name": "Load_Files_To_Parquet",
  "schema_mode": "dynamic",
  "s3": { "bucket": "my-data-lake", "prefix": "raw/orders", "auth": "iam", "region": "us-east-1" },
  "components": [
    { "type": "tFileInputDelimited",  "role": "SOURCE", "name": "tFileInputDelimited_8",
      "settings": { "HEADER": "1" } },
    { "type": "tFileOutputParquet", "role": "TARGET", "name": "tFileOutputParquet_1",
      "settings": { "FILENAME": "context.stagingDir+\"/\"+((String)globalMap.get(\"tFileList_1_CURRENT_FILE\"))+\".parquet\"",
                    "COMPRESSION": "SNAPPY" } }
  ]
}
```

- `schema_mode: "dynamic"` → one Talend **Dynamic** column reads ANY structure
  (schema-drift proof, no mapping). `tFileList` iterates `context.inDir`; each
  file → one `.parquet` in `context.stagingDir`.
- The `s3` block adds a `tSystem` running `aws s3 cp <stagingDir> s3://<bucket>/<prefix>/ --recursive`,
  fired from `End_Stats` so it runs **only on success**.
- Auth defaults to the **IAM instance role** (no keys). `bucket`/`prefix`/`region`
  become context vars (`s3Bucket`/`s3Prefix`/`s3Region`) — overridable at runtime.
  Set `"auth": "profile", "profile": "name"` to use a named AWS profile.

Note: if classic-DI `tFileOutputParquet` rejects the Dynamic column on your
install, switch that job to `schema_mode: "infer"` (typed columns from a sample
header) → Parquet; everything else is identical.

## Auto-fetch a DB table's schema (live, no Talend needed)

A component can pull its column mapping straight from the database at
generation time — the script connects, reflects the table, and maps DB types to
Talend types. No need to define the table in Studio first.

1. Put credentials in `metadata/db_connections.json` (one place, out of the job
   configs):
   ```json
   { "mysql": { "url": "mysql+pymysql://user:pass@host:3306/db" } }
   ```
   Install the matching driver: `pip install pymysql | oracledb | pyodbc | psycopg2-binary`.
2. Point a component at the table:
   ```json
   { "type": "tMysqlInput", "role": "SOURCE", "name": "tMysqlInput_1",
     "schema_from_db": { "connection": "mysql", "table": "clients" } }
   ```

Resolution order (`schema_from_db.source`): `"auto"` (default) tries the **live
DB** first, then falls back to the **Talend repository metadata**
(`metadata/connections/*.item`, what Studio already retrieved); `"live"` forces
the DB; `"repo"` forces the offline repository read. So it works with or without
a reachable DB.

Inspect from the CLI:
```
python scripts/db_schema.py mysql            # live: list tables
python scripts/db_schema.py mysql clients    # live: show fetched schema
python scripts/repo_metadata.py mysql clients  # offline: from Studio's metadata
```

### DB query modes (AUTO / TABLE / CUSTOM)

A DB input with `schema_from_db` builds its SQL per `query_mode`:

| `query_mode` | Generated QUERY |
|--------------|-----------------|
| `AUTO` (default) | `SELECT <fetched columns> FROM table` |
| `TABLE` | `SELECT * FROM table` |
| `CUSTOM` | your `custom_sql` (schema still fetched from the table for mapping) |

```json
{ "type": "tSQLiteInput", "role": "SOURCE", "name": "tSQLiteInput_2",
  "schema_from_db": { "connection": "sqlite", "table": "Album" },
  "query_mode": "CUSTOM",
  "custom_sql": "SELECT AlbumId, Title, ArtistId FROM Album WHERE ArtistId = 1" }
```
An explicit `QUERY` in `settings` always wins. `custom_sql` may be a plain
string (auto-quoted) or a Java expression (`"... WHERE dt > "+context.runDate`).

## Reconciliation gate (trustworthy Autosys success/failure)

Add a `reconcile` block to fail the job — **non-zero JVM exit**, which Autosys/TAC
reads as failure — when rejects exceed a threshold:

```json
"reconcile": { "enabled": true, "max_rejects": 0, "exit_code": 1 }
```

- After `End_Stats`, a `RunIf(context.rejectRecordCount > context.maxRejects)` →
  `tDie` (`EXIT_JVM=true`, `CODE=exit_code`) with a message showing
  `src/tgt/reject`.
- `rejectRecordCount = src − tgt`, so this also catches **silent row loss** (not
  every source row reached the target), not just parser rejects.
- `maxRejects` is a context var (default from config) — relax the tolerance at
  runtime with `--context_param maxRejects=100` without a rebuild.

## Runtime knobs + run wrapper (Autosys/TAC)

Add a `runtime` block; the knobs become context vars (generation-time defaults)
and a `run_<job>.sh`/`.bat` wrapper is generated under `generated/run/`:

```json
"runtime": { "threads": 4, "commitEvery": 10000, "batchSize": 50000,
             "rowLimit": 0, "jvm_xmx": "2g", "jvm_xms": "512m" }
```

- `threads/commitEvery/batchSize/rowLimit/logLevel` → context vars
  (`threadCount`, `commitEvery`, …) overridable at run time.
- `run_<job>.sh` sets `JVM_XMS/XMX` and passes every knob + path as
  `--context_param` to the built job. **Autosys/cron** just sets env and calls it:
  ```
  JVM_XMX=4g THREADCOUNT=8 INDIR=/data/in OUTDIR=/data/out \
    ./run/run_Load_X.sh
  ```
- Point `JOB_HOME` at the unpacked Build-Job artifact. Override channels:
  env → `--context_param` (values), `JVM_XMX` (memory), rebuild (structure).

## Controlling component settings (quick reference)

Every Studio field is a Talend parameter you set in a component's `settings`
(key = the parameter NAME). List fields take the friendly option name
(`"COMPRESSION": "SNAPPY"`), resolved to the right value automatically.

Discover all options for any component:
```
python scripts/describe_component.py tFileInputDelimited        # basic
python scripts/describe_component.py tFileOutputParquet --all   # + advanced
```

Common keys:

| Studio field | settings key | Example value |
|---|---|---|
| File name / Stream | `FILENAME` | `context.inDir+"/f.csv"` |
| Field / Row separator | `FIELDSEPARATOR` / `ROWSEPARATOR` | `","` / `"\n"` |
| Header / Footer / Limit | `HEADER` / `FOOTER` / `LIMIT` | `1` / `0` / `1000` |
| CSV options + escape/enclosure | `CSV_OPTION` / `ESCAPE_CHAR` / `TEXT_ENCLOSURE` | `true` / `"\""` / `"\""` |
| Skip empty rows | `REMOVE_EMPTY_ROW` | `true` |
| Encoding | `ENCODING` | `"UTF-8"` |
| Trim all / Check date | `TRIMALL` / `CHECK_DATE` | `true` |
| Die on error | `DIE_ON_ERROR` | `true` |
| Include header (output) | `INCLUDEHEADER` | `true` |
| Append (output) | `APPEND` | `false` |
| Parquet compression | `COMPRESSION` | `SNAPPY` \| `GZIP` \| `UNCOMPRESSED` |
| Parquet file action | `FILE_ACTION` | `CREATE` \| `OVERWRITE` |
| DB table / query | `TABLE` / `QUERY` | `"orders"` / `"SELECT ..."` |
| Commit every N (DB out) | `COMMIT_EVERY` | `10000` |

For a **DB input** (`tMysqlInput`, `tOracleInput`, …) the `TABLE` and `QUERY`
are auto-built from the fetched columns (see query modes above). Any
`TABLE`/`QUERY` you set yourself wins.

Custom mapping still wins: if you put an explicit `schema` / `source_schema` /
`output_schema` in the job config, that is used as-is.

So a complete DB→file job is just:
```json
{ "job_name": "Load_Clients", "components": [
  { "type": "tMysqlInput", "role": "SOURCE", "name": "tMysqlInput_1",
    "schema_from_db": { "connection": "mysql", "table": "clients" } },
  { "type": "tFileOutputDelimited", "role": "TARGET", "name": "tFileOutputDelimited_8",
    "settings": { "FILENAME": "context.outDir+\"/clients.csv\"" } }
] }
```
The schema, the `SELECT`, and the source→target mapping are all generated.

### Per-output counts (how many inserts vs updates)

The End_Stats step now reports **every** output's row count. Each output target
exposes its count as `<component>_NB_LINE` in `globalMap`, and End_Stats prints
and stores them by label, e.g. for the router:

```
Source rows read : 1000
inserts rows : 120
updates rows : 340
```

and sets `globalMap.get("inserts_COUNT")`, `globalMap.get("updates_COUNT")`,
plus `context.srcRecordCount` / `context.tgtRecordCount` (sum of all outputs) /
`context.rejectRecordCount` (source − routed). Use those globalMap/context
values downstream (logging, a control table, email, etc.).

## Lookups / joins (multi-input tMap)

Add component(s) with `"role": "LOOKUP"` to join reference data in a tMap:

```json
{"type": "tFileInputDelimited", "role": "LOOKUP", "name": "tFileInputDelimited_4",
 "settings": {"FILENAME": "context.inDir+\"/department.csv\"", "HEADER": "1"},
 "join_type": "INNER_JOIN",
 "join_keys": [["DepartmentId", "DepartmentId"]],
 "schema": [ ...lookup columns... ]}
```

- `join_keys`: `[[main_column, lookup_column], ...]` (one entry per join key).
- `join_type`: `INNER_JOIN` (only matches) or `LEFT_OUTER` (keep all main rows).
- The main row is `row1`, lookups are `row2`, `row3`, ... — reference them in
  `output_schema` expressions, e.g. `"expression": "row2.DepartmentName"`.

This is the building block for delta/CDC-style jobs (compare a source against a
target lookup on the key, route inserts/updates).

## Samples included

- `Load_Customers_File.json` — file → file, schema inferred from `sample_customers.csv`
- `Load_Orders_DB_to_File.json` — `tMysqlInput` → file, explicit schema, custom SQL
- `Load_Customers_With_Transform.json` — file → **tMap** → file, computed `FullName`
- `Load_Customers_Audit.json` — file → file **with audit scaffolding**
- `Load_Employee_Join.json` — file + **lookup** file → tMap (inner join) → file

## Using the output in Studio

Copy the generated pair into your workspace process folder, then refresh the
Studio repository:

```
generated\<Job>_<ver>.item
generated\<Job>_<ver>.properties
   ->  ...\workspace\TalendCloud-908685576\TALENDCLOUD\process\
```

The generator scans that folder first so generated internal IDs never collide
with existing jobs.

## Notes / scope

- Covers the common ETL shape `SOURCE → [tMap] → TARGET`. Multi-input tMap
  lookups, joblets, and audit scaffolding (as in the older `V_*` templates) are
  not emitted by the generic path — extend `talend_job_builder.py` for those.
- Output XML is validated as well-formed. A live open in Talend Studio is the
  final confirmation; if Studio flags a component version mismatch, re-run
  `extract_components.py` against that exact install so versions line up.
- The older `generate_jobs_v1..v8.py` template-substitution scripts are
  unchanged and still work for the `V_*` templates.
```
