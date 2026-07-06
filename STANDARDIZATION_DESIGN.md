# Standardization & Full-Automation Design

The control model and the knobs the framework should expose, so a developer
controls everything at **generation time** and can **override at runtime**.

## 0. The core principle: generation-time default + runtime override

Every tunable has two layers:

| Layer | Where | Mechanism |
|-------|-------|-----------|
| **Generation-time default** | the job config JSON | baked into the `.item` (context default value, component setting, job param) |
| **Runtime override** | `context.properties` / `--context_param key=val` / JVM flag | Talend context load (already wired via the wrapper) or the run script |

Rule: anything a developer might tune becomes a **context variable** with a
default set at generation. The wrapper's `tContextLoad` already reloads
`context.properties` at run time, so overrides need no rebuild. Job-structure
choices (Parquet vs CSV, dynamic vs typed, partitioned vs serial) are fixed at
generation; *values* (paths, batch size, threads, Xmx) are overridable at run.

---

## 1. Schema generation strategy (per job)

`schema_mode` in the config picks how columns are resolved:

| `schema_mode` | Source/Target | How |
|---------------|---------------|-----|
| `dynamic` | FILE | One Talend **Dynamic** column — reads ANY structure incl. header, no mapping. Best for file→Parquet pass-through. |
| `infer` | FILE | Read a sample file header, guess types (current `infer_schema_from`). |
| `db_auto` | DB | Fetch fields+types live from the DB; auto-build `SELECT` + mapping (current `schema_from_db`). |
| `db_custom_sql` | DB | Developer supplies SQL; schema fetched from the table (or declared) for the downstream mapping. |
| `explicit` | any | Columns written by hand in the config (full custom control). |

### 1a. File → Parquet, schema-agnostic
- Source: `tFileInputDelimited` with a single **Dynamic** column (`USE_EXISTING_DYNAMIC`/`DYNAMIC`), `HEADER=1` → reads every field + header regardless of layout.
- Target: **`tFileOutputParquet`** (present in your install), pass-through.
- No column mapping needed → handles schema drift automatically.
- Knobs: `compression` (snappy/gzip/none), target dir, partition-by column(s).

### 1b. DB → auto SQL + mapping
- `db_auto`: fetch columns, build `SELECT col1,... FROM table`, map by name (built).
- `query_mode`: `AUTO` (build SELECT) | `TABLE` (component does SELECT *) | `CUSTOM` (developer SQL).
- `custom_sql`: free SQL (joins, WHERE, hints). Schema still fetched from the
  base table (or `explicit`) so the tMap/output mapping is correct.

---

## 2. Batching (defined dynamically at runtime)

| Strategy | Use | How |
|----------|-----|-----|
| **File batches** | many files | `tFileList` iterates `inDir`; one batch = one file (built). |
| **Key-range batches** | large DB table | `WHERE key BETWEEN context.batchStart AND context.batchEnd`; loop the ranges. |
| **Batch list at runtime** | arbitrary partitions | Read a batch list (dates/ids/partitions) from a control table or a file with `tFileInputDelimited`→`tFlowToIterate`, run the flow per batch. |
| **Commit-every-N** | DB writes | `COMMIT_EVERY = context.commitEvery` on `tDBOutput` (chunked commits). |

Runtime control: `batchSize`, `commitEvery`, `batchStart/End`, or a
`batchListQuery` are context vars — set defaults at generation, override at run.

---

## 3. Parallelism / threads

| Mechanism | Scope | Knob |
|-----------|-------|------|
| Job multi-thread (`MULTI_THREAD_EXECATION`) | independent subjobs | on/off at generation |
| **`tParallelize`** | run N subjobs concurrently | wire at generation |
| `tFileList` parallel iterate | per-file parallelism | thread count on the ITERATE link |
| **`tPartitioner` / `tCollector`** | partitioned row parallelism within a flow | partition count |

Expose `threads` (default at generation) as `context.threadCount`; the iterate
link / partitioner reads it → overridable at runtime.

---

## 4. JVM allocation

JVM memory is a **run-script / build** setting, not part of the dataflow.
- Generation-time default: emit `Xms`/`Xmx` into the job's run config and into a
  generated run wrapper (`run_<job>.bat`/`.sh`) as `-Xmx${JVM_XMX}`.
- Runtime override: the run script reads `JVM_XMX`/`JVM_XMS` env vars (or
  `--context_param`), so ops can bump memory without a rebuild.
- Also expose `-XX` GC flags, `-Dfile.encoding`, and `--context_param` passthrough.

---

## 5. Target write modes

- **File**: `format` (csv | parquet | json), `write_mode` (overwrite | append),
  `compression`, `includeHeader`, `delimiter`, `encoding`.
- **DB**: `data_action` (INSERT | UPDATE | UPSERT/"insert or update" | DELETE),
  `table_action` (NONE | CREATE | TRUNCATE | DROP_CREATE), `commitEvery`,
  `batchSize`, `useExistingConnection`.

---

## 6. Error / reject handling (recommended standard)

- **Reject flow**: every input/tMap/output reject → a `reject` output (file or
  table) with `errorCode`/`errorMessage` (already in the schemas).
- **`tLogCatcher` + `tDie`/`tWarn`**: route runtime errors to an error table/log;
  `dieOnError` configurable.
- Row counts + reject count already captured in the stats; reconcile
  `src == tgt + reject` and fail the job if it doesn't (data-integrity gate).

---

## 7. Audit / run-control table (the "later" item)

A single control table per environment:
`job_name, run_id, start_ts, end_ts, src_count, tgt_count, reject_count, status, watermark, error_desc`.
- Begin step inserts a row (status=RUNNING) and reads the last watermark.
- End step updates counts/status and writes the new watermark.
- Replaces the file/parameter watermark store with one swap.

---

## 8. What I'd add to be more robust (gaps)

1. **Connections via context, never hardcoded** — host/port/db/user as context
   vars; password from an encrypted context or a secrets store (not in `.item`).
2. **Schema drift** — `dynamic` mode for files; for DB, re-fetch on each gen and
   diff/alert when columns change.
3. **Restartability** — watermark / control-table checkpoint so a re-run resumes.
4. **Retry on transient failure** — wrap connect/IO in a bounded retry (tLoop).
5. **Notifications** — on failure, `tSendMail` (config: recipients).
6. **Validation/reconciliation** — count + optional checksum source vs target;
   gate on mismatch.
7. **Idempotency** — truncate-load or upsert so re-runs don't duplicate.
8. **Encoding / locale / date-pattern** standardized and per-job overridable.
9. **Naming & layout standards** — component unique names, job names, repo
   folders, context groups — one convention enforced by the generator.
10. **Logging** — log4j level as context; structured run log to file/table.
11. **Secrets** — never write plaintext passwords; use Talend encrypted context
    or pull from a vault at runtime.
12. **Dry-run / row-limit** — `context.rowLimit` to test a job on N rows.
13. **One config registry** — a single tabular/JSON registry of all jobs
    (replaces the scattered per-job files + the old CSVs) as the entry point.

---

## 9. Proposed unified config (illustrative)

```json
{
  "job_name": "Load_X",
  "wrapper": "scaffold_house",

  "schema_mode": "db_auto | dynamic | infer | explicit | db_custom_sql",

  "runtime": {
    "threads": 4,            "jvm_xmx": "2g",  "jvm_xms": "512m",
    "batchSize": 10000,      "commitEvery": 5000,
    "rowLimit": 0,           "logLevel": "INFO"
  },

  "source": { "type": "tMysqlInput", "connection": "mysql", "table": "orders",
              "query_mode": "AUTO|TABLE|CUSTOM", "custom_sql": "..." },

  "target": { "type": "tFileOutputParquet", "format": "parquet",
              "write_mode": "overwrite", "compression": "snappy",
              "partition_by": ["country"] },

  "error": { "reject_to": "file|table", "die_on_error": false,
             "notify": ["ops@x.com"] },

  "delta": { "type": "comparison|watermark", "...": "..." },

  "audit": { "control_table": "etl_run_control" }
}
```

Everything in `runtime` is emitted as a **context var with that default** and is
overridable from `context.properties` / `--context_param` / env at run time.

---

## 9b. Parquet → S3 (the real options in classic DI)

`tFileOutputParquet` (classic DI) writes Parquet to a **local/filesystem path
only** (params: FILENAME, COMPRESSION). The native S3 connectors here are
**TCK/tacokit** components (`tck.aws.s3`) which use a different definition
format and are **not in the component catalog** (it parses classic `_java.xml`).
So there are three ways to land Parquet in S3:

| Option | Pattern | Trade-off |
|--------|---------|-----------|
| **A. Stage + CLI push** (recommended now) | `... → tFileOutputParquet` (local staging) → `tSystem` runs `aws s3 cp staging s3://bucket/prefix --recursive` (or the Autosys next step does it) | Works today, robust, IAM-role creds, orchestration-friendly. No TCK emit needed. |
| B. Native TCK S3 | `tFileOutputParquet` + TCK S3 connector | Needs the generator to emit **TCK components** (new node format + a TCK catalog reader) — a build item. |
| C. Spark/bigdata | `tFileOutputParquet` + `tS3Configuration` in a **Big Data Batch** job (s3://) | Different job type (Spark), heavier; only if you move to bigdata. |

Recommendation: **Option A** — Talend writes Parquet to a staging dir, then
`aws s3 cp` (via `tSystem` post-step or the Autosys chain). Credentials via
**IAM instance role** (no keys in configs). `partition_by` becomes the S3 key
prefix (`s3://bucket/table/dt=YYYY-MM-DD/`). Add TCK support (Option B) later if
you want fully Talend-native S3.

DB targets: `tDBOutput`/bulk-exec (`tRedshiftOutputBulkExec` style) with
`data_action`/`commitEvery` as in §5.

## 9c. Orchestration: TAC / Autosys via APIs

Jobs are **built to standalone artifacts**, then triggered externally:

1. **Build headlessly** — Talend **CommandLine** (`talendcli buildJob ... --target …`)
   or Maven (CI/CD) turns the generated `.item` into a runnable zip with
   `run.sh`/`run.bat`. The framework can emit the build command per job.
2. **Run script accepts overrides** — the generated `run.sh` takes
   `--context_param key=value` for any context var, and JVM via the script's
   `-Xmx`/env. So **Autosys** calls `run.sh --context_param inDir=... --context_param threadCount=8`
   and sets `JVM_XMX` — all runtime, no rebuild.
3. **TAC** — deploy the artifact to TAC/Nexus and trigger via TAC's MetaServlet
   REST API (execute task, pass context params); poll status via API.
4. **Autosys** — a JIL job runs `run.sh` (or curls the TAC API); the job's exit
   code + the reconciliation gate (§6) drive success/failure for the schedule.

So the override channels are exactly: `--context_param` (values), `JVM_XMX` env
(memory), and the artifact rebuild (structure). The framework should generate,
per job: the **build command** and a **run wrapper** documenting its context
params and JVM knobs.

## 10. Suggested build order

1. File→Parquet dynamic-schema pattern (biggest "irrespective of schema" win).
2. DB query modes (AUTO/TABLE/CUSTOM) + custom SQL.
3. Runtime knobs as context vars (threads, commitEvery, batchSize, rowLimit, Xmx)
   + a generated `run_<job>.sh/.bat` honoring JVM + context overrides.
4. Reject/error standard + reconciliation gate.
5. Audit/run-control table (folds in the watermark).
6. One config registry as the single entry point; retire the old CSV system.
