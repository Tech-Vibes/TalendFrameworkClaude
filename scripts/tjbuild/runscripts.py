"""Runtime knobs and the Autosys/cron run-wrapper (.sh/.bat) generation.

Pure leaf module: turns a job spec's `runtime` block into env-overridable run
scripts. Not deployed to the Studio workspace — used on the run host.
"""

RUNTIME_KNOBS = {
    "threads": ("threadCount", "id_Integer"),
    "commitEvery": ("commitEvery", "id_Integer"),
    "batchSize": ("batchSize", "id_Integer"),
    "rowLimit": ("rowLimit", "id_Integer"),
    "logLevel": ("logLevel", "id_String"),
}


def runtime_context_params(spec):
    """(name, type, default) for each runtime knob the config declares."""
    rt = spec.get("runtime", {})
    return [(cname, ctype, str(rt[key])) for key, (cname, ctype) in RUNTIME_KNOBS.items() if key in rt]


def build_run_scripts(spec):
    """Generate a `.sh` and `.bat` run wrapper for the built Talend artifact.
    Every value is env-overridable (Autosys/cron pass env or --context_param);
    JVM via JVM_XMX/JVM_XMS. Returns (sh_text, bat_text)."""
    job = spec["job_name"]
    rt = spec.get("runtime", {})
    xms = rt.get("jvm_xms", "512m")
    xmx = rt.get("jvm_xmx", "2g")

    # Context params to pass through: runtime knobs + common paths + S3.
    passes = []  # (context_name, default)
    for key, (cname, _t) in RUNTIME_KNOBS.items():
        if key in rt:
            passes.append((cname, str(rt[key])))
    for p in ("inDir", "outDir", "stagingDir"):
        passes.append((p, ""))
    if spec.get("s3"):
        passes += [("s3Bucket", spec["s3"].get("bucket", "")), ("s3Prefix", spec["s3"].get("prefix", ""))]

    def env(name):
        return name.upper()

    sh_assign = "\n".join(f'{env(c)}="${{{env(c)}:-{d}}}"' for c, d in passes)
    sh_args = " \\\n  ".join(f'--context_param {c}="${{{env(c)}}}"' for c, _ in passes)
    sh = f'''#!/bin/sh
# Generated run wrapper for {job}. Override any value via environment variable.
# Autosys/cron: set env (e.g. JVM_XMX=4g THREADCOUNT=8 INDIR=/data/in) and call this.
set -e
JOB_NAME="{job}"
JOB_HOME="${{JOB_HOME:-/opt/talend/jobs/${{JOB_NAME}}}}"   # unpacked Build-Job artifact

# JVM (the built {job}_run.sh reads JAVA_OPTS; else set Xmx in the build settings)
JVM_XMS="${{JVM_XMS:-{xms}}}"
JVM_XMX="${{JVM_XMX:-{xmx}}}"
export JAVA_OPTS="-Xms${{JVM_XMS}} -Xmx${{JVM_XMX}} ${{JAVA_OPTS}}"

# Runtime context overrides
{sh_assign}

exec sh "${{JOB_HOME}}/${{JOB_NAME}}_run.sh" \\
  {sh_args} \\
  "$@"
'''

    bat_assign = "\n".join(f'if "%{env(c)}%"=="" set {env(c)}={d}' for c, d in passes)
    bat_args = " ^\n  ".join(f'--context_param {c}="%{env(c)}%"' for c, _ in passes)
    bat = f"""@echo off
REM Generated run wrapper for {job}. Override any value via environment variable.
set JOB_NAME={job}
if "%JOB_HOME%"=="" set JOB_HOME=C:\\talend\\jobs\\{job}
if "%JVM_XMS%"=="" set JVM_XMS={xms}
if "%JVM_XMX%"=="" set JVM_XMX={xmx}
set JAVA_OPTS=-Xms%JVM_XMS% -Xmx%JVM_XMX% %JAVA_OPTS%
{bat_assign}
call "%JOB_HOME%\\%JOB_NAME%_run.bat" ^
  {bat_args} ^
  %*
"""
    return sh, bat
