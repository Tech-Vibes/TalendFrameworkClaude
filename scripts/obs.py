"""
Observability — central logging + run manifest (audit trail).

One place to configure logging so every CLI emits consistent, timestamped,
level-tagged output to BOTH the console and a per-run file under logs/, and to
record a machine-readable manifest of what each run did.

Logging
-------
  from obs import get_logger, new_run_id
  log = get_logger("generate")          # console + logs/<date>/run_<id>.log
  log.info("...")  log.warning("...")  log.error("...")

The run id (sortable, unique) ties the log file and the manifest together and is
printed once at startup, so an operator can correlate an Autosys failure with the
exact log + manifest.

Manifest
--------
  m = RunManifest("generate", run_id)
  m.add_job("Load_X", status="ok", config="metadata/jobs/Load_X.json", extra={...})
  m.write()                              # -> generated/manifests/manifest_<id>.json

The manifest captures: run id, command, environment, user, host, start/end time,
tool version, and per-item result + the SHA-256 of each input config (so a build
is reproducible/traceable). Time is injected (never Date.now()) for determinism
in tests; the CLIs stamp it from datetime at process start.
"""

import getpass
import hashlib
import json
import logging
import os
import socket
import sys
from datetime import datetime
from pathlib import Path

import framework_paths as fp

VERSION = "1.0.0"

_CONSOLE_FMT = "%(asctime)s %(levelname)-7s %(name)s | %(message)s"
_FILE_FMT = "%(asctime)s %(levelname)-7s %(name)s [%(funcName)s] | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

_configured: bool = False
_run_id: str | None = None
_log_file: Path | None = None


def _now() -> datetime:
    return datetime.now()


def new_run_id(now: datetime | None = None) -> str:
    """A sortable, unique-ish run id: YYYYmmdd_HHMMSS_<pid>."""
    now = now or _now()
    return f"{now:%Y%m%d_%H%M%S}_{os.getpid()}"


def current_run_id() -> str | None:
    return _run_id


def log_file_path() -> Path | None:
    return _log_file


def setup_logging(
    run_id: str | None = None,
    level: str | None = None,
    to_file: bool = True,
    now: datetime | None = None,
) -> str:
    """Configure root logging once. Level from arg or LOG_LEVEL env (default INFO).
    Returns the run id."""
    global _configured, _run_id, _log_file
    if _configured:
        return _run_id or new_run_id()

    now = now or _now()
    rid = run_id or new_run_id(now)
    _run_id = rid
    level = (level or os.environ.get("LOG_LEVEL", "INFO")).upper()

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for h in list(root.handlers):  # avoid duplicate handlers on re-entry
        root.removeHandler(h)

    console = logging.StreamHandler(sys.stderr)
    console.setLevel(getattr(logging, level, logging.INFO))
    console.setFormatter(logging.Formatter(_CONSOLE_FMT, _DATEFMT))
    root.addHandler(console)

    if to_file:
        log_dir = fp.LOG_DIR / f"{now:%Y%m%d}"
        log_dir.mkdir(parents=True, exist_ok=True)
        _log_file = log_dir / f"run_{rid}.log"
        fileh = logging.FileHandler(_log_file, encoding="utf-8")
        fileh.setLevel(logging.DEBUG)
        fileh.setFormatter(logging.Formatter(_FILE_FMT, _DATEFMT))
        root.addHandler(fileh)

    _configured = True
    logging.getLogger("obs").debug("logging configured: run_id=%s level=%s file=%s", rid, level, _log_file)
    return rid


def get_logger(name: str = "talendgen") -> logging.Logger:
    if not _configured:
        setup_logging()
    return logging.getLogger(name)


def file_sha256(path: str | Path) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


class RunManifest:
    """Accumulates a per-run audit record and writes it as JSON."""

    def __init__(
        self,
        command: str,
        run_id: str | None = None,
        env: str | None = None,
        now: datetime | None = None,
    ) -> None:
        self.start = now or _now()
        self.run_id = run_id or current_run_id() or new_run_id(self.start)
        self.command = command
        self.env = env or getattr(fp, "ENV", "dev")
        self.user = _safe(getpass.getuser)
        self.host = _safe(socket.gethostname)
        self.argv = sys.argv[1:]
        self.items: list[dict] = []

    def add_job(self, name: str, status: str, config=None, extra: dict | None = None) -> dict:
        rec: dict = {"job": name, "status": status}
        if config:
            rec["config"] = str(config)
            rec["config_sha256"] = file_sha256(config)
        if extra:
            rec["extra"] = extra
        self.items.append(rec)
        return rec

    def to_dict(self, end: datetime | None = None) -> dict:
        end = end or _now()

        def n(status: str) -> int:
            return sum(1 for i in self.items if i["status"] == status)

        return {
            "run_id": self.run_id,
            "command": self.command,
            "tool_version": VERSION,
            "environment": self.env,
            "user": self.user,
            "host": self.host,
            "argv": self.argv,
            "started_at": self.start.isoformat(timespec="seconds"),
            "ended_at": end.isoformat(timespec="seconds"),
            "total": len(self.items),
            "ok": n("ok"),
            "failed": n("failed"),
            "skipped": n("skipped"),
            "items": self.items,
        }

    def write(self, now: datetime | None = None) -> Path:
        out_dir = fp.OUTPUT_DIR / "manifests"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"manifest_{self.run_id}.json"
        path.write_text(json.dumps(self.to_dict(end=now), indent=2), encoding="utf-8")
        return path


def _safe(fn, default="unknown"):
    try:
        return fn()
    except Exception:  # noqa: BLE001 - identity lookups can fail in odd shells
        return default
