# Enterprise Hardening — Review & Changes

A review of the framework for enterprise automation, and what was implemented in
response. Status as of this pass: **selftest 16/16, unit tests green, ruff +
mypy clean, packaged & CI-ready.**

## Scorecard (after)

| Area | Before | After |
|------|--------|-------|
| Core generation (deterministic ids, structural validation) | Strong | Strong |
| Config discoverability (presets, registry, scaffolder) | Strong | Strong |
| Secrets management | Plaintext passwords in `db_connections.json` | `${ENV}` interpolation, lazy per-connection, example file, gitignored |
| Exit-code correctness | Batch returned 0 even on failure | Non-zero on any failure; `--fail-fast`; deploy blocks id collisions |
| Logging / observability | 100+ `print()`, no run id | Central `logging` (console + `logs/<date>/run_<id>.log`) |
| Audit trail | None | JSON run manifest per run (user/host/env/time + config SHA-256 + per-job result) |
| Reproducibility | No pinning | `requirements*.txt` pinned, `pyproject.toml`, Python range |
| Packaging | `python scripts/x.py` | Console entry points `talend-gen/deploy/registry/extract` |
| Environment separation | Single config | `--env` / `TALEND_ENV` + `metadata/env/<env>.json` overlay |
| Quality gates | None | ruff (lint+format), mypy, pytest, pre-commit, GitHub Actions CI |
| SCM | Not a repo | `git` repo, `.gitignore`, `.gitattributes` |
| Tests | Smoke test coupled to live catalog | Decoupled fixtures + unit tests for pure functions |

## What changed (by file)

- **`scripts/framework_paths.py`** — central config: env resolution
  (`TALEND_ENV` + overlay), `expand_env()` (`${VAR}` / `${VAR:-default}`),
  `load_connections()` (lazy secrets), `connection_url()` (point-of-use expand),
  `use_env()` / `reload()`. Dynamic globals are statically typed.
- **`scripts/obs.py`** (new) — `setup_logging()` (run id, console + file),
  `get_logger()`, `RunManifest` (audit JSON with config hashes). Type-hinted.
- **`scripts/generate_jobs_generic.py`** — logging + manifest + `--env` +
  `--fail-fast`; **non-zero exit** when any job fails; carries each spec's
  source-config path into the manifest.
- **`scripts/deploy_jobs.py`** — logging + manifest + `--env`; **refuses id
  collisions** unless `--allow-collision`; non-zero exit on failure.
- **`scripts/db_schema.py` / `presets.py` / `connections.py`** — read the
  registry through the central loader (secrets handled in one place).
- **`metadata/db_connections.json`** — secrets replaced with `${ENV}`;
  **`db_connections.example.json`** added; real file gitignored.
- **`metadata/env/prod.json.example`** — environment overlay template.
- **`pyproject.toml`, `requirements*.txt`** — pinned deps, packaging, entry
  points, ruff/mypy/pytest/coverage config.
- **`.gitignore`, `.gitattributes`, `.pre-commit-config.yaml`,
  `.github/workflows/ci.yml`** — SCM + quality gates.
- **`tests/unit/`** — pytest for `expand_env`, `validate`, `row_to_cfg`,
  the `enabled` gate, manifest tallies, type inference.

## Verified

- Generated `.item` XML is **byte-identical** before/after the refactor (the
  formatter and module changes did not alter output).
- Success path exits 0; a job that fails exits 1; deploy with a collision exits 3.
- `talend-gen --help` runs via the installed console entry point.

## Monolith split (done, test-guarded)

The independent leaf sections of `talend_job_builder.py` were extracted into a
**`tjbuild/`** package (`datatypes`, `ids`, `schema`, `runscripts`, `validate`),
each with its own unit tests (`tests/unit/test_tjbuild.py`). The builder imports
and re-exports them, so `import talend_job_builder as tjb` and all `tjb.*`
references are unchanged. Result: `talend_job_builder.py` 1753 → 1469 lines;
**generated `.item` XML is byte-identical** before/after; selftest 16/16.

The tightly-coupled XML assembly core (nodes, tMap, flow, wrapper, stats,
assembly) deliberately stays together — splitting it further is high-churn for
little gain. If needed later, pull out one bounded section at a time; the
selftest (exact-XML assertions) guards every step.

## Day-to-day (enterprise operators)

```
# one-time
python -m venv venv
venv/Scripts/python -m pip install -e ".[dev]"     # installs + console commands

# per environment (Autosys/TAC sets these)
set TALEND_ENV=prod
set SALES_USER=...   set SALES_PASS=...             # secrets via env, never in repo

# build + deploy a flagged batch
talend-registry compile
talend-gen --enabled-only --env prod               # non-zero exit on any failure
talend-deploy --env prod                           # refuses id collisions

# every run leaves:  logs/<date>/run_<id>.log  and  generated/manifests/manifest_<id>.json
```

CI runs `ruff check`, `ruff format --check`, and `pytest tests/unit` on every
push/PR. The Studio integration smoke test (`scripts/selftest.py`) runs locally
(it needs a Talend install).
