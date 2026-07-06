"""
Integration smoke tests for the JDBC and template modes — they need the Studio
workspace + a live DB (+ Java for JDBC), so they SKIP automatically when those
aren't present. CI runs only tests/unit; run these locally with:

    venv/Scripts/python -m pytest tests/integration -q
"""

import importlib.util
import shutil
import subprocess
import sys

import pytest

import framework_paths as fp
import template_mode

BASE = fp.BASE
GEN = BASE / "generated"
PY = sys.executable
EXAMPLES = BASE / "metadata" / "examples"


def _generate(config):
    return subprocess.run(
        [PY, str(BASE / "scripts" / "generate_jobs_generic.py"), str(config), "--no-collision"],
        capture_output=True,
        text=True,
    )


_jdbc_ready = bool(
    shutil.which("java")
    and importlib.util.find_spec("jaydebeapi")
    and "chinook_jdbc" in fp.load_connections()
)
_template_ready = "V_DBtoFileFullLoad" in template_mode.list_templates()


@pytest.mark.skipif(not _jdbc_ready, reason="needs Java + jaydebeapi + chinook_jdbc connection")
def test_jdbc_mode_generates_tck_with_wrapper():
    r = _generate(EXAMPLES / "Load_JDBC_Album.json")
    assert r.returncode == 0, r.stderr[-1500:]
    item = (GEN / "Load_JDBC_Album_0.1.item").read_text(encoding="utf-8")
    # real tacokit JDBC nodes ...
    assert 'componentName="JDBCConnection"' in item
    assert 'componentName="JDBCInput"' in item
    assert "TACOKIT_COMPONENT_ID" in item
    # ... wrapped in the house scaffolding
    assert "tPrejob" in item and "SUCCESS_FLOW" in item and "End_Stats" in item


@pytest.mark.skipif(not _template_ready, reason="needs the workspace V_DBtoFileFullLoad template")
def test_template_mode_schema_swap():
    r = _generate(EXAMPLES / "Customer_FromTemplate.json")
    assert r.returncode == 0, r.stderr[-1500:]
    item = (GEN / "Customer_FromTemplate_0.1.item").read_text(encoding="utf-8")
    # schema swapped to Customer columns (Album columns gone) ...
    assert 'name="CustomerId"' in item
    assert 'name="AlbumId"' not in item
    # ... house wrapper preserved
    assert "SUCCESS_FLOW" in item and "tPrejob" in item
