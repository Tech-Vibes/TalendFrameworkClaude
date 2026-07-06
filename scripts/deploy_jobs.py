"""
Deploy generated Talend jobs into the Studio workspace
======================================================

Copies generated <Job>_<ver>.item / .properties pairs from generated/ into a
Talend Studio workspace "process" folder (or a subfolder of it), safely:

  * creates the destination folder if needed;
  * backs up any files it would overwrite into a timestamped backup folder;
  * rewrites each .properties ItemState `path` to match the destination
    subfolder, so the job shows up under that folder in the Studio repository;
  * warns if a generated internal id already exists in OTHER jobs in the
    workspace (id collision -> would corrupt the repository).

Usage
-----
  python scripts/deploy_jobs.py                       # deploy ALL generated jobs to the default demo folder
  python scripts/deploy_jobs.py Load_Customers_File   # deploy specific job(s) by name
  python scripts/deploy_jobs.py --target "C:/.../process/demo"
  python scripts/deploy_jobs.py --dry-run             # show what would happen, change nothing
"""

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

import framework_paths as fp
import obs

BASE = fp.BASE

ID_PATTERN = re.compile(r'(?:xmi:id|id|property|state|item|process)="(_[^"]+)"')


def collect_ids(text):
    return {m for m in ID_PATTERN.findall(text) if m.startswith("_")}


def repository_subpath(target_dir):
    """Repository folder path for the destination, relative to process/ root.

    Talend stores a job's repository folder in the .properties ItemState
    `path` attribute (e.g. "demo" or "demo/sub"). Jobs at the process root use
    an empty path.
    """
    target_dir = target_dir.resolve()
    try:
        rel = target_dir.relative_to(fp.WORKSPACE_PROCESS.resolve())
    except ValueError:
        # Destination is not under the known process root; leave path empty.
        return ""
    rel_str = rel.as_posix()
    return "" if rel_str == "." else rel_str


def fix_properties_path(prop_text, subpath):
    """Set the ItemState path attribute to the destination subfolder."""
    return re.sub(
        r'(<TalendProperties:ItemState[^>]*\bpath=")[^"]*(")',
        rf"\g<1>{subpath}\g<2>",
        prop_text,
        count=1,
    )


def scan_workspace_ids(exclude_files):
    """Map id -> set(job stems) for every job in the workspace, excluding the
    files we are about to (re)deploy."""
    exclude = {p.resolve() for p in exclude_files}
    id_owner = {}
    process_root = fp.WORKSPACE_PROCESS
    if not process_root.exists():
        return id_owner
    for path in process_root.rglob("*"):
        if path.suffix.lower() not in {".item", ".properties"}:
            continue
        if path.resolve() in exclude:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for cid in collect_ids(text):
            id_owner.setdefault(cid, set()).add(path.stem)
    return id_owner


def find_job_pairs(src_dir, names):
    """Return [(item_path, prop_path, stem), ...] for jobs in src_dir."""
    pairs = []
    for item in sorted(src_dir.glob("*.item")):
        prop = item.with_suffix(".properties")
        if not prop.exists():
            continue
        stem = item.stem  # e.g. Load_Customers_File_0.1
        job_name = re.sub(r"_\d+\.\d+$", "", stem)
        if names and job_name not in names and stem not in names:
            continue
        pairs.append((item, prop, stem))
    return pairs


def main():
    parser = argparse.ArgumentParser(description="Deploy generated Talend jobs into the workspace.")
    parser.add_argument("names", nargs="*", help="Job names to deploy (default: all generated).")
    parser.add_argument(
        "--target",
        type=Path,
        default=None,
        help="Destination process folder (default: .../process/<deploy_subfolder>).",
    )
    parser.add_argument("--src", type=Path, default=None, help="Source folder of generated jobs.")
    parser.add_argument("--env", default=None, help="Active environment (dev|test|prod). Sets TALEND_ENV.")
    parser.add_argument("--dry-run", action="store_true", help="Show actions without changing anything.")
    parser.add_argument(
        "--allow-collision",
        action="store_true",
        help="Deploy even if generated ids collide with other workspace jobs (NOT recommended).",
    )
    args = parser.parse_args()

    fp.use_env(args.env)
    src = args.src or fp.OUTPUT_DIR
    target = args.target or fp.DEPLOY_TARGET

    obs.setup_logging()
    log = obs.get_logger("deploy")
    manifest = obs.RunManifest("deploy")

    pairs = find_job_pairs(src, set(args.names))
    if not pairs:
        log.error("No matching generated jobs found in %s", src)
        sys.exit(2)

    subpath = repository_subpath(target)
    log.info(
        "env=%s src=%s -> %s (repo path '%s'), %d job(s)%s",
        fp.ENV,
        src,
        target,
        subpath or "(process root)",
        len(pairs),
        " [DRY RUN]" if args.dry_run else "",
    )

    # ID collision check against the rest of the workspace.
    deploy_files = [p for pair in pairs for p in pair[:2]]
    dest_existing = [target / f"{stem}.item" for *_x, stem in pairs] + [
        target / f"{stem}.properties" for *_x, stem in pairs
    ]
    id_owner = scan_workspace_ids(exclude_files=deploy_files + dest_existing)

    collisions = []
    for item, prop, stem in pairs:
        ids = collect_ids(item.read_text(encoding="utf-8", errors="ignore"))
        ids |= collect_ids(prop.read_text(encoding="utf-8", errors="ignore"))
        for cid in ids:
            if cid in id_owner:
                collisions.append((stem, cid, sorted(id_owner[cid])))
    if collisions:
        log.error("%d id collision(s) with existing workspace jobs:", len(collisions))
        for stem, cid, owners in collisions[:10]:
            log.error("  %s: id %s also in %s", stem, cid, owners)
        if not args.allow_collision:
            log.error(
                "Refusing to deploy (would corrupt the repository). "
                "Re-generate with the workspace id scan enabled, or pass --allow-collision."
            )
            sys.exit(3)
        log.warning("Proceeding despite collisions (--allow-collision).")

    if not args.dry_run:
        target.mkdir(parents=True, exist_ok=True)

    backup_dir = target / "_backup" / datetime.now().strftime("%Y%m%d_%H%M%S")
    backed_up = 0
    deployed = 0
    failed = 0

    for item, prop, stem in pairs:
        dest_item = target / item.name
        dest_prop = target / prop.name
        try:
            for dest in (dest_item, dest_prop):  # back up before overwrite
                if dest.exists():
                    if not args.dry_run:
                        backup_dir.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(dest, backup_dir / dest.name)
                    backed_up += 1

            prop_text = fix_properties_path(prop.read_text(encoding="utf-8"), subpath)
            if args.dry_run:
                log.info("  would deploy %s (path='%s')", stem, subpath)
            else:
                shutil.copy2(item, dest_item)
                dest_prop.write_text(prop_text, encoding="utf-8")
                log.info("  deployed %s", stem)
            manifest.add_job(stem, status="dry-run" if args.dry_run else "ok", extra={"target": str(target)})
            deployed += 1
        except OSError as error:
            log.error("  FAILED %s: %s", stem, error)
            manifest.add_job(stem, status="failed", extra={"error": str(error)})
            failed += 1

    manifest_path = manifest.write()
    log.info(
        "%sDeployed %d job(s); backed up %d file(s); %d failed.",
        "DRY RUN: " if args.dry_run else "",
        deployed,
        backed_up,
        failed,
    )
    if backed_up and not args.dry_run:
        log.info("Backups at: %s", backup_dir)
    log.info("Manifest: %s   Log: %s", manifest_path, obs.log_file_path())
    if not args.dry_run:
        log.info("In Talend Studio, refresh the Repository (F5) to see the jobs.")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
