"""
Generic Talend Job Generator (config-driven, any source -> any target)
======================================================================

What it does
------------
You declare a job in a small JSON config: a job name, a SOURCE component, a
TARGET component (optionally a tMap in between), and a schema. The generator
builds a complete Talend .item + .properties from scratch using the real
component definitions catalogued from your Talend install.

  - Works for ANY catalogued component (tFileInputDelimited, tMysqlInput,
    tOracleOutput, tFileInputExcel, tRESTClient, ...): the node is built from
    the installed component's actual parameter list and defaults.
  - Source -> Target columns are auto-mapped by name.
  - If you add a tMap, the mapping (and any per-column expression) is generated.
  - If you omit the schema and point the source at a real delimited file on
    disk, the schema is inferred from the file header (+ light type guessing).

Minimal config example (metadata/jobs/Load_Customers.json)
----------------------------------------------------------
{
  "job_name": "Load_Customers",
  "version": "0.1",
  "components": [
    {"type": "tFileInputDelimited",  "role": "SOURCE", "name": "tFileInputDelimited_1",
     "settings": {"FILENAME": "context.inDir+\\"/customers.csv\\"", "FIELDSEPARATOR": "\\",\\"", "HEADER": "1"},
     "infer_schema_from": "C:/data/customers.csv"},
    {"type": "tFileOutputDelimited", "role": "TARGET", "name": "tFileOutputDelimited_1",
     "settings": {"FILENAME": "context.outDir+\\"/customers_out.csv\\""}}
  ]
}

Run
---
  python scripts/generate_jobs_generic.py                 # all configs in metadata/jobs/
  python scripts/generate_jobs_generic.py metadata/jobs/Load_Customers.json
  python scripts/generate_jobs_generic.py --no-collision  # skip workspace id scan
"""

import argparse
import copy
import csv
import json
import sys
from pathlib import Path

import db_schema
import framework_paths as fp
import obs
import presets
import repo_metadata
import talend_job_builder as tjb
import template_mode
import validate_config

BASE = fp.BASE
CATALOG = fp.CATALOG
JOBS_DIR = fp.JOBS_DIR
OUTPUT_DIR = fp.OUTPUT_DIR

# Every job gets the house scaffolding wrapper (prejob, context-load, cleanup,
# begin/end stats, joblets) by default. A config opts out with "wrapper": false,
# or chooses a different one with "wrapper": "<name>". An explicit
# "scaffolding": "audit" is also honored instead of the wrapper.
DEFAULT_WRAPPER = "scaffold_house"

# Studio workspace process folder - scanned so generated ids never collide.
WORKSPACE_PROCESS = fp.WORKSPACE_PROCESS


# ============================================================
# Schema inference from a sample delimited file
# ============================================================


def guess_type(values):
    """Guess a Talend id_* type from a handful of sample string values."""
    seen = [v for v in values if v not in ("", None)]
    if not seen:
        return "id_String"

    def all_match(pred):
        return all(pred(v) for v in seen)

    def is_int(v):
        try:
            int(v)
            return True
        except ValueError:
            return False

    def is_float(v):
        try:
            float(v)
            return True
        except ValueError:
            return False

    if all_match(lambda v: v.strip().lower() in ("true", "false")):
        return "id_Boolean"
    if all_match(is_int):
        # Long if any value exceeds 32-bit range.
        if any(abs(int(v)) > 2_147_483_647 for v in seen):
            return "id_Long"
        return "id_Integer"
    if all_match(is_float):
        return "id_BigDecimal"
    return "id_String"


def infer_schema_from_file(path, delimiter=",", sample_rows=50):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"infer_schema_from file not found: {path}")

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle, delimiter=delimiter)
        try:
            header = next(reader)
        except StopIteration as err:
            raise ValueError(f"Sample file is empty: {path}") from err
        rows = []
        for i, row in enumerate(reader):
            if i >= sample_rows:
                break
            rows.append(row)

    columns = []
    for col_idx, raw_name in enumerate(header):
        name = (raw_name or f"column{col_idx}").strip() or f"column{col_idx}"
        col_values = [r[col_idx] for r in rows if col_idx < len(r)]
        ctype = guess_type(col_values)
        length = max([len(str(v)) for v in col_values] + [10])
        columns.append(
            {
                "name": name,
                "type": ctype,
                "length": length,
                "precision": 0,
                "key": col_idx == 0,
                "nullable": col_idx != 0,
            }
        )
    return columns


def _fetch_db_schema(db):
    """Fetch a table schema from the live DB; fall back to the Talend repository
    metadata if the DB is not configured/reachable. `db` = {connection, table}."""
    conn, table = db["connection"], db["table"]
    source = db.get("source", "auto")  # "live" | "repo" | "auto"
    if source != "repo":
        # Fall back to repo metadata only for connect/driver/config problems
        # (incl. an unset ${SECRET} for this connection); let programming errors
        # surface instead of being silently swallowed.
        from sqlalchemy.exc import SQLAlchemyError

        fallback_errors = (
            SQLAlchemyError,
            OSError,
            KeyError,
            FileNotFoundError,
            ModuleNotFoundError,
            fp.ConfigError,
        )
        try:
            cols = db_schema.read_table_schema(conn, table, schema=db.get("schema"))
            print(f"  Fetched {len(cols)} columns LIVE from DB {conn}.{table}")
            return cols
        except fallback_errors as error:
            if source == "live":
                raise
            # A framework-defined JDBC connection lives in db_connections.json, NOT
            # in the Studio repository — so the repo fallback can't find it and
            # would fail with a misleading "connection not found". Give the real
            # cause (usually jaydebeapi/Java missing, or the wrong interpreter).
            cfg = fp.load_connections(expand=False).get(conn, {})
            if isinstance(cfg, dict) and isinstance(cfg.get("jdbc"), dict):
                raise RuntimeError(
                    f"JDBC schema fetch for '{conn}.{table}' failed ({type(error).__name__}: {error}). "
                    "This is a JDBC connection - live fetch needs jaydebeapi + Java, and there is no "
                    "Studio-repository fallback for it. Fix: run with the project venv "
                    r"(venv\Scripts\python.exe scripts\generate_jobs_generic.py ...) or the 'talend-gen' "
                    'command, ensure `pip install -e ".[jdbc]"` and Java is on PATH. Run talend-doctor to check.'
                ) from error
            print(f"  Live DB fetch unavailable ({type(error).__name__}); using Talend repository metadata")
    cols = repo_metadata.read_table_schema(conn, table)
    print(f"  Fetched {len(cols)} columns from repository metadata {conn}.{table}")
    return cols


def _component_schema(comp):
    """Resolve one component's schema from a DB connection or a sample file."""
    db = comp.get("schema_from_db")
    if db:
        return _fetch_db_schema(db)
    sample = comp.get("infer_schema_from")
    if sample:
        cols = infer_schema_from_file(sample, delimiter=comp.get("infer_delimiter", ","))
        print(f"  Inferred {len(cols)} columns from {sample}")
        return cols
    return None


def _as_sql_literal(sql):
    """Turn a SQL string into a Java string expression unless it already is one
    (starts with a quote or references a context var)."""
    s = str(sql).strip()
    if s.startswith('"') or s.startswith("context.") or s.startswith("&quot;"):
        return s
    return '"' + s + '"'


# Components that are in the classic catalog but whose RUNTIME uses Talend's
# TCK (tacokit) properties model. Studio loads them via ComponentProperties, so a
# classic elementParameter .item makes it throw
# "java.lang.String cannot be cast to ComponentProperties" and the job won't open.
# We can't emit working jobs for these without a TCK writer — fail loudly instead
# of producing a broken job. (JDBC connections still work for SCHEMA FETCH.)
TCK_COMPONENTS = {
    "tJDBCInput",
    "tJDBCOutput",
    "tJDBCRow",
    "tJDBCConnection",
    "tJDBCClose",
    "tJDBCCommit",
    "tJDBCRollback",
    "tJDBCSP",
    "tJDBCBulkExec",
}


def _jdbc_source(spec):
    """The jdbc config dict if this job's SOURCE uses a JDBC connection, else None.
    JDBC source jobs are built via the TCK writer (real JDBCConnection/JDBCInput)."""
    for c in spec.get("components", []):
        if str(c.get("role", "")).upper() == "SOURCE":
            db = c.get("schema_from_db") or {}
            cfg = fp.load_connections().get(db.get("connection"), {})
            if isinstance(cfg, dict) and isinstance(cfg.get("jdbc"), dict):
                return cfg["jdbc"]
    return None


def _check_tck_components(spec):
    """Refuse to generate a job that uses a TCK-runtime component (would not open
    in Studio). Raises ValueError with guidance."""
    bad = sorted({c.get("type") for c in spec.get("components", []) if c.get("type") in TCK_COMPONENTS})
    if bad:
        raise ValueError(
            f"component(s) {bad} use Talend's TCK runtime — a classic-format job "
            "won't open (String->ComponentProperties cast error). Use a native "
            "classic component (tMysqlInput/tOracleInput/tSQLiteInput/tPostgresqlInput/"
            "...) for job generation; JDBC connections are supported for SCHEMA FETCH only."
        )


def _warn_unknown_settings(spec, catalog):
    """Warn when a component setting isn't a real parameter of that component
    (it would be silently ignored — e.g. DBPATH on tSQLiteInput)."""
    if catalog is None:
        return
    for comp in spec.get("components", []):
        cat = catalog.get(comp["type"])
        if not cat:
            continue
        params = {p["name"] for p in cat["parameters"]} | {"CONNECTION_FORMAT"}
        for key in comp.get("settings", {}):
            if key.split(":")[0] not in params:
                print(
                    f"  WARNING: {comp.get('name')}: setting '{key}' is not a parameter "
                    f"of {comp['type']} — it will be ignored. "
                    f"(see: python scripts/describe_component.py {comp['type']})"
                )


def _wire_runtime_knobs(spec, catalog):
    """Apply the runtime knobs to the components that support them, as context
    vars (so they stay overridable). Only acts when the component actually has
    the parameter, and never overrides a value the developer set.

      rowLimit (>0) -> SOURCE input LIMIT      (0 = unlimited, so left unset)
      commitEvery   -> DB output COMMIT_EVERY
      batchSize     -> DB output BATCH_SIZE / NB_LINE_PER_BATCH
    """
    rt = spec.get("runtime", {})
    if not rt or catalog is None:
        return
    for comp in spec["components"]:
        cat = catalog.get(comp["type"], {})
        params = {p["name"] for p in cat.get("parameters", [])}
        settings = comp.setdefault("settings", {})
        role = str(comp.get("role", "")).upper()

        if rt.get("rowLimit") and role == "SOURCE" and "LIMIT" in params and "LIMIT" not in settings:
            settings["LIMIT"] = "context.rowLimit"
        if "commitEvery" in rt and "COMMIT_EVERY" in params and "COMMIT_EVERY" not in settings:
            settings["COMMIT_EVERY"] = "context.commitEvery"
        if "batchSize" in rt:
            for pname in ("BATCH_SIZE", "NB_LINE_PER_BATCH", "BATCH_SIZE_VALUE"):
                if pname in params and pname not in settings:
                    settings[pname] = "context.batchSize"
                    if "USE_BATCH_SIZE" in params:  # batch size only applies when enabled
                        settings.setdefault("USE_BATCH_SIZE", "true")
                    break


def _autofill_db_query(comp, cols, catalog):
    """For a DB input component, set TABLE and build the QUERY per `query_mode`:
      AUTO   -> SELECT <fetched columns> FROM table   (default)
      TABLE  -> SELECT * FROM table
      CUSTOM -> the developer's `custom_sql` (schema still from the table)
    An explicit QUERY in settings always wins.
    """
    if catalog is None or tjb.component_kind(comp["type"], catalog) != "DB":
        return
    table = comp["schema_from_db"]["table"]
    mode = str(comp.get("query_mode", "AUTO")).upper()
    settings = comp.setdefault("settings", {})
    settings.setdefault("TABLE", f'"{table}"')

    if "QUERY" in settings:
        print(f"  Query mode: explicit QUERY kept for {comp['name']}")
        return
    if mode == "CUSTOM":
        sql = comp.get("custom_sql")
        if not sql:
            raise ValueError(f"query_mode CUSTOM needs `custom_sql` for {comp['name']}")
        settings["QUERY"] = _as_sql_literal(sql)
        print(f"  Query mode CUSTOM for {comp['name']}")
    elif mode == "TABLE":
        settings["QUERY"] = f'"SELECT * FROM {table}"'
        print(f"  Query mode TABLE (SELECT *) for {comp['name']}")
    else:
        col_list = ", ".join(c["name"] for c in cols)
        settings["QUERY"] = f'"SELECT {col_list} FROM {table}"'
        print(f"  Query mode AUTO for {comp['name']} ({len(cols)} columns)")


def resolve_schema(spec, catalog=None):
    """Auto-fetch column mappings the user didn't write by hand.

    A component can declare `schema_from_db: {connection, table}` (live DB or
    Talend repository metadata) or `infer_schema_from: <file>`. The resolved
    schema is placed by role: SOURCE -> source/shared schema, LOOKUP -> that
    component's schema, TARGET -> output schema. For DB inputs the TABLE + SELECT
    QUERY are auto-built from the fetched columns. When a tMap is present and no
    output schema is given, an auto pass-through mapping (row1.<col>) is built.
    """
    # Dynamic (schema-agnostic) mode: one Talend Dynamic column reads ANY file
    # layout (incl. header) and passes straight through to the target (e.g.
    # Parquet) with no per-column mapping — handles schema drift for free.
    if str(spec.get("schema_mode", "")).lower() == "dynamic" and not spec.get("schema"):
        spec["schema"] = [
            {
                "name": spec.get("dynamic_column", "dynamicRow"),
                "type": "id_Dynamic",
                "length": 100,
                "precision": 0,
                "key": False,
                "nullable": True,
            }
        ]
        print("  Dynamic schema mode: single id_Dynamic column (schema-agnostic)")

    has_tmap = any(c.get("role", "").upper() == "TRANSFORM" for c in spec["components"])

    for comp in spec["components"]:
        role = comp.get("role", "").upper()
        cols = _component_schema(comp)
        if not cols:
            continue
        if comp.get("schema_from_db") and role in ("SOURCE", "LOOKUP"):
            _autofill_db_query(comp, cols, catalog)
        if role == "SOURCE":
            if has_tmap:
                spec.setdefault("source_schema", cols)
            else:
                spec.setdefault("schema", cols)  # shared source+target (auto-map by name)
        elif role == "LOOKUP":
            comp.setdefault("schema", cols)
        elif role == "TARGET":
            spec.setdefault("output_schema", cols)

    # Auto pass-through output mapping for a tMap when none was given.
    if has_tmap and not spec.get("output_schema") and spec.get("source_schema"):
        spec["output_schema"] = [dict(c, expression=f"row1.{c['name']}") for c in spec["source_schema"]]
        print(f"  Auto-mapped {len(spec['output_schema'])} output columns (row1.* pass-through)")
    return spec


# ============================================================
# Config loading
# ============================================================


def _enabled_value(cfg):
    """The job's `enabled` flag as a tri-state: True / False / None (unset).
    Accepts booleans or strings (y/yes/true/1/on vs n/no/false/0/off)."""
    v = cfg.get("enabled")
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("y", "yes", "true", "1", "on")


def _should_generate(cfg, enabled_only):
    """Whether a job should be generated, given the `enabled` flag and mode.

    enabled: false        -> never generate (parked job)
    --enabled-only set     -> generate ONLY when enabled is explicitly true
    default (no switch)    -> generate everything except explicitly-disabled
    """
    val = _enabled_value(cfg)
    if val is False:
        return False
    return (not enabled_only) or (val is True)


def load_specs(paths, catalog=None, enabled_only=False):
    """Load configs, honour the `enabled` flag, VALIDATE them with clear errors,
    expand any `preset` into a full spec, and validate the result. Invalid or
    disabled configs are skipped (reported). Returns (specs, skipped_names)."""
    specs, skipped = [], []
    for path in paths:
        path = Path(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            print(f"  SKIP {path.name}: invalid JSON — {e}")
            continue
        for cfg in data if isinstance(data, list) else [data]:
            label = cfg.get("job") or cfg.get("job_name") or path.name
            if not _should_generate(cfg, enabled_only):
                reason = "enabled flag off" if enabled_only else "enabled: false"
                print(f"  skip {label}: disabled ({reason})")
                skipped.append(label)
                continue
            errors = validate_config.validate(cfg, catalog)
            if errors:
                print(f"  SKIP {label}: config invalid")
                for e in errors:
                    print(f"     - {e}")
                continue
            spec = presets.expand(cfg) if cfg.get("preset") else cfg
            if cfg.get("preset"):  # re-validate the expanded full spec
                errors = validate_config.validate(spec, catalog)
                if errors:
                    print(f"  SKIP {label}: expanded preset invalid")
                    for e in errors:
                        print(f"     - {e}")
                    continue
            spec["_source_config"] = str(path)  # for the run manifest / audit
            specs.append(spec)
    return specs, skipped


def _prune_artifacts(out_dir, name):
    """Remove a job's previously-generated files so a disabled job doesn't linger
    in generated/ (and get deployed). Returns the count removed."""
    removed = 0
    for pattern in (f"{name}_*.item", f"{name}_*.properties"):
        for p in out_dir.glob(pattern):
            p.unlink()
            removed += 1
    run_dir = out_dir / "run"
    if run_dir.exists():
        for p in list(run_dir.glob(f"run_{name}.*")):
            p.unlink()
            removed += 1
    return removed


def discover_job_configs():
    if not fp.JOBS_DIR.exists():
        return []
    return sorted(fp.JOBS_DIR.glob("*.json"))


# ============================================================
# Main
# ============================================================


def main():
    parser = argparse.ArgumentParser(description="Generate Talend jobs from JSON config.")
    parser.add_argument("configs", nargs="*", help="Job config JSON files (default: metadata/jobs/*.json)")
    parser.add_argument("--catalog", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--env",
        default=None,
        help="Active environment (dev|test|prod|...). Sets TALEND_ENV; "
        "loads metadata/env/<env>.json overlay.",
    )
    parser.add_argument(
        "--no-collision", action="store_true", help="Skip scanning the Studio workspace for existing ids."
    )
    parser.add_argument(
        "--wrapper",
        default=DEFAULT_WRAPPER,
        help="Default house wrapper applied to jobs that don't set one "
        "(use --wrapper '' to default to bare jobs).",
    )
    parser.add_argument(
        "--enabled-only",
        action="store_true",
        help="Generate ONLY jobs whose config has enabled=true; "
        "skip the rest and prune their stale artifacts.",
    )
    parser.add_argument(
        "--fail-fast", action="store_true", help="Stop at the first job that fails to generate."
    )
    args = parser.parse_args()

    # Resolve the environment FIRST, then read paths from the (re)resolved config.
    fp.use_env(args.env)
    catalog_path = args.catalog or fp.CATALOG
    out_dir = args.out or fp.OUTPUT_DIR

    run_id = obs.setup_logging()
    log = obs.get_logger("generate")
    manifest = obs.RunManifest("generate")
    log.info("run_id=%s env=%s out=%s", run_id, fp.ENV, out_dir)

    if not catalog_path.exists():
        log.error("Catalog not found: %s — run: python scripts/extract_components.py", catalog_path)
        sys.exit(2)

    catalog = tjb.load_catalog(catalog_path)
    log.info("Loaded catalog: %d components", len(catalog))

    config_paths = args.configs or discover_job_configs()
    if not config_paths:
        log.error("No job configs found. Add JSON files under %s or pass paths.", fp.JOBS_DIR)
        sys.exit(2)

    existing_ids = set()
    if not args.no_collision:
        existing_ids = tjb.scan_existing_ids(fp.WORKSPACE_PROCESS)
        log.info("Scanned workspace ids: %d", len(existing_ids))

    specs, skipped = load_specs(config_paths, catalog, enabled_only=args.enabled_only)
    log.info("Jobs to generate: %d%s", len(specs), f" (skipped {len(skipped)} disabled)" if skipped else "")
    for name in skipped:
        manifest.add_job(name, status="skipped")

    # A disabled job should leave no artifact behind to deploy.
    if skipped:
        pruned = sum(_prune_artifacts(out_dir, n) for n in skipped)
        if pruned:
            log.info("Pruned %d stale file(s) for disabled job(s).", pruned)

    ok = 0
    for original in specs:
        # Work on a copy so schema/query resolution never mutates the loaded
        # config (keeps the input read-only and re-runs deterministic).
        spec = copy.deepcopy(original)
        name = spec.get("job_name") or spec.get("job") or "<unnamed>"
        source_cfg = spec.pop("_source_config", None)
        log.info("Generating: %s", name)
        try:
            # Template mode: reuse a certified golden job, swap connection/query/
            # target/identity. No scaffold generation — the template IS the shape.
            if spec.get("template"):
                out_dir.mkdir(parents=True, exist_ok=True)
                project_meta = tjb.detect_project_meta(fp.WORKSPACE_PROCESS)
                item_text, props_text, notes = template_mode.resolve(
                    spec, catalog, existing_ids, project_meta
                )
                for note in notes:
                    log.info("  %s", note)
                problems = tjb.validate_item_structure(item_text)
                if problems:
                    raise ValueError(f"template output invalid: {problems}")
                stem = f"{name}_{spec.get('version', '0.1')}"
                item_path, prop_path = out_dir / f"{stem}.item", out_dir / f"{stem}.properties"
                item_path.write_text(item_text, encoding="utf-8")
                prop_path.write_text(props_text, encoding="utf-8")
                log.info("  -> %s / %s  (template: %s)", item_path.name, prop_path.name, spec["template"])
                manifest.add_job(
                    name,
                    status="ok",
                    config=source_cfg,
                    extra={"item": item_path.name, "template": spec["template"]},
                )
                ok += 1
                continue

            # Apply the default house wrapper unless the job opts out
            # ("wrapper": false) or explicitly uses other scaffolding.
            if "wrapper" not in spec and not spec.get("scaffolding") and args.wrapper:
                spec["wrapper"] = args.wrapper
            # JDBC source -> build via the TCK writer (real JDBCConnection +
            # JDBCInput), wired into _build_flow so it still gets the house
            # wrapper, stats, reconcile gate, etc. like every other job.
            jdbc = _jdbc_source(spec)
            if jdbc:
                spec["_jdbc"] = jdbc
            # JDBC target (db->db over JDBC): emit a real tacokit JDBCOutput. v1
            # supports it sharing the JDBC source's connection (a same-DB copy).
            jt = next(
                (c.get("jdbc_target") for c in spec.get("components", []) if c.get("jdbc_target")), None
            )
            if jt:
                src_conn = next(
                    (
                        c.get("schema_from_db", {}).get("connection")
                        for c in spec.get("components", [])
                        if str(c.get("role", "")).upper() == "SOURCE"
                    ),
                    None,
                )
                if jdbc and jt["connection"] == src_conn:
                    spec["_jdbc_out"] = jt
                else:
                    raise ValueError(
                        "JDBC target currently requires a JDBC source on the SAME connection "
                        "(db->db copy). Different/standalone JDBC output is not yet supported."
                    )
            resolve_schema(spec, catalog)  # fetches schema (JDBC too) + builds QUERY
            _wire_runtime_knobs(spec, catalog)
            if not (jdbc or jt):
                _check_tck_components(spec)  # block UNSUPPORTED TCK components
            _warn_unknown_settings(spec, catalog)
            if not (spec.get("schema") or spec.get("source_schema") or spec.get("output_schema")):
                log.warning("%s: no schema and no infer_schema_from; emitting empty schema.", name)
            item_path, prop_path = tjb.generate_job(spec, catalog, out_dir, existing_ids)
            log.info("  -> %s / %s%s", item_path.name, prop_path.name, "  (TCK JDBC)" if jdbc else "")
            manifest.add_job(name, status="ok", config=source_cfg, extra={"item": item_path.name})
            ok += 1
        except Exception as error:  # noqa: BLE001 - one bad job must not abort the batch
            log.error("  FAILED %s: %s", name, error, exc_info=log.isEnabledFor(10))
            manifest.add_job(name, status="failed", config=source_cfg, extra={"error": str(error)})
            if args.fail_fast:
                break

    failed = len(specs) - ok
    manifest_path = manifest.write()
    log.info("Done. %d ok, %d failed of %d into %s", ok, failed, len(specs), out_dir)
    log.info("Manifest: %s   Log: %s", manifest_path, obs.log_file_path())
    # Exit code drives the scheduler: any failure => non-zero so Autosys/TAC sees it.
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
