"""Unit tests for tRowGenerator node generation (VALUES table + FUNCTION_INFO)."""

import talend_job_builder as tjb


def _node(schema, nb=10):
    comp = {"type": "tRowGenerator", "name": "tRowGenerator_1", "settings": {"NB_ROWS": str(nb)}}
    cat = {"version": "0.102"}
    return tjb.build_rowgenerator_node(comp, cat, schema, (64, 240))


def test_default_sequence_for_integer_key():
    expr, info = tjb._rowgen_parts({"name": "Id", "type": "id_Integer", "key": True}, True)
    assert expr == 'Numeric.sequence("s1" ,1 ,1 )'
    assert info["NAME"] == "sequence" and info["PARAMETER_CLASS_NAME"] == "Numeric"
    assert [p["PARAMETER_VALUE"] for p in info["PARAMETERS"]] == ['"s1" ', "1 ", "1 "]


def test_default_random_for_plain_integer():
    expr, _ = tjb._rowgen_parts({"name": "N", "type": "id_Integer"}, False)
    assert expr == "Numeric.random(1 ,100 )"


def test_raw_string_generator_used_verbatim():
    expr, info = tjb._rowgen_parts(
        {"name": "D", "type": "id_Date", "generator": 'TalendDate.getRandomDate("2000-01-01" ,"2026-01-01" )'},
        False,
    )
    assert expr == 'TalendDate.getRandomDate("2000-01-01" ,"2026-01-01" )'
    # best-effort parse: class + method recovered, params left empty (still runs).
    assert info["NAME"] == "getRandomDate" and info["PARAMETER_CLASS_NAME"] == "TalendDate"


def test_dict_generator_full_fidelity():
    expr, info = tjb._rowgen_parts(
        {
            "name": "Dept",
            "type": "id_Integer",
            "generator": {"class": "Numeric", "name": "random",
                          "params": [{"name": "min value", "value": "1 "}, {"name": "max value", "value": "10 "}]},
        },
        False,
    )
    assert expr == "Numeric.random(1 ,10 )"
    assert info["PARAMETERS"][0] == {"PARAMETER_NAME": "min value", "PARAMETER_VALUE": "1 "}


def test_node_has_values_table_and_function_info():
    node = _node([
        {"name": "EmpId", "type": "integer", "key": True},
        {"name": "EmpName", "type": "string", "generator": "TalendDataGenerator.getFirstName()"},
    ])
    assert 'name="NB_ROWS" value="10"' in node
    assert 'elementRef="SCHEMA_COLUMN" value="EmpId" id="0"' in node
    assert 'elementRef="ARRAY" value="Numeric.sequence(&quot;s1&quot; ,1 ,1 )" id="1"' in node
    assert node.count("FUNCTION_INFO") == 2          # one per column
    assert 'name="CONNECTION_FORMAT" value="row"' in node
    # metadata columns must be well-formed (opened + closed, not self-closed).
    assert node.count("<column ") == node.count("</column>") == 2
