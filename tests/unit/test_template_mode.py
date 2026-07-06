"""Unit tests for template-mode substitution helpers (no Studio/JVM needed)."""

import template_mode as tm


def test_sub_attr_replaces_value():
    text = '<elementParameter name="FILENAME" value="old.csv"/>'
    out = tm._sub_attr(text, "FILENAME", 'context.outDir+"/new.csv"')
    assert 'value="context.outDir+&quot;/new.csv&quot;"' in out
    assert "old.csv" not in out


def test_sub_in_node_scopes_to_one_component():
    text = (
        '<node componentName="JDBCInput"><elementParameter name="t" value="A"/></node>'
        '<node componentName="JDBCOutput"><elementParameter name="t" value="A"/></node>'
    )
    out = tm._sub_in_node(text, "JDBCOutput", "t", "B")
    # only the JDBCOutput node's value changed
    assert out.count('value="B"') == 1
    assert '<node componentName="JDBCInput"><elementParameter name="t" value="A"/>' in out


def test_sub_query_jdbc_vs_classic():
    jdbc = '<elementParameter name="configuration.dataSet.sqlQuery" value="&quot;a&quot;"/>'
    assert "SELECT 1" in tm._sub_query(jdbc, '"SELECT 1"')
    classic = '<elementParameter name="QUERY" value="&quot;a&quot;"/>'
    assert "SELECT 2" in tm._sub_query(classic, '"SELECT 2"')


def test_reid_remaps_all_internal_ids_consistently():
    text = 'a="_AAAAAAAAAAAAAAAAAAAAAA" b="_AAAAAAAAAAAAAAAAAAAAAA" c="_BBBBBBBBBBBBBBBBBBBBBB"'
    out = tm._reid(text, "JobX", "0.1")
    # original ids gone
    assert "_AAAAAAAAAAAAAAAAAAAAAA" not in out
    assert "_BBBBBBBBBBBBBBBBBBBBBB" not in out
    # same source id maps to the same new id (consistency)
    new_ids = __import__("re").findall(r'"(_[0-9a-f]+)"', out)
    assert new_ids[0] == new_ids[1] != new_ids[2]


def test_reid_deterministic_for_same_job():
    text = 'x="_CCCCCCCCCCCCCCCCCCCCCC"'
    assert tm._reid(text, "J", "0.1") == tm._reid(text, "J", "0.1")


# --- schema-swap detection -------------------------------------------------

_FLOW = (
    '<talendfile:ProcessType xmlns:talendfile="x">'
    '<node componentName="tSQLiteInput"><elementParameter name="UNIQUE_NAME" value="src"/>'
    '<metadata connector="FLOW" name="src"><column name="Old"/></metadata></node>'
    '<node componentName="tFileOutputDelimited"><elementParameter name="UNIQUE_NAME" value="tgt"/>'
    '<metadata connector="FLOW" name="row1"><column name="Old"/></metadata></node>'
    '<node componentName="tContextLoad"><elementParameter name="UNIQUE_NAME" value="ctx"/></node>'
    '<connection connectorName="FLOW" label="ctxrow" source="rdr" target="ctx"/>'
    '<connection connectorName="FLOW" label="row1" source="src" target="tgt"/>'
    "</talendfile:ProcessType>"
)


def test_detect_flow_ignores_context_load():
    src, tgt, row, has_tmap = tm._detect_flow(_FLOW)
    assert (src, tgt, row, has_tmap) == ("src", "tgt", "row1", False)


def test_swap_schema_refuses_tmap():
    txt = _FLOW.replace('componentName="tFileOutputDelimited"', 'componentName="tMap"')
    out, note = tm._swap_schema(txt, [{"name": "New", "type": "id_String"}])
    assert "tMap" in note and out == txt  # unchanged


def test_swap_schema_replaces_columns():
    out, note = tm._swap_schema(_FLOW, [{"name": "NewCol", "type": "id_String"}])
    assert "NewCol" in out and "Old" not in out
    assert "schema-swapped 1 columns" in note
