"""Unit tests for the extracted tjbuild leaf modules."""

from tjbuild import datatypes as dt
from tjbuild import ids, runscripts, schema, validate

# --- datatypes -------------------------------------------------------------


def test_norm_type_aliases_and_passthrough():
    assert dt.norm_type("integer") == "id_Integer"
    assert dt.norm_type("VARCHAR") == "id_String"
    assert dt.norm_type("id_Date") == "id_Date"  # already id_* -> passthrough
    assert dt.norm_type("") == "id_String"  # default


def test_xml_escape_specials():
    assert dt.xml_escape('a & b "c" <d>') == "a &amp; b &quot;c&quot; &lt;d&gt;"
    assert dt.xml_escape(None) == ""


def test_is_expression():
    assert dt.is_expression("context.inDir")
    assert dt.is_expression('"literal"')
    assert not dt.is_expression("plain")


# --- ids -------------------------------------------------------------------


def test_idfactory_deterministic_and_unique():
    a = [ids.IdFactory("job|0.1").new(f"n{i}") for i in range(5)]
    b = [ids.IdFactory("job|0.1").new(f"n{i}") for i in range(5)]
    assert a == b  # same seed -> identical ids (reproducible)
    assert len(set(a)) == 5  # all unique
    assert all(x.startswith("_") for x in a)


def test_idfactory_avoids_taken():
    f = ids.IdFactory("seed", taken={"_x"})
    assert f.new() != "_x"


# --- schema ----------------------------------------------------------------


def test_normalize_schema_defaults():
    out = schema.normalize_schema([{"name": "Id", "type": "int", "key": True}])
    assert out[0]["type"] == "id_Integer"
    assert out[0]["key"] is True
    assert out[0]["nullable"] is True
    assert out[0]["target_name"] == "Id"


def test_column_xml_has_name_and_type():
    line = schema.column_xml({"name": "Total", "type": "decimal"})
    assert 'name="Total"' in line and 'type="id_BigDecimal"' in line


# --- runscripts ------------------------------------------------------------


def test_build_run_scripts_emits_sh_and_bat():
    sh, bat = runscripts.build_run_scripts({"job_name": "J", "runtime": {"jvm_xmx": "4g"}})
    assert 'JOB_NAME="J"' in sh and "_run.sh" in sh and "Xmx${JVM_XMX}" in sh
    assert "set JOB_NAME=J" in bat and "set JVM_XMX=4g" in bat


# --- validate --------------------------------------------------------------


def test_validate_flags_dangling_connection():
    bad = (
        '<talendfile:ProcessType xmlns:talendfile="x">'
        '<node componentName="tFileInputDelimited">'
        '<elementParameter name="UNIQUE_NAME" value="src"/></node>'
        '<connection source="src" target="ghost" connectorName="FLOW"/>'
        "</talendfile:ProcessType>"
    )
    problems = validate.validate_item_structure(bad)
    assert any("ghost" in p for p in problems)


def test_validate_clean_item_has_no_problems():
    ok = (
        '<talendfile:ProcessType xmlns:talendfile="x">'
        '<node componentName="tFileInputDelimited">'
        '<elementParameter name="UNIQUE_NAME" value="src"/></node>'
        "</talendfile:ProcessType>"
    )
    assert validate.validate_item_structure(ok) == []
