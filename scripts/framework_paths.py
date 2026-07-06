"""
Central configuration & paths — the ONE place that resolves the environment.

Every script imports from here instead of hardcoding paths or re-reading config.
Resolution order (highest precedence first):

  1. Environment variables           e.g. TALEND_STUDIO, TALEND_ENV
  2. Per-environment overlay         metadata/env/<TALEND_ENV>.json
  3. Base config                     metadata/framework.json
  4. Built-in defaults

Environment separation
----------------------
Pick the active environment with the TALEND_ENV variable (default "dev"), or the
`--env` flag on the CLIs (which sets TALEND_ENV then calls reload()). An overlay
file `metadata/env/<env>.json` overrides any base key, so prod never shares a DB
or deploy target with dev:

  metadata/framework.json            { "env": "dev" }
  metadata/env/prod.json             { "studio_install": "D:/Talend-prod",
                                       "deploy_subfolder": "prod",
                                       "connections_file": "db_connections.prod.json" }

Secrets
-------
Connection URLs (and any config string) may reference environment variables with
${VAR} or ${VAR:-default}. They are expanded at load time, so no password is ever
stored in the repo:

  "url": "mysql+pymysql://${SALES_USER}:${SALES_PASS}@${SALES_HOST}:3306/sales"

  python scripts/framework_paths.py          # print the resolved environment
"""

import json
import os
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
METADATA_DIR = BASE / "metadata"

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")

# Declared here (with placeholder defaults) so they are statically typed and
# visible; _resolve() — called at import, and again by reload()/use_env —
# overwrites them with the real, environment-specific values.
ENV: str = "dev"
STUDIO_INSTALL: Path = BASE
WORKSPACE: Path = BASE
WORKSPACE_PROCESS: Path = BASE
WORKSPACE_METADATA: Path = BASE
DEPLOY_SUBFOLDER: str = "demo"
DEPLOY_TARGET: Path = BASE
DEFAULT_FILE_DIR: str = ""
JOBS_DIR: Path = METADATA_DIR / "jobs"
PRESETS_DIR: Path = METADATA_DIR / "presets"
TEMPLATE_DIR: Path = BASE / "templates"
OUTPUT_DIR: Path = BASE / "generated"
LOG_DIR: Path = BASE / "logs"
CATALOG: Path = METADATA_DIR / "component_catalog.json"
CONNECTIONS_FILE: Path = METADATA_DIR / "db_connections.json"
# Context property files are admin/developer-OWNED and live wherever you point
# them (a shared drive, a config repo, ...). The framework READS them; it does
# not own them. Configure their location, not just contents.
CONTEXT_DIR: Path = METADATA_DIR
CONNECTIONS_CONTEXT_FILE: Path = METADATA_DIR / "connections_context.properties"
RUNTIME_CONTEXT_FILE: Path = METADATA_DIR / "runtime_context.properties"
CONTEXT_FILE: Path = METADATA_DIR / "context.properties"


class ConfigError(RuntimeError):
    """Raised when configuration is missing or a required secret is unset."""


def expand_env(value):
    """Expand ${VAR} / ${VAR:-default} in a string from os.environ.

    A ${VAR} with no default and no environment value raises ConfigError, so a
    missing secret fails loudly at load time instead of connecting with a blank
    password. Non-strings pass through unchanged.
    """
    if not isinstance(value, str):
        return value

    def _sub(match):
        name, default = match.group(1), match.group(2)
        if name in os.environ:
            return os.environ[name]
        if default is not None:
            return default
        raise ConfigError(
            f"Required environment variable ${{{name}}} is not set "
            "(referenced in configuration). Set it (or provide a ${VAR:-default})."
        )

    return _ENV_VAR_RE.sub(_sub, value)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def _load_cfg():
    """Base framework.json overlaid by the active environment's overlay file."""
    base = _read_json(METADATA_DIR / "framework.json")
    env = os.environ.get("TALEND_ENV") or base.get("env") or "dev"
    overlay = _read_json(METADATA_DIR / "env" / f"{env}.json")
    cfg = {**base, **overlay}
    cfg["env"] = env
    return cfg


# --- resolved configuration (recomputed by reload()) -----------------------


def _resolve():
    """(Re)compute all module-level config from the current environment."""
    g = globals()
    cfg = _load_cfg()
    g["_cfg"] = cfg
    g["ENV"] = cfg["env"]

    g["STUDIO_INSTALL"] = Path(
        os.environ.get("TALEND_STUDIO")
        or cfg.get("studio_install")
        or r"C:\TOS_DI-V8.0.120250226\Talend-Studio-20250226_1030-V8.0.1"
    )

    project = cfg.get("workspace_project", "TalendCloud-908685576/TALENDCLOUD")
    g["WORKSPACE"] = g["STUDIO_INSTALL"] / "workspace" / Path(project)
    g["WORKSPACE_PROCESS"] = g["WORKSPACE"] / "process"
    g["WORKSPACE_METADATA"] = g["WORKSPACE"] / "metadata"

    g["DEPLOY_SUBFOLDER"] = cfg.get("deploy_subfolder", "demo")
    g["DEPLOY_TARGET"] = g["WORKSPACE_PROCESS"] / g["DEPLOY_SUBFOLDER"]

    g["DEFAULT_FILE_DIR"] = cfg.get(
        "default_file_dir", str(g["STUDIO_INSTALL"] / "workspace").replace("\\", "/")
    )

    # Framework folders.
    g["JOBS_DIR"] = METADATA_DIR / "jobs"
    g["PRESETS_DIR"] = METADATA_DIR / "presets"
    g["TEMPLATE_DIR"] = BASE / "templates"
    g["OUTPUT_DIR"] = BASE / "generated"
    g["LOG_DIR"] = BASE / "logs"
    g["CATALOG"] = METADATA_DIR / "component_catalog.json"
    g["CONNECTIONS_FILE"] = METADATA_DIR / cfg.get("connections_file", "db_connections.json")

    # Context property files — location configurable (env var > framework.json >
    # default metadata/). Relative paths resolve against the framework root; the
    # files are owned/maintained externally (admin: connections, dev: runtime).
    def _abs(p):
        p = Path(p)
        return p if p.is_absolute() else (BASE / p)

    ctx_dir = _abs(os.environ.get("TALEND_CONTEXT_DIR") or cfg.get("context_dir") or METADATA_DIR)
    g["CONTEXT_DIR"] = ctx_dir
    g["CONNECTIONS_CONTEXT_FILE"] = _abs(
        cfg.get("connections_context_file") or ctx_dir / "connections_context.properties"
    )
    g["RUNTIME_CONTEXT_FILE"] = _abs(
        cfg.get("runtime_context_file") or ctx_dir / "runtime_context.properties"
    )
    g["CONTEXT_FILE"] = _abs(cfg.get("context_file") or ctx_dir / "context.properties")


def reload() -> None:
    """Re-resolve config (call after changing TALEND_ENV, e.g. from --env)."""
    _resolve()


def use_env(env: str | None) -> None:
    """Switch the active environment (sets TALEND_ENV) and re-resolve."""
    if env:
        os.environ["TALEND_ENV"] = env
        _resolve()


def load_connections(expand: bool = False) -> dict:
    """The DB connection registry with private (`_`-prefixed) keys stripped.

    Secret expansion is LAZY by default: a job that uses only one connection
    must not fail because an *unrelated* entry references an unset ${SECRET}.
    Pass expand=True only when you intend to resolve every entry's secrets
    (and want it to fail if any are missing). Use connection_url(name) to
    resolve a single connection at point-of-use.
    """
    if not CONNECTIONS_FILE.exists():
        return {}
    data = json.loads(CONNECTIONS_FILE.read_text(encoding="utf-8"))
    out = {}
    for name, cfg in data.items():
        if name.startswith("_"):
            continue
        if isinstance(cfg, dict):
            cfg = dict(cfg)
            if "url" in cfg and expand:
                cfg["url"] = expand_env(cfg["url"])
        elif expand:
            cfg = expand_env(cfg)
        out[name] = cfg
    return out


def connection_url(name: str) -> str:
    """The env-expanded SQLAlchemy URL for ONE named connection (resolved here,
    at point-of-use, so only this connection's secrets need to be set)."""
    conns = load_connections(expand=False)
    if name not in conns:
        raise KeyError(f"Connection '{name}' not in {CONNECTIONS_FILE}. Defined: {sorted(conns)}")
    cfg = conns[name]
    url = cfg["url"] if isinstance(cfg, dict) else str(cfg)
    return expand_env(url)


_resolve()


if __name__ == "__main__":
    print(f"{'ENV':20} = {ENV}")
    for name in [
        "STUDIO_INSTALL",
        "WORKSPACE_PROCESS",
        "WORKSPACE_METADATA",
        "DEPLOY_TARGET",
        "DEFAULT_FILE_DIR",
        "CATALOG",
        "CONNECTIONS_FILE",
        "LOG_DIR",
    ]:
        print(f"{name:20} = {globals()[name]}")
    conns = load_connections(expand=False)
    print(f"{'connections':20} = {sorted(conns)}")
