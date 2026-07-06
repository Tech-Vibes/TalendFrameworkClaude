# TalendFramework — Documentation

Start here. The framework generates Talend Standard jobs (`.item`/`.properties`)
from small JSON configs, deploys them to the Studio workspace, and emits run
scripts for Autosys/TAC.

## Read in this order

| Doc | For | What's inside |
|-----|-----|---------------|
| [RUNBOOK.md](RUNBOOK.md) | **operators / first-timers** | prerequisites, the 4-step pipeline, common tasks, running on Autosys, troubleshooting, every script at a glance |
| [ARCHITECTURE.md](ARCHITECTURE.md) | **developers** | how the framework works, anatomy of a generated job, the data models, why it's structured this way + diagrams |
| [../GENERIC_FRAMEWORK_README.md](../GENERIC_FRAMEWORK_README.md) | **config authors** | every config option with examples (schemas, delta, S3, runtime, reconcile, settings reference) |
| [../STANDARDIZATION_DESIGN.md](../STANDARDIZATION_DESIGN.md) | **planning** | the full automation blueprint + roadmap (what's built, what's next) |

## Double-click reading (no tools needed)

- **[TalendFramework_Docs.html](TalendFramework_Docs.html)** — all docs + diagrams in one file; open in any browser.
- **[TalendFramework_Docs.pdf](TalendFramework_Docs.pdf)** — printable/shareable, diagrams on the last pages.

Regenerate after editing the markdown: `py scripts\build_docs.py`.

## Diagrams

- [diagrams/pipeline.svg](diagrams/pipeline.svg) — how the framework links to Talend jobs (config → framework → Talend runtime).
- [diagrams/job_anatomy.svg](diagrams/job_anatomy.svg) — what a generated job does end to end (prejob → data flow → success/gate).

## 30-second mental model

```
metadata/jobs/<Job>.json   (you write this)
        │
        ▼  generate_jobs_generic.py + talend_job_builder.py  (uses component_catalog.json)
generated/<Job>.item + .properties   ← the only thing Talend consumes ("the seam")
        │
        ▼  deploy_jobs.py
Studio workspace /process/demo  →  Build Job  →  run on Autosys/TAC
```

- **Config** says *what* (source, target, schema, options).
- **Catalog** says *what's possible* (every component's real parameters).
- **Wrapper** says *house style* (prejob, stats, joblets) — constant across jobs.
- Values (paths, threads, memory, tolerances) flow in at run time via
  `context.properties` / `--context_param` / JVM env — no rebuild to retune.
