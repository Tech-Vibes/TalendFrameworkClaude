"""Unit tests for JDBC type mapping and connection detection (no JVM needed)."""

import db_schema
import presets
import talend_job_builder as tjb
import tck_jdbc


def test_jdbc_talend_type_mapping():
    assert db_schema.jdbc_talend_type(4) == "id_Integer"  # INTEGER
    assert db_schema.jdbc_talend_type(-5) == "id_Long"  # BIGINT
    assert db_schema.jdbc_talend_type(12) == "id_String"  # VARCHAR
    assert db_schema.jdbc_talend_type(-9) == "id_String"  # NVARCHAR
    assert db_schema.jdbc_talend_type(3) == "id_BigDecimal"  # DECIMAL
    assert db_schema.jdbc_talend_type(93) == "id_Date"  # TIMESTAMP
    assert db_schema.jdbc_talend_type(16) == "id_Boolean"  # BOOLEAN
    assert db_schema.jdbc_talend_type(2004) == "id_byte[]"  # BLOB
    assert db_schema.jdbc_talend_type(1111) == "id_String"  # OTHER -> default


def test_jdbc_settings_detects_and_expands(monkeypatch):
    monkeypatch.setenv("PG_PASS", "pw")
    cfg = {
        "jdbc": {
            "url": "jdbc:postgresql://h/db",
            "driver": "org.postgresql.Driver",
            "jar": "/d/pg.jar",
            "user": "u",
            "password": "${PG_PASS}",
        }
    }
    js = db_schema._jdbc_settings(cfg)
    assert js["driver"] == "org.postgresql.Driver"
    assert js["jars"] == ["/d/pg.jar"]  # single 'jar' normalised to a list
    assert js["password"] == "pw"  # ${ENV} expanded


def test_jdbc_settings_none_for_sqlalchemy_connection():
    assert db_schema._jdbc_settings({"url": "sqlite:///x.db"}) is None


def test_preset_jdbc_connection_self_contained(monkeypatch):
    # A connection declaring "jdbc" -> tJDBCInput, self-contained driver settings.
    monkeypatch.setattr(
        presets,
        "_load_connections",
        lambda: {
            "x": {
                "jdbc": {
                    "url": "jdbc:h2:mem",
                    "driver": "org.h2.Driver",
                    "jars": ["C:/d/h2-2.3.232.jar"],
                }
            }
        },
    )
    assert presets._db_component("x", "Input") == "tJDBCInput"
    s = presets._db_conn_settings("x")
    assert s["URL"] == '"jdbc:h2:mem"'  # literal, self-contained
    assert s["DRIVER_CLASS"] == '"org.h2.Driver"'
    assert s["DRIVER_JAR"] == ["h2-2.3.232.jar"]  # jar basename for the grid
    assert s["USER"] == "context.x_user"  # secret stays a context var


def test_jdbc_output_node_config():
    n = tck_jdbc.build_jdbc_output_node(
        "tDBOutput_1",
        "tDBConnection_1",
        "Album_copy",
        [{"name": "Id", "type": "id_Integer"}],
        data_action="INSERT",
        create_if_not_exists=True,
    )
    assert 'componentName="JDBCOutput"' in n
    assert tck_jdbc.TACOKIT_ID_OUTPUT in n
    assert 'configuration.dataSet.tableName" value="&quot;Album_copy&quot;"' in n
    assert 'configuration.dataAction" value="INSERT"' in n
    assert 'configuration.createTableIfNotExists" value="true"' in n
    assert 'name="CONNECTION" value="tDBConnection_1"' in n


def test_table_param_xml_emits_rows():
    xml = tjb.table_param_xml("DRIVER_JAR", ["a.jar", "b.jar"], [{"name": "JAR_NAME"}])
    assert xml.count("<elementValue") == 2
    assert 'elementRef="JAR_NAME" value="a.jar"' in xml
    assert 'field="TABLE" name="DRIVER_JAR"' in xml


def test_tck_component_guard_rejects_jdbc():
    import pytest

    import generate_jobs_generic as g

    with pytest.raises(ValueError, match="TCK runtime"):
        g._check_tck_components({"components": [{"type": "tJDBCInput", "role": "SOURCE"}]})
    # a classic component passes the guard
    g._check_tck_components({"components": [{"type": "tSQLiteInput", "role": "SOURCE"}]})
