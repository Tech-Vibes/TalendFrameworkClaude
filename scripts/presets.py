"""
Job presets — turn a tiny config into a full job spec.

A preset is a named pattern. Instead of writing the full component list, you
write a few fields and pick a preset; `expand()` produces the full spec that the
generator already understands.

  { "job": "Load_Orders", "preset": "db_to_parquet_s3",
    "from": { "connection": "mysql", "table": "orders" },
    "to":   { "bucket": "my-lake", "prefix": "raw/orders" },
    "options": { "reconcile": { "enabled": true, "max_rejects": 0 } } }

`from` / `to` carry the per-job specifics; `options` passes any full-spec block
through (runtime, reconcile, s3, delta_type, ...). The expanded spec is then
generated like any hand-written config, so all features still apply.
"""

import os

import framework_paths as fp

# DB engine (from the SQLAlchemy url) -> Talend component prefix.
ENGINE_PREFIX = {
    "mysql": "tMysql",
    "sqlite": "tSQLite",
    "oracle": "tOracle",
    "postgresql": "tPostgresql",
    "postgres": "tPostgresql",
    "mssql": "tMSSql",
}


def _load_connections():
    # Engine prefix only needs the scheme, so don't fail on unset secrets here.
    return fp.load_connections(expand=False)


def _is_jdbc(connection):
    cfg = _load_connections().get(connection, {})
    return isinstance(cfg, dict) and isinstance(cfg.get("jdbc"), dict)


def _db_engine(connection):
    cfg = _load_connections().get(connection, {})
    if isinstance(cfg, dict) and isinstance(cfg.get("jdbc"), dict):
        return "jdbc"
    url = cfg.get("url", "") if isinstance(cfg, dict) else str(cfg)
    return url.split("://", 1)[0].split("+", 1)[0].lower()


def _db_component(connection, kind):
    """kind = 'Input' | 'Output'. Falls back to JDBC for unknown engines."""
    prefix = ENGINE_PREFIX.get(_db_engine(connection), "tJDBC")
    return f"{prefix}{kind}"


def _db_conn_settings(connection):
    """Connection params wired to context vars by convention, so the developer
    sets them once in context.properties (e.g. mysql_host, mysql_user)."""
    engine = _db_engine(connection)
    if engine == "sqlite":
        # tSQLite's "Database" field IS the file path, and its param is DBNAME.
        return {"DBNAME": "context.SQLiteDBPath"}
    if engine == "jdbc":
        # Generic JDBC, self-contained on the component: literal URL + driver
        # class + the DRIVER_JAR grid (jar file names), so the job carries its
        # own driver. Credentials stay context vars (secrets out of the .item).
        j = _load_connections().get(connection, {}).get("jdbc", {})
        jars = j.get("jars") or ([j["jar"]] if j.get("jar") else [])
        jar_names = [os.path.basename(fp.expand_env(p)) for p in jars]
        return {
            "URL": f'"{fp.expand_env(j.get("url", ""))}"',
            "DRIVER_CLASS": f'"{j.get("driver", "")}"',
            "DRIVER_JAR": jar_names,  # list -> TABLE grid rows
            "USER": f"context.{connection}_user",
            "PASS": f"context.{connection}_pass",
        }
    # Per-connection namespaced context vars — multiple DBs never collide.
    # Generate the values once with: python scripts/connections.py --stub
    return {
        "HOST": f"context.{connection}_host",
        "PORT": f"context.{connection}_port",
        "DBNAME": f"context.{connection}_db",
        "USER": f"context.{connection}_user",
        "PASS": f"context.{connection}_pass",
    }


def _base(cfg, components, **extra):
    """Common spec shell; `options` passes full-spec blocks straight through."""
    spec = {
        "job_name": cfg["job"],
        "version": cfg.get("version", "0.1"),
        "repository_path": cfg.get("repository_path", "demo"),
        "components": components,
    }
    spec.update(extra)
    spec.update(cfg.get("options", {}))  # runtime / reconcile / s3 / delta ...
    return spec


def _db_source(cfg):
    frm = cfg["from"]
    conn, table = frm["connection"], frm["table"]
    comp = _db_component(conn, "Input")
    src = {
        "type": comp,
        "role": "SOURCE",
        "name": f"{comp}_1",
        "schema_from_db": {"connection": conn, "table": table, "source": frm.get("schema_source", "auto")},
        "query_mode": frm.get("query_mode", "AUTO"),
        "settings": _db_conn_settings(conn),
    }
    if frm.get("custom_sql"):
        src["query_mode"] = "CUSTOM"
        src["custom_sql"] = frm["custom_sql"]
    return src, table


def _file_source(cfg, name="tFileInputDelimited_1"):
    frm = cfg.get("from", {})
    return {
        "type": "tFileInputDelimited",
        "role": "SOURCE",
        "name": name,
        "settings": {
            "FILENAME": frm.get("path", 'context.inDir+"/in.csv"'),
            "FIELDSEPARATOR": frm.get("delimiter", '","'),
            "HEADER": str(frm.get("header", 1)),
        },
    }


def _file_target(cfg, default_name, name="tFileOutputDelimited_1"):
    to = cfg.get("to", {})
    return {
        "type": "tFileOutputDelimited",
        "role": "TARGET",
        "name": name,
        "settings": {
            "FILENAME": to.get("path", f'context.outDir+"/{default_name}"'),
            "FIELDSEPARATOR": to.get("delimiter", '","'),
            "INCLUDEHEADER": "true",
        },
    }


def _parquet_target(cfg, name="tFileOutputParquet_1"):
    to = cfg.get("to", {})
    fname = 'context.stagingDir+"/"+((String)globalMap.get("tFileList_1_CURRENT_FILE"))+".parquet"'
    return {
        "type": "tFileOutputParquet",
        "role": "TARGET",
        "name": name,
        "settings": {"FILENAME": fname, "COMPRESSION": to.get("compression", "SNAPPY")},
    }


def _s3_block(cfg):
    to = cfg["to"]
    return {
        "bucket": to["bucket"],
        "prefix": to["prefix"],
        "auth": to.get("auth", "iam"),
        "region": to.get("region", "us-east-1"),
    }


# ---- the presets ----------------------------------------------------------


def file_to_file(cfg):
    return _base(cfg, [_file_source(cfg), _file_target(cfg, "out.csv")])


def db_to_file(cfg):
    src, table = _db_source(cfg)
    return _base(cfg, [src, _file_target(cfg, f"{table}.csv")])


def file_to_parquet_s3(cfg):
    spec = _base(cfg, [_file_source(cfg), _parquet_target(cfg)])
    spec["schema_mode"] = "dynamic"
    spec["s3"] = _s3_block(cfg)
    return spec


def db_to_parquet_s3(cfg):
    src, _table = _db_source(cfg)
    spec = _base(cfg, [src, _parquet_target(cfg)])
    spec["s3"] = _s3_block(cfg)
    return spec


def _db_target(cfg):
    to = cfg["to"]
    conn, table = to["connection"], to["table"]
    comp = _db_component(conn, "Output")
    settings = dict(_db_conn_settings(conn))
    settings["TABLE"] = f'"{table}"'
    settings["DATA_ACTION"] = to.get("data_action", "INSERT")  # INSERT|UPDATE|INSERT_OR_UPDATE|DELETE
    if to.get("table_action"):
        settings["TABLE_ACTION"] = to["table_action"]  # NONE|CREATE|DROP_CREATE|CLEAR
    node = {"type": comp, "role": "TARGET", "name": f"{comp}_1", "settings": settings}
    if _is_jdbc(conn):
        # Marker for the generator to emit a real tacokit JDBCOutput (the classic
        # tJDBCOutput is a TCK component and won't open).
        node["jdbc_target"] = {
            "connection": conn,
            "table": table,
            "data_action": to.get("data_action", "INSERT"),
            "create_if_not_exists": str(to.get("table_action", "")).upper() in ("CREATE", "DROP_CREATE"),
        }
    return node


def db_to_db(cfg):
    src, _table = _db_source(cfg)
    return _base(cfg, [src, _db_target(cfg)])


def file_to_db(cfg):
    return _base(cfg, [_file_source(cfg), _db_target(cfg)])


PRESETS = {
    "file_to_file": file_to_file,
    "db_to_file": db_to_file,
    "file_to_parquet_s3": file_to_parquet_s3,
    "db_to_parquet_s3": db_to_parquet_s3,
    "db_to_db": db_to_db,
    "file_to_db": file_to_db,
}


# What each preset needs — drives validation, the wizard, and `--describe`.
# A trailing * marks a required field; the text explains what to pass.
PRESET_SPEC = {
    "file_to_file": {
        "desc": "Delimited file -> delimited file.",
        "from": {
            "path": 'source file Java expr (opt; default context.inDir+"/in.csv")',
            "delimiter": 'field separator (opt; default ",")',
            "header": "header rows (opt; default 1)",
        },
        "to": {"path": 'target file Java expr (opt; default context.outDir+"/out.csv")'},
    },
    "db_to_file": {
        "desc": "DB table (schema auto-fetched) -> delimited file.",
        "from": {
            "connection*": "DB connection name from db_connections.json",
            "table*": "table name",
            "query_mode": "AUTO | TABLE | CUSTOM (opt; default AUTO)",
            "custom_sql": "SQL when query_mode=CUSTOM",
        },
        "to": {"path": 'target file Java expr (opt; default context.outDir+"/<table>.csv")'},
    },
    "file_to_parquet_s3": {
        "desc": "Any file (schema-agnostic, dynamic) -> Parquet staging -> S3.",
        "from": {"path": "source file expr (opt)", "delimiter": "(opt)", "header": "(opt)"},
        "to": {
            "bucket*": "S3 bucket",
            "prefix*": "S3 key prefix",
            "region": "AWS region (opt)",
            "auth": "iam | profile (opt; default iam)",
        },
    },
    "db_to_parquet_s3": {
        "desc": "DB table -> Parquet staging -> S3.",
        "from": {
            "connection*": "DB connection",
            "table*": "table",
            "query_mode": "AUTO|TABLE|CUSTOM (opt)",
            "custom_sql": "SQL if CUSTOM",
        },
        "to": {"bucket*": "S3 bucket", "prefix*": "S3 prefix", "region": "(opt)"},
    },
    "db_to_db": {
        "desc": "DB table -> DB table (schema from source).",
        "from": {
            "connection*": "source DB connection",
            "table*": "source table",
            "query_mode": "AUTO|TABLE|CUSTOM (opt)",
            "custom_sql": "SQL if CUSTOM",
        },
        "to": {
            "connection*": "target DB connection",
            "table*": "target table",
            "data_action": "INSERT|UPDATE|INSERT_OR_UPDATE|DELETE (opt; default INSERT)",
            "table_action": "NONE|CREATE|DROP_CREATE|CLEAR (opt)",
        },
    },
    "file_to_db": {
        "desc": "Delimited file -> DB table.",
        "from": {"path": "source file expr (opt)", "delimiter": "(opt)", "header": "(opt)"},
        "to": {
            "connection*": "target DB connection",
            "table*": "target table",
            "data_action": "INSERT|UPDATE|... (opt)",
            "table_action": "NONE|CREATE|... (opt)",
        },
    },
}


def describe(preset=None):
    """Human-readable guidance on what a preset needs. No arg = list all."""
    if preset is None:
        return "\n".join(f"  {n:20} {PRESET_SPEC.get(n, {}).get('desc', '')}" for n in sorted(PRESETS))
    spec = PRESET_SPEC.get(preset)
    if not spec:
        return f"Unknown preset '{preset}'. Available: {sorted(PRESETS)}"
    lines = [f"preset: {preset}", f"  {spec['desc']}", "  (fields marked * are required)"]
    for side in ("from", "to"):
        lines.append(f"  {side}:")
        for field, help_text in spec.get(side, {}).items():
            lines.append(f"     {field:14} {help_text}")
    lines.append("  options: { reconcile, runtime, delta_type/watermark, s3, ... }  (any full-spec block)")
    return "\n".join(lines)


def expand(cfg):
    """Expand a {preset, from, to, options} config into a full job spec."""
    name = cfg.get("preset")
    if name not in PRESETS:
        raise ValueError(f"Unknown preset '{name}'. Available: {sorted(PRESETS)}")
    if "job" not in cfg:
        raise ValueError("Preset config needs a 'job' (the job name).")
    return PRESETS[name](cfg)


if __name__ == "__main__":
    import sys

    print(describe(sys.argv[1] if len(sys.argv) > 1 else None))
