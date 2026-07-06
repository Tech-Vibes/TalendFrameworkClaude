"""
Config validation with clear, up-front errors.

Checks a job config (preset form OR full form) BEFORE generation and returns a
list of human-readable problems — so a typo or missing field is reported plainly
("preset 'db_to_file' requires from.connection") instead of failing deep inside
the builder.

  errors = validate(cfg, catalog)   # [] means OK
"""

import json
from pathlib import Path

import framework_paths as fp
import presets

VALID_ROLES = {"SOURCE", "TARGET", "LOOKUP", "TRANSFORM"}

# What each preset needs the developer to supply.
PRESET_REQUIRES = {
    "file_to_file": {"from": ["path?"], "to": ["path?"]},
    "db_to_file": {"from": ["connection", "table"], "to": ["path?"]},
    "file_to_parquet_s3": {"from": ["path?"], "to": ["bucket", "prefix"]},
    "db_to_parquet_s3": {"from": ["connection", "table"], "to": ["bucket", "prefix"]},
    "db_to_db": {"from": ["connection", "table"], "to": ["connection", "table"]},
    "file_to_db": {"from": ["path?"], "to": ["connection", "table"]},
}


def _connections():
    f = fp.METADATA_DIR / "db_connections.json"
    try:
        return {k for k in json.loads(f.read_text(encoding="utf-8")) if not k.startswith("_")}
    except (OSError, ValueError):
        return set()


def _validate_preset(cfg):
    errors = []
    name = cfg.get("preset")
    if name not in presets.PRESETS:
        return [f"Unknown preset '{name}'. Available: {sorted(presets.PRESETS)}"]
    if not cfg.get("job"):
        errors.append("Missing 'job' (the job name).")

    needs = PRESET_REQUIRES.get(name, {})
    for side in ("from", "to"):
        block = cfg.get(side, {})
        for field in needs.get(side, []):
            required = not field.endswith("?")
            key = field.rstrip("?")
            if required and key not in block:
                errors.append(f"preset '{name}' requires {side}.{key}")

    # Any DB connection referenced must exist in the registry.
    known = _connections()
    for side in ("from", "to"):
        conn = cfg.get(side, {}).get("connection")
        if conn and conn not in known:
            errors.append(
                f"{side}.connection '{conn}' is not in metadata/db_connections.json (have: {sorted(known)})"
            )
    return errors


def _validate_full(cfg, catalog):
    errors = []
    if not cfg.get("job_name"):
        errors.append("Missing 'job_name'.")
    comps = cfg.get("components")
    if not comps:
        return errors + ["Missing 'components' (need at least one SOURCE and one TARGET)."]

    roles = []
    for i, c in enumerate(comps):
        where = f"components[{i}]"
        for req in ("type", "role", "name"):
            if not c.get(req):
                errors.append(f"{where}: missing '{req}'")
        role = str(c.get("role", "")).upper()
        if role and role not in VALID_ROLES:
            errors.append(f"{where}: role '{c.get('role')}' invalid (use {sorted(VALID_ROLES)})")
        roles.append(role)
        if catalog is not None and c.get("type") and c["type"] not in catalog:
            errors.append(
                f"{where}: component '{c['type']}' not in the catalog "
                "(check spelling or re-run extract_components.py)"
            )
    if "SOURCE" not in roles:
        errors.append("No SOURCE component.")
    if "TARGET" not in roles:
        errors.append("No TARGET component.")
    return errors


def _validate_template(cfg):
    import template_mode

    errors = []
    if not (cfg.get("job") or cfg.get("job_name")):
        errors.append("template config needs a 'job' (the job name).")
    name = cfg.get("template")
    available = template_mode.list_templates()
    if name not in available:
        errors.append(f"template '{name}' not found (have: {available})")
    conn = cfg.get("from", {}).get("connection")
    if conn and conn not in _connections():
        errors.append(f"from.connection '{conn}' is not in metadata/db_connections.json")
    return errors


def validate(cfg, catalog=None):
    """Return a list of problems ([] = valid). Handles template, preset, full."""
    if not isinstance(cfg, dict):
        return ["Config is not a JSON object."]
    if cfg.get("template"):
        return _validate_template(cfg)
    if cfg.get("preset"):
        return _validate_preset(cfg)
    return _validate_full(cfg, catalog)


if __name__ == "__main__":
    import sys

    cat = json.loads(fp.CATALOG.read_text(encoding="utf-8")) if fp.CATALOG.exists() else {}
    for path in sys.argv[1:]:
        cfg = json.loads(Path(path).read_text(encoding="utf-8"))
        errs = validate(cfg, cat)
        print(f"{path}: {'OK' if not errs else 'INVALID'}")
        for e in errs:
            print("   -", e)
