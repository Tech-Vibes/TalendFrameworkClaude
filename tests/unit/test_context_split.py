"""Unit tests for the connection/runtime context-properties split."""

import connections as c


def test_is_conn_key_classification():
    conn_keys = {"mysql_host", "SQLiteDBPath"}
    # connection keys (by membership, by suffix, and SQLiteDBPath)
    assert c._is_conn_key("mysql_host", conn_keys)
    assert c._is_conn_key("oracle_hr_user", conn_keys)  # suffix _user
    assert c._is_conn_key("chinook_jdbc_pass", conn_keys)  # suffix _pass
    assert c._is_conn_key("SQLiteDBPath", conn_keys)
    # runtime keys are NOT connection keys
    assert not c._is_conn_key("inDir", conn_keys)
    assert not c._is_conn_key("threadCount", conn_keys)
    assert not c._is_conn_key("commitEvery", conn_keys)


def test_read_properties_skips_comments(tmp_path):
    p = tmp_path / "x.properties"
    p.write_text("# header\n\nfoo=bar\nbaz = qux \n! also comment\n", encoding="utf-8")
    assert c._read_properties(p) == {"foo": "bar", "baz": "qux"}


def test_runtime_defaults_present():
    # the runtime file always carries the standard knobs/paths
    for k in ("inDir", "outDir", "threadCount", "commitEvery", "maxRejects", "jvm_xmx"):
        assert k in c.RUNTIME_DEFAULTS


def test_parse_resilient_to_env_placeholders():
    info = c.parse("mysql+pymysql://${U}:${P}@${H:-localhost}:${PORT:-3306}/db")
    assert info["engine"] == "mysql"  # scheme extracted, no crash
