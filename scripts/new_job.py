"""
Scaffold a new job config — so you never hand-write JSON.

Two ways:

  # interactive wizard (asks a few questions; lists DB tables for you)
  python scripts/new_job.py

  # one-liner with flags
  python scripts/new_job.py --job Load_Album --preset db_to_file \
      --connection sqlite --table Album
  python scripts/new_job.py --job Raw_Files --preset file_to_parquet_s3 \
      --bucket my-lake --prefix raw/files

It validates, then writes metadata/jobs/<Job>.json ready to generate.
"""

import argparse
import json
import sys

import framework_paths as fp
import presets
import validate_config

# Which from/to fields each preset uses (for the wizard prompts).
WIZARD_FIELDS = {
    "file_to_file": [("from", "path", "source file expr (blank=default)", False)],
    "db_to_file": [("from", "connection", "DB connection name", True), ("from", "table", "table name", True)],
    "file_to_parquet_s3": [("to", "bucket", "S3 bucket", True), ("to", "prefix", "S3 key prefix", True)],
    "db_to_parquet_s3": [
        ("from", "connection", "DB connection", True),
        ("from", "table", "table name", True),
        ("to", "bucket", "S3 bucket", True),
        ("to", "prefix", "S3 key prefix", True),
    ],
}


def _cfg_from_args(a):
    cfg = {"job": a.job, "preset": a.preset, "from": {}, "to": {}}
    for k, v in [
        ("connection", a.connection),
        ("table", a.table),
        ("custom_sql", a.custom_sql),
        ("path", a.path_in),
    ]:
        if v:
            cfg["from"][k] = v
    for k, v in [("path", a.path_out), ("bucket", a.bucket), ("prefix", a.prefix), ("region", a.region)]:
        if v:
            cfg["to"][k] = v
    if a.reconcile:
        cfg["options"] = {"reconcile": {"enabled": True, "max_rejects": 0}}
    return cfg


def _wizard():
    print("New job wizard\n--------------")
    names = sorted(presets.PRESETS)
    for i, n in enumerate(names, 1):
        print(f"  {i}. {n}")
    preset = names[int(input("Pick a preset [number]: ").strip()) - 1]
    job = input("Job name: ").strip()
    cfg = {"job": job, "preset": preset, "from": {}, "to": {}}

    for side, key, prompt, required in WIZARD_FIELDS.get(preset, []):
        # For a DB table, list what's available to make it easy.
        if key == "table" and cfg["from"].get("connection"):
            try:
                import db_schema

                tables = db_schema.list_tables(cfg["from"]["connection"])
                print("   tables:", ", ".join(tables))
            except Exception:  # noqa: BLE001
                pass
        val = input(f"   {side}.{key} — {prompt}: ").strip()
        if val:
            cfg[side][key] = val
        elif required:
            print("   (required) — using a placeholder; edit later")
    if input("Add reconciliation gate? [y/N]: ").strip().lower() == "y":
        cfg["options"] = {"reconcile": {"enabled": True, "max_rejects": 0}}
    return cfg


def main():
    p = argparse.ArgumentParser(description="Scaffold a job config.")
    p.add_argument("--job")
    p.add_argument("--preset", choices=sorted(presets.PRESETS))
    p.add_argument("--connection")
    p.add_argument("--table")
    p.add_argument("--custom-sql", dest="custom_sql")
    p.add_argument("--path-in", dest="path_in")
    p.add_argument("--path-out", dest="path_out")
    p.add_argument("--bucket")
    p.add_argument("--prefix")
    p.add_argument("--region")
    p.add_argument("--reconcile", action="store_true")
    p.add_argument("--force", action="store_true", help="overwrite if the config exists")
    a = p.parse_args()

    cfg = _cfg_from_args(a) if (a.job and a.preset) else _wizard()

    errors = validate_config.validate(cfg)
    if errors:
        print("Config not valid yet:")
        for e in errors:
            print("   -", e)
        sys.exit(1)

    fp.JOBS_DIR.mkdir(parents=True, exist_ok=True)
    out = fp.JOBS_DIR / f"{cfg['job']}.json"
    if out.exists() and not a.force:
        sys.exit(f"{out} already exists (use --force to overwrite).")
    out.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    print(
        f"Wrote {out}\nNext:\n  python scripts/generate_jobs_generic.py {out}\n  python scripts/deploy_jobs.py {cfg['job']}"
    )


if __name__ == "__main__":
    main()
