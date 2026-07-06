"""
talend-doctor — preflight checks. Run this before generating/deploying to catch
the common "it failed" causes up front (stale catalog, unreachable paths, missing
secrets, no Java for JDBC, ...).

  python scripts/doctor.py            # check the current environment
  python scripts/doctor.py --env prod
  python scripts/doctor.py --connect sqlite   # also live-test one DB connection

Exit code 0 = all good (warnings allowed); 1 = at least one hard failure.
"""

import argparse
import importlib.util
import shutil
import sys

import framework_paths as fp

OK, WARN, FAIL = "ok", "warn", "fail"
_MARK = {OK: "[ OK ]", WARN: "[WARN]", FAIL: "[FAIL]"}
_results = []


def check(level, name, detail=""):
    _results.append((level, name))
    line = f"{_MARK[level]} {name}"
    print(line + (f"  -  {detail}" if detail else ""))


def _has(mod):
    return importlib.util.find_spec(mod) is not None


def run(args):
    # 1. Python + core libraries.
    py = sys.version_info
    check(
        OK if py >= (3, 11) else WARN,
        f"Python {py.major}.{py.minor}.{py.micro}",
        "" if py >= (3, 11) else "3.11+ recommended",
    )
    for mod in ("lxml", "sqlalchemy", "pandas"):
        check(
            OK if _has(mod) else FAIL,
            f"library: {mod}",
            "" if _has(mod) else "pip install -r requirements.txt",
        )

    # 2. Paths.
    check(OK if fp.STUDIO_INSTALL.exists() else FAIL, "Studio install", str(fp.STUDIO_INSTALL))
    check(
        OK if fp.WORKSPACE_PROCESS.exists() else FAIL, "workspace process folder", str(fp.WORKSPACE_PROCESS)
    )
    deploy_parent = fp.DEPLOY_TARGET if fp.DEPLOY_TARGET.exists() else fp.DEPLOY_TARGET.parent
    check(OK if deploy_parent.exists() else WARN, "deploy target", str(fp.DEPLOY_TARGET))

    # 3. Catalog.
    if fp.CATALOG.exists():
        import json

        try:
            n = len(json.loads(fp.CATALOG.read_text(encoding="utf-8")))
            check(OK, "component catalog", f"{n} components")
        except ValueError:
            check(FAIL, "component catalog", "unreadable — re-run extract_components.py")
    else:
        check(FAIL, "component catalog", "missing — run: python scripts/extract_components.py")

    # 4. DB connections (config validity; secrets resolvable). No live connect
    #    by default (could hang on unreachable hosts) — use --connect <name>.
    conns = fp.load_connections(expand=False)
    jdbc_conns = {n: c for n, c in conns.items() if isinstance(c, dict) and isinstance(c.get("jdbc"), dict)}
    for name, cfg in conns.items():
        try:
            if name in jdbc_conns:
                j = cfg["jdbc"]
                fp.expand_env(j["url"])
                jars = j.get("jars") or ([j["jar"]] if j.get("jar") else [])
                missing = [p for p in jars if not __import__("pathlib").Path(fp.expand_env(p)).exists()]
                check(
                    WARN if missing else OK,
                    f"connection: {name} (jdbc)",
                    f"jar(s) not found: {missing}" if missing else j["driver"],
                )
            else:
                fp.expand_env(cfg["url"] if isinstance(cfg, dict) else cfg)
                check(OK, f"connection: {name}", "secrets resolve")
        except fp.ConfigError as e:
            check(WARN, f"connection: {name}", str(e))

    # 5. JDBC prerequisites (only matter if a jdbc connection exists).
    if jdbc_conns:
        check(
            OK if shutil.which("java") else FAIL,
            "Java (for JDBC)",
            "" if shutil.which("java") else "JDBC connections need a JVM on PATH",
        )
        check(
            OK if _has("jaydebeapi") else FAIL,
            "jaydebeapi (for JDBC)",
            "" if _has("jaydebeapi") else 'pip install -e ".[jdbc]"',
        )

    # 6. Context property files (externally owned; configurable location).
    for label, path in (
        ("connections context file", fp.CONNECTIONS_CONTEXT_FILE),
        ("runtime context file", fp.RUNTIME_CONTEXT_FILE),
    ):
        check(
            OK if path.exists() else WARN,
            label,
            str(path) if path.exists() else f"not found at {path} (set context_dir / TALEND_CONTEXT_DIR)",
        )

    # 7. Templates + jobs inventory.
    import template_mode

    check(OK, "templates", f"{len(template_mode.list_templates())} found: {template_mode.list_templates()}")
    jobs = list(fp.JOBS_DIR.glob("*.json")) if fp.JOBS_DIR.exists() else []
    check(OK, "job configs", f"{len(jobs)} in metadata/jobs")

    # Optional live connection test.
    if args.connect:
        import db_schema

        try:
            tables = db_schema.list_tables(args.connect)
            check(OK, f"live connect: {args.connect}", f"{len(tables)} tables")
        except Exception as e:  # noqa: BLE001
            check(FAIL, f"live connect: {args.connect}", str(e))


def main():
    parser = argparse.ArgumentParser(description="Preflight checks for the Talend framework.")
    parser.add_argument("--env", default=None, help="Environment to check (dev|test|prod).")
    parser.add_argument("--connect", default=None, help="Also live-test this DB connection.")
    args = parser.parse_args()

    fp.use_env(args.env)
    print(f"talend-doctor - environment '{fp.ENV}'\n" + "-" * 60)
    run(args)
    print("-" * 60)
    fails = sum(1 for lvl, _ in _results if lvl == FAIL)
    warns = sum(1 for lvl, _ in _results if lvl == WARN)
    print(f"{len(_results)} checks: {fails} failed, {warns} warnings")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
