# TalendFramework — Architecture

How the framework is built, what a generated Talend job looks like end-to-end,
and how the two fit together. Diagrams are Mermaid (render on GitHub / VS Code /
most markdown viewers); SVG copies live in `docs/diagrams/`.

---

## 1. Big picture — framework ↔ jobs

The framework is a **code generator**. It turns config into Talend job files,
deploys them, and the Talend runtime executes them. Two worlds, one seam (the
`.item`/`.properties` files). Rendered diagrams: [`diagrams/pipeline.svg`](diagrams/pipeline.svg)
(this section) and [`diagrams/job_anatomy.svg`](diagrams/job_anatomy.svg) (§3).

```mermaid
flowchart LR
  subgraph DEV["Developer (config)"]
    CFG["metadata/jobs/&lt;Job&gt;.json"]
    DBC["metadata/db_connections.json"]
    CTX["context.properties (runtime values)"]
  end

  subgraph FW["TalendFramework (Python)"]
    EX["extract_components.py"]
    CAT[("component_catalog.json")]
    GEN["generate_jobs_generic.py + talend_job_builder.py"]
    DEP["deploy_jobs.py"]
  end

  subgraph TAL["Talend (runtime)"]
    WS["Studio workspace /process/demo"]
    BUILD["Build Job → standalone artifact"]
    RUN["run on Autosys / TAC"]
  end

  INSTALL["Talend install plugins (_java.xml)"] --> EX --> CAT
  CFG --> GEN
  DBC --> GEN
  CAT --> GEN
  GEN -->|".item / .properties"| DEP --> WS --> BUILD --> RUN
  CTX -. loaded at run time .-> RUN
  GEN -->|"run_&lt;Job&gt;.sh/.bat"| RUN
```

**The seam:** the framework's only output that Talend consumes is the pair of
`.item` (the job graph) + `.properties` (job identity). Everything Talend does
after that — build, run — is standard Talend.

---

## 2. Framework internals — scripts and data flow

```mermaid
flowchart TD
  INSTALL["Talend install\n(plugins/*/components/*_java.xml)"]
  EX["extract_components.py\nparse every component"]
  CAT[("metadata/component_catalog.json\n+ component_index.csv")]
  INSTALL --> EX --> CAT

  CFG["metadata/jobs/&lt;Job&gt;.json\n(source, target, schema, options)"]
  DRV["generate_jobs_generic.py\n(driver: resolve schema, query, runtime)"]
  DBLIVE["db_schema.py\n(live DB via SQLAlchemy)"]
  DBREPO["repo_metadata.py\n(offline: Talend repo metadata)"]
  BLD["talend_job_builder.py\n(core: nodes, tMap, wrapper, stats, S3, gate)"]
  WRAP["templates/scaffold_house.wrapper.item\n(harvested house scaffolding)"]

  CFG --> DRV
  CAT --> DRV
  DRV -->|schema_from_db| DBLIVE
  DBLIVE -. fallback .-> DBREPO
  DRV --> BLD
  WRAP --> BLD
  BLD --> OUT["generated/&lt;Job&gt;.item / .properties"]
  BLD --> RUNS["generated/run/run_&lt;Job&gt;.sh / .bat"]

  OUT --> DEP["deploy_jobs.py\n(backup, path fix, id-collision check)"]
  DEP --> WS["Studio workspace .../process/demo"]
  ST["selftest.py"] -. verifies .-> OUT
```

**Responsibilities (single-purpose scripts):**

| Script | Responsibility |
|--------|----------------|
| `extract_components.py` | Read the install → one JSON catalog of every component's params/defaults/connectors. The source of truth for "what a component is". |
| `talend_job_builder.py` | The engine. Build `.item` nodes from the catalog, the tMap, the house wrapper, stats, delta/router, watermark, S3, the reconcile gate, IDs, `.properties`, run scripts. |
| `generate_jobs_generic.py` | The driver. Loop configs; resolve schema (DB live/repo/infer/dynamic/explicit); build the query; apply defaults; call the builder. |
| `db_schema.py` / `repo_metadata.py` | Two ways to get a DB table's columns+types (live vs offline). |
| `deploy_jobs.py` | Safely place generated jobs into the workspace. |
| `describe_component.py` / `selftest.py` | Dev aids: discover options; regression-test all jobs. |

---

## 3. Anatomy of a generated Talend job (end-to-end)

Every job is wrapped in the **house scaffolding** (harvested once from the golden
job). The generated **data flow** is spliced into the middle; stats, S3, and the
gate hang off it. Example: a file→Parquet→S3 job with the reconcile gate.

```mermaid
flowchart TD
  subgraph PRE["Prejob (runs first)"]
    PJ["tPrejob_1"] --> CR["tFileInputDelimited_1\n(read context.properties)"] --> CL["tContextLoad_1\n(load context vars)"] --> BG["tJava_2 Begin_Stats\n(JobName, PID, start time, init totals)"] --> CU["cleanUpDir (tFileDelete)"]
  end

  subgraph FLOW["Data flow (GENERATED per job)"]
    FL["tFileList\n(iterate context.inDir)"] -->|Iterate| SRC["tFileInputDelimited\n(Dynamic column / typed)"] -->|row1| TGT["tFileOutputParquet\n(→ stagingDir, SNAPPY)"]
  end

  subgraph POST["On success"]
    ES["tJava_1 End_Stats\n(src/tgt/reject, status, duration)"]
    S3["tSystem\n(aws s3 cp → s3://bucket/prefix)"]
    GATE{"RunIf reject &gt; maxRejects?"}
    DIE["tDie\n(exit non-zero)"]
    OK["SUCCESS_FLOW / ERROR_TRACING\n(joblets)"]
  end

  PRE --> FLOW
  FL -. OnSubjobOk .-> ES
  TGT -. OnComponentOk .-> AC["tJava_4 accumulator\n(NB_LINE → SRC/LKP/TGT/REJECT_TOTAL)"]
  ES --> S3
  ES --> GATE -->|yes| DIE
  ES --> OK
```

**Runtime sequence:** prejob loads `context.properties` and stamps start stats →
the data flow reads/transforms/writes (and `tJava_4` accumulates row counts per
component) → on success `End_Stats` computes totals/status/duration, the S3 push
runs, and the reconcile gate fails the job (`tDie`, non-zero exit) if rejects
exceed the threshold.

**What varies vs. what's constant:**
- **Constant (the wrapper):** prejob, context-load, cleanup, Begin/End stats,
  joblets. Identical in every job — *only the `tJava_4` NB_LINE references change*.
- **Generated per job (the flow):** source → [tMap/lookups/router] → target(s),
  schema, connections, plus optional S3 push and reconcile gate.

---

## 4. The three data models

```mermaid
flowchart LR
  subgraph CATALOG["Component catalog (what CAN be built)"]
    C1["per component:\nparams, defaults, field types,\nlist items, connectors, returns"]
  end
  subgraph CONFIG["Job config (WHAT to build)"]
    C2["job_name, components[]\n(role/type/settings),\nschema_mode, delta, s3,\nruntime, reconcile"]
  end
  subgraph WRAPPER["House wrapper (HOW it's framed)"]
    C3["harvested scaffolding\nwith __FLOW__ markers +\n__SOURCE__/__TARGET__ tokens"]
  end
  C1 --> BUILD["talend_job_builder"]
  C2 --> BUILD
  C3 --> BUILD
  BUILD --> JOB[".item / .properties"]
```

- **Catalog** = the vocabulary (every component and its real parameters).
- **Config** = the sentence (this job: this source, this target, these options).
- **Wrapper** = the house style (prejob/stats/joblets) the sentence is spliced into.

---

## 5. Config reference (summary)

| Key | Meaning |
|-----|---------|
| `job_name`, `version`, `repository_path` | identity + repo folder |
| `wrapper` | house scaffolding (default `scaffold_house`; `false` = bare) |
| `components[]` | ordered: `role` ∈ SOURCE/LOOKUP/TRANSFORM/TARGET, `type`, `name`, `settings{}` |
| `schema_mode` | `dynamic` (schema-agnostic file) / `infer` / `db_auto` / `db_custom_sql` / `explicit` |
| `schema` / `source_schema` / `output_schema` | explicit columns |
| `schema_from_db` | `{connection, table, source}` → live/repo schema fetch |
| `query_mode` + `custom_sql` | AUTO / TABLE / CUSTOM SQL for DB inputs |
| `infer_schema_from` | sample file → inferred columns |
| `outputs[]` | multi-output router (each: `name`, `filter`, `columns`) |
| `delta_type` + `watermark` | comparison router or timestamp incremental |
| `s3` | `{bucket, prefix, auth, region}` → `aws s3 cp` push on success |
| `runtime` | `{threads, commitEvery, batchSize, rowLimit, jvm_xmx, jvm_xms}` → context vars + run script |
| `reconcile` | `{enabled, max_rejects, exit_code}` → fail on data loss |

Full examples: `GENERIC_FRAMEWORK_README.md`. Standardization roadmap:
`STANDARDIZATION_DESIGN.md`.

---

## 6. Why it's structured this way

- **Catalog-driven, not template-per-pattern:** one catalog covers all 1,036
  components, so any source/target works without a new template.
- **Wrapper harvested once:** the house standards live in one real golden job;
  change it once, re-harvest, every job updates.
- **Config-only onboarding:** a new job is a small JSON file; the engine and
  catalog are untouched.
- **Generation-time default + runtime override everywhere:** structure is fixed
  at generation; values flow through `context.properties` / `--context_param` /
  JVM env, so Autosys/TAC retune without a rebuild.
