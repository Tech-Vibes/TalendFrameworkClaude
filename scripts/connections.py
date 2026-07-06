"""
DB connection registry — handle MANY databases cleanly.

`metadata/db_connections.json` is the single registry. Each entry is one
database (any engine: mysql, oracle, postgres, mssql, sqlite, databricks via
JDBC, ...). Context variables are **namespaced per connection** so multiple
hosts/creds never collide:

    oracle_hr_host, oracle_hr_port, oracle_hr_db, oracle_hr_user, oracle_hr_pass
    mysql_sales_host, ...               sqlite -> SQLiteDBPath

This module:
  * parses each connection's SQLAlchemy url into host/port/db/user,
  * builds the per-connection context variables (used by presets),
  * writes a `connections_context.properties` stub (values pre-filled from the
    urls; passwords left blank) to merge into your context.properties.

Context properties live in TWO files, OWNED EXTERNALLY (the framework reads them,
it does not maintain them):
  * connections_context.properties  - per-connection host/port/db/user/pass
                                       (typically owned by an ADMIN)
  * runtime_context.properties       - paths + knobs: inDir/outDir/threadCount/...
                                       (typically owned by a DEVELOPER)

Point the framework at wherever your team keeps them — they are NOT under
metadata/ in real use. Set the location in metadata/framework.json:
    { "context_dir": "D:/talend-config" }                 # all three together
  or per file:
    { "connections_context_file": "//share/admin/connections_context.properties",
      "runtime_context_file": "D:/dev/runtime_context.properties" }
  or via the TALEND_CONTEXT_DIR environment variable. Per-environment overlays
  (metadata/env/<env>.json) can point dev/prod at different locations.

A job's tContextLoad reads ONE file, so `--merge` combines both into the
configured context.properties for the run host.

  python scripts/connections.py            # list connections + show context-file paths
  python scripts/connections.py --merge    # combine the two -> context.properties
  python scripts/connections.py --stub      # bootstrap empty stub files (testing/templating)
  python scripts/connections.py --split     # one-off: split an existing connections file in two
"""

import re

from sqlalchemy.engine import make_url

import framework_paths as fp

# Runtime / path / knob context vars (NOT connection-specific), with defaults.
RUNTIME_DEFAULTS = {
    "inDir": "",
    "outDir": "",
    "stagingDir": "",
    "controlDir": "",
    "delimiter": ",",
    "header": "1",
    "threadCount": "4",
    "commitEvery": "10000",
    "batchSize": "10000",
    "rowLimit": "0",
    "logLevel": "INFO",
    "maxRejects": "0",
    "jvm_xmx": "2g",
    "jvm_xms": "512m",
}

_CONN_SUFFIX = re.compile(r"_(host|port|db|user|pass|url|driver)$")


def load_connections():
    """The connection registry (env secrets expanded, private keys stripped)."""
    return fp.load_connections()


def parse(url):
    """SQLAlchemy url -> {engine, host, port, db, user}. Resilient to unexpanded
    ${ENV} placeholders (returns the scheme + blanks rather than raising)."""
    try:
        u = make_url(url)
        return {
            "engine": u.get_backend_name(),
            "host": u.host,
            "port": u.port,
            "db": u.database,
            "user": u.username,
        }
    except Exception:  # noqa: BLE001 - a ${VAR}-laced url won't fully parse
        engine = url.split("://", 1)[0].split("+", 1)[0] if "://" in url else ""
        return {"engine": engine, "host": "", "port": "", "db": "", "user": ""}


def context_vars(name, url):
    """The context variables this connection contributes (name -> default)."""
    info = parse(url)
    if info["engine"].startswith("sqlite"):
        return {"SQLiteDBPath": info["db"] or ""}
    return {
        f"{name}_host": info["host"] or "",
        f"{name}_port": str(info["port"] or ""),
        f"{name}_db": info["db"] or "",
        f"{name}_user": info["user"] or "",
        f"{name}_pass": "",  # fill securely (vault / encrypted context)
    }


def all_context_defaults():
    """Per-connection context vars (host/port/db/user/pass, SQLiteDBPath). JDBC
    connections contribute only user/pass (url/driver are baked into the job)."""
    out = {}
    for name, cfg in load_connections().items():
        if isinstance(cfg, dict) and isinstance(cfg.get("jdbc"), dict):
            out[f"{name}_user"] = ""
            out[f"{name}_pass"] = ""
            continue
        url = cfg["url"] if isinstance(cfg, dict) else str(cfg)
        out.update(context_vars(name, url))
    return out


def _read_properties(path):
    """Parse a .properties file into {key: value}, ignoring comments/blanks."""
    out = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "!")):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _write_properties(path, mapping, header):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"###### {header} ######"]
    lines += [f"{k}={v}" for k, v in sorted(mapping.items())]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _is_conn_key(key, conn_keys):
    return key in conn_keys or key == "SQLiteDBPath" or bool(_CONN_SUFFIX.search(key))


def write_connections_stub(values=None):
    """Write the connections context file (connection vars; passwords blank)."""
    out = dict(all_context_defaults())
    if values:
        out.update({k: v for k, v in values.items() if k in out or _CONN_SUFFIX.search(k)})
    return _write_properties(
        fp.CONNECTIONS_CONTEXT_FILE, out, "connection context (per-connection host/port/db/user/pass)"
    )


def write_runtime_stub(values=None):
    """Write the runtime context file (paths + runtime knobs)."""
    out = dict(RUNTIME_DEFAULTS)
    if values:
        out.update(values)  # preserve existing runtime values over defaults
    return _write_properties(
        fp.RUNTIME_CONTEXT_FILE, out, "runtime context (paths + knobs: inDir/outDir/threadCount/...)"
    )


def split():
    """One-off: split an existing connections context file into the two files,
    preserving values: connection vars -> connections file, everything else ->
    runtime file (on top of the runtime defaults)."""
    existing = _read_properties(fp.CONNECTIONS_CONTEXT_FILE)
    conn_keys = set(all_context_defaults())
    conn_vals = {k: v for k, v in existing.items() if _is_conn_key(k, conn_keys)}
    run_vals = {k: v for k, v in existing.items() if not _is_conn_key(k, conn_keys)}
    write_connections_stub(conn_vals)
    write_runtime_stub(run_vals)
    return fp.CONNECTIONS_CONTEXT_FILE, fp.RUNTIME_CONTEXT_FILE


def merge():
    """Combine the two context files into one context.properties for the run host
    (a job's tContextLoad reads a single file)."""
    merged = {
        **_read_properties(fp.CONNECTIONS_CONTEXT_FILE),
        **_read_properties(fp.RUNTIME_CONTEXT_FILE),
    }
    return _write_properties(fp.CONTEXT_FILE, merged, "MERGED context.properties (connections + runtime)")


def main(argv=None):
    import sys

    argv = sys.argv[1:] if argv is None else argv
    if "--env" in argv:
        fp.use_env(argv[argv.index("--env") + 1])

    if "--stub" in argv:
        print("Wrote", write_connections_stub())
        print("Wrote", write_runtime_stub())
    elif "--split" in argv:
        a, b = split()
        print(f"Split into:\n  {a}\n  {b}")
    elif "--merge" in argv:
        print("Wrote", merge())
    elif "--paths" in argv:
        print(f"context_dir : {fp.CONTEXT_DIR}")
        print(f"connections : {fp.CONNECTIONS_CONTEXT_FILE}")
        print(f"runtime     : {fp.RUNTIME_CONTEXT_FILE}")
        print(f"merged      : {fp.CONTEXT_FILE}")
    else:
        print("context files (configure via framework.json context_dir / TALEND_CONTEXT_DIR):")
        print(f"  connections : {fp.CONNECTIONS_CONTEXT_FILE}")
        print(f"  runtime     : {fp.RUNTIME_CONTEXT_FILE}")
        print("connections:")
        for name, cfg in load_connections().items():
            if isinstance(cfg, dict) and isinstance(cfg.get("jdbc"), dict):
                print(f"  {name:14} jdbc         {cfg['jdbc'].get('url', '')[:40]}")
                continue
            url = cfg["url"] if isinstance(cfg, dict) else str(cfg)
            info = parse(url)
            print(f"  {name:14} {info['engine']:12} host={info['host']} db={info['db']}")


if __name__ == "__main__":
    main()
