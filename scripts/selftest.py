"""
Framework smoke test
=====================
Generates a FIXED set of fixture jobs (tests/fixtures/*.json), checks the
.item/.properties are well-formed, and asserts the key structural facts per
feature (tMap namespace, lookup lineStyle, router outputs, watermark, DB
auto-fetch, wrapper scaffolding, properties link).

The fixtures are dedicated to this test and independent of metadata/jobs/, so
clearing or changing your live job catalog never breaks the regression suite.

  python scripts/selftest.py
Exit code 0 = all passed.
"""

import re
import subprocess
import sys
from pathlib import Path

from lxml import etree

BASE = Path(__file__).resolve().parent.parent
FIXTURES = BASE / "tests" / "fixtures"
GEN = BASE / "generated" / "_selftest"  # dedicated output, never deployed
PY = sys.executable

checks = []


def check(name, ok, detail=""):
    checks.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))


def item(job):
    return (GEN / f"{job}_0.1.item").read_text(encoding="utf-8")


def main():
    fixtures = sorted(FIXTURES.glob("*.json"))
    if not fixtures:
        sys.exit(f"No fixtures found under {FIXTURES}")
    GEN.mkdir(parents=True, exist_ok=True)
    print(f"Generating {len(fixtures)} fixture job(s) into {GEN} ...")
    r = subprocess.run(
        [
            PY,
            str(BASE / "scripts" / "generate_jobs_generic.py"),
            *[str(f) for f in fixtures],
            "--out",
            str(GEN),
            "--no-collision",
        ],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        print(r.stdout[-2000:])
        print(r.stderr[-2000:])
        sys.exit("Generation failed")

    print("\nWell-formedness:")
    bad = 0
    for f in sorted(list(GEN.glob("*.item")) + list(GEN.glob("*.properties"))):
        try:
            etree.parse(str(f))
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"  [FAIL] {f.name}: {e}")
    check("all .item/.properties well-formed", bad == 0, f"{bad} malformed")

    print("\nFeature assertions:")

    # tMap join job
    j = item("Load_Employee_Join")
    check("join: TalendMapper namespace declared", "xmlns:TalendMapper=" in j)
    check(
        "join: lookup connection lineStyle=8",
        bool(re.search(r'label="row2" lineStyle="8"[^>]*target="tMap_1"', j)),
    )
    check("join: output expressions present", 'expression="row1.EmployeeId"' in j)
    check("join: no duplicate row1 label", len(re.findall(r'connectorName="FLOW" label="row1"', j)) == 1)

    # Delta router
    r2 = item("Load_Employee_Delta_Router")
    check(
        "router: two filtered outputs",
        'expressionFilter="row2.EmployeeId == null"' in r2
        and 'expressionFilter="row2.EmployeeId != null"' in r2,
    )
    check("router: routes to two targets", 'metaname="inserts"' in r2 and 'metaname="updates"' in r2)
    check("router: per-output counts in End_Stats", "inserts_COUNT" in r2 and "updates_COUNT" in r2)

    # Watermark
    w = item("Load_Orders_Watermark")
    check("watermark: output filter on timestamp", ".after(TalendDate.parseDate(" in w)
    check("watermark: reads + writes state file", "readAllBytes" in w and "Files.write" in w)
    check("watermark: context vars declared", 'name="lastWatermark"' in w and 'name="newWatermark"' in w)

    # DB auto-fetch + auto SELECT
    d = item("Load_Clients_DB_AutoMap")
    check("db: schema fetched (id column id_Integer)", bool(re.search(r'name="id"[^>]*type="id_Integer"', d)))
    check("db: SELECT auto-built", "SELECT id, firstname" in d.replace("&quot;", ""))

    # Wrapper scaffolding (every wrapped job)
    for job in ["Load_Customers_File", "Load_Orders_DB_to_File", "Load_Employee_Join"]:
        t = item(job)
        ok = (
            "SUCCESS_FLOW" in t
            and "tContextLoad" in t
            and '<author href="../../talend.project#'
            in (GEN / f"{job}_0.1.properties").read_text(encoding="utf-8")
        )
        check(f"wrapper+properties intact: {job}", ok)

    # SUCCESS_FLOW joblet node + trigger are both activated and fired from End_Stats.
    sf = item("Load_Customers_File")
    sf_conn = re.search(r'<connection\b[^>]*target="SUCCESS_FLOW_1">.*?</connection>', sf, re.S)
    sf_node = re.search(r'<node componentName="SUCCESS_FLOW".*?</node>', sf, re.S)
    check(
        "success_flow: trigger active from End_Stats",
        bool(sf_conn)
        and 'name="ACTIVATE" value="true"' in sf_conn.group(0)
        and 'source="tJava_1"' in sf_conn.group(0),
    )
    check(
        "success_flow: joblet node activated",
        bool(sf_node) and 'name="ACTIVATE" value="true"' in sf_node.group(0),
    )

    # ERROR_TRACING joblet node activated (startable subjob, no trigger).
    et_node = re.search(r'<node componentName="ERROR_TRACING".*?</node>', sf, re.S)
    check(
        "error_tracing: joblet node activated",
        bool(et_node) and 'name="ACTIVATE" value="true"' in et_node.group(0),
    )

    print("\n" + "=" * 60)
    passed = sum(1 for _, ok, _ in checks if ok)
    print(f"{passed}/{len(checks)} checks passed")
    sys.exit(0 if passed == len(checks) else 1)


if __name__ == "__main__":
    main()
