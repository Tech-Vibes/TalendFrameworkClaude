"""
CSV job registry — manage many simple jobs in one spreadsheet.

Per-job JSON files stay the source of truth (and handle complex jobs). This adds
an OPTIONAL table view/editor for the common preset jobs:

  compile : metadata/jobs_registry.csv  ->  per-job metadata/jobs/<job>.json
            (edit the CSV in Excel, compile, then generate/deploy as usual)
  index   : all metadata/jobs/*.json     ->  metadata/jobs_index.csv
            (a read-only overview of every job, to see them at a glance)

  python scripts/jobs_registry.py compile
  python scripts/jobs_registry.py index

CSV columns (leave a cell blank to omit it):
  job, preset, enabled,
  from_connection, from_table, from_path, from_query_mode, from_custom_sql,
  from_delimiter, from_header,
  to_connection, to_table, to_path, to_bucket, to_prefix, to_region,
  to_data_action, to_table_action,
  reconcile, max_rejects, commit_every, batch_size, row_limit

`enabled` (y/n) parks a job without deleting its row: with the generator's
`--enabled-only` switch ONLY enabled=y jobs produce .item/.properties; an
explicit `n` is always skipped. Blank = enabled.
"""

import csv
import json
import sys

import framework_paths as fp
import validate_config

REGISTRY_CSV = fp.METADATA_DIR / "jobs_registry.csv"
INDEX_CSV = fp.METADATA_DIR / "jobs_index.csv"

FROM_COLS = {
    "from_connection": "connection",
    "from_table": "table",
    "from_path": "path",
    "from_query_mode": "query_mode",
    "from_custom_sql": "custom_sql",
    "from_delimiter": "delimiter",
    "from_header": "header",
}
TO_COLS = {
    "to_connection": "connection",
    "to_table": "table",
    "to_path": "path",
    "to_bucket": "bucket",
    "to_prefix": "prefix",
    "to_region": "region",
    "to_data_action": "data_action",
    "to_table_action": "table_action",
}
RUNTIME_COLS = {"commit_every": "commitEvery", "batch_size": "batchSize", "row_limit": "rowLimit"}


def row_to_cfg(row):
    cfg = {
        "job": (row.get("job") or "").strip(),
        "preset": (row.get("preset") or "").strip(),
        "from": {},
        "to": {},
    }
    enabled = (row.get("enabled") or "").strip().lower()
    if enabled in ("n", "no", "false", "0", "off"):
        cfg["enabled"] = False
    elif enabled in ("y", "yes", "true", "1", "on"):
        cfg["enabled"] = True
    for col, key in FROM_COLS.items():
        if row.get(col, "").strip():
            cfg["from"][key] = row[col].strip()
    for col, key in TO_COLS.items():
        if row.get(col, "").strip():
            cfg["to"][key] = row[col].strip()

    options = {}
    if (row.get("reconcile") or "").strip().lower() in ("y", "yes", "true", "1"):
        options["reconcile"] = {"enabled": True, "max_rejects": int(row.get("max_rejects") or 0)}
    runtime = {
        col_key: int(row[col]) for col, col_key in RUNTIME_COLS.items() if (row.get(col) or "").strip()
    }
    if runtime:
        options["runtime"] = runtime
    if options:
        cfg["options"] = options
    return cfg


def compile_csv():
    if not REGISTRY_CSV.exists():
        sys.exit(f"No registry at {REGISTRY_CSV}. Create it with the documented columns.")
    fp.JOBS_DIR.mkdir(parents=True, exist_ok=True)
    written, skipped = 0, 0
    with REGISTRY_CSV.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if not (row.get("job") or "").strip():
                continue
            cfg = row_to_cfg(row)
            errors = validate_config.validate(cfg)
            if errors:
                print(f"  SKIP {cfg['job']}: " + "; ".join(errors))
                skipped += 1
                continue
            out = fp.JOBS_DIR / f"{cfg['job']}.json"
            out.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            print(f"  wrote {out.name}")
            written += 1
    print(f"Compiled {written} job config(s); skipped {skipped}.")
    if written:
        print("Next: python scripts/generate_jobs_generic.py   (then deploy_jobs.py)")


def build_index():
    def _enabled(cfg):
        v = cfg.get("enabled")
        return (
            "y"
            if v is None or v is True or str(v).strip().lower() in ("y", "yes", "true", "1", "on")
            else "n"
        )

    rows = []
    for path in sorted(fp.JOBS_DIR.glob("*.json")):
        cfg = json.loads(path.read_text(encoding="utf-8"))
        if cfg.get("preset"):
            rows.append(
                {
                    "job": cfg.get("job"),
                    "preset": cfg.get("preset"),
                    "enabled": _enabled(cfg),
                    "from": json.dumps(cfg.get("from", {})),
                    "to": json.dumps(cfg.get("to", {})),
                    "options": ",".join(cfg.get("options", {}).keys()),
                    "type": "preset",
                }
            )
        else:
            comps = cfg.get("components", [])
            src = next((c["type"] for c in comps if c.get("role", "").upper() == "SOURCE"), "")
            tgt = next((c["type"] for c in comps if c.get("role", "").upper() == "TARGET"), "")
            rows.append(
                {
                    "job": cfg.get("job_name"),
                    "preset": "",
                    "enabled": _enabled(cfg),
                    "from": src,
                    "to": tgt,
                    "options": "",
                    "type": "full",
                }
            )
    with INDEX_CSV.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["job", "preset", "enabled", "from", "to", "options", "type"])
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {INDEX_CSV} ({len(rows)} jobs)")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "index"
    if cmd == "compile":
        compile_csv()
    elif cmd == "index":
        build_index()
    else:
        sys.exit("usage: python scripts/jobs_registry.py [compile|index]")


if __name__ == "__main__":
    main()
