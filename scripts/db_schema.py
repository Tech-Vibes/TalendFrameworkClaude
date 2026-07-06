"""
Live Database Schema Fetcher
============================

Connects DIRECTLY to a database at job-generation time and reads a table's
columns + datatypes, then maps them to Talend types. This needs no Talend
Studio step - the generator talks to the DB itself.

Connections live in metadata/db_connections.json (kept out of the job configs so
credentials are in one place):

  {
    "mysql":  { "url": "mysql+pymysql://user:pass@host:3306/sales" },
    "ora":    { "url": "oracle+oracledb://user:pass@host:1521/?service_name=XE" },
    "mssql":  { "url": "mssql+pyodbc://user:pass@host/db?driver=ODBC+Driver+17+for+SQL+Server" },
    "pg":     { "url": "postgresql+psycopg2://user:pass@host:5432/db", "schema": "public" }
  }

Install only the driver you need:  pip install pymysql | oracledb | pyodbc | psycopg2-binary
(SQLAlchemy itself is already a dependency.)

API
---
  read_table_schema(connection, table, connections_file=...) -> [column dict, ...]
  list_tables(connection, connections_file=...)              -> [table, ...]

Each column dict matches the job-spec schema shape:
  {name, type (id_*), db_type, length, precision, key, nullable, pattern}
"""

import datetime
import decimal
import json
from pathlib import Path

from sqlalchemy import create_engine, inspect

import framework_paths as fp

BASE = fp.BASE
DEFAULT_CONNECTIONS_FILE = fp.CONNECTIONS_FILE


def _load_connections(connections_file):
    # Default path -> central registry (private keys stripped). Secrets are NOT
    # expanded here (lazy); _engine expands only the connection it actually uses.
    if connections_file in (None, DEFAULT_CONNECTIONS_FILE, str(DEFAULT_CONNECTIONS_FILE)):
        return fp.load_connections(expand=False)
    path = Path(connections_file)
    if not path.exists():
        raise FileNotFoundError(
            f"DB connections file not found: {path}\n"
            "Create it with an entry like "
            '{"mysql": {"url": "mysql+pymysql://${DB_USER}:${DB_PASS}@host:3306/db"}}'
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def _engine(connection, connections_file):
    conns = _load_connections(connections_file)
    if connection not in conns:
        raise KeyError(f"Connection '{connection}' not in {connections_file}. Defined: {sorted(conns)}")
    cfg = conns[connection]
    raw = cfg["url"] if isinstance(cfg, dict) else cfg
    url = fp.expand_env(raw)  # expand THIS connection's secrets at point-of-use
    return create_engine(url), (cfg.get("schema") if isinstance(cfg, dict) else None)


def talend_type(sa_type):
    """Map a SQLAlchemy column type to a Talend id_* type."""
    try:
        py = sa_type.python_type
    except (NotImplementedError, AttributeError):
        py = str

    if py is bool:
        return "id_Boolean"
    if py is int:
        name = type(sa_type).__name__.upper()
        if "BIGINT" in name or "LONG" in name:
            return "id_Long"
        if "SMALLINT" in name or "TINYINT" in name:
            return "id_Short"
        return "id_Integer"
    if py is float:
        return "id_Double"
    if py is decimal.Decimal:
        return "id_BigDecimal"
    if py in (datetime.datetime, datetime.date):
        return "id_Date"
    if py in (bytes, bytearray, memoryview):
        return "id_byte[]"
    return "id_String"


def _date_pattern(sa_type):
    name = type(sa_type).__name__.upper()
    if "DATETIME" in name or "TIMESTAMP" in name:
        return "yyyy-MM-dd HH:mm:ss"
    if "DATE" in name:
        return "yyyy-MM-dd"
    if "TIME" in name:
        return "HH:mm:ss"
    return ""


# ============================================================
# JDBC path — introspect ANY database that has a JDBC driver jar
# (no native Python driver needed). Used when a connection declares "jdbc".
# Requires the optional `jaydebeapi` package (pip install -e ".[jdbc]") + Java.
# ============================================================

# java.sql.Types code -> Talend id_* type.
_JDBC_TYPE_MAP = {
    -7: "id_Boolean",
    16: "id_Boolean",  # BIT, BOOLEAN
    -6: "id_Short",
    5: "id_Short",
    4: "id_Integer",  # TINYINT, SMALLINT, INTEGER
    -5: "id_Long",  # BIGINT
    6: "id_Float",
    7: "id_Float",
    8: "id_Double",  # FLOAT, REAL, DOUBLE
    2: "id_BigDecimal",
    3: "id_BigDecimal",  # NUMERIC, DECIMAL
    91: "id_Date",
    92: "id_Date",
    93: "id_Date",
    2013: "id_Date",
    2014: "id_Date",
    -2: "id_byte[]",
    -3: "id_byte[]",
    -4: "id_byte[]",
    2004: "id_byte[]",  # BINARY/BLOB
}
_JDBC_DATE_PATTERN = {91: "yyyy-MM-dd", 92: "HH:mm:ss"}  # else timestamp pattern below


def jdbc_talend_type(data_type):
    """java.sql.Types code -> Talend id_* (CHAR/VARCHAR/CLOB and unknowns -> String)."""
    return _JDBC_TYPE_MAP.get(int(data_type), "id_String")


def _jdbc_settings(cfg):
    """Expanded JDBC connection settings, or None if this isn't a JDBC connection."""
    if not (isinstance(cfg, dict) and isinstance(cfg.get("jdbc"), dict)):
        return None
    j = cfg["jdbc"]
    jars = j.get("jars") or ([j["jar"]] if j.get("jar") else [])
    return {
        "url": fp.expand_env(j["url"]),
        "driver": j["driver"],
        "jars": [fp.expand_env(p) for p in jars],
        "user": fp.expand_env(j.get("user", "")),
        "password": fp.expand_env(j.get("password", j.get("pass", ""))),
        "schema": j.get("schema") or cfg.get("schema"),
    }


def _jdbc_connect(js):
    import jaydebeapi  # lazy: only needed for JDBC connections

    args = [js["user"], js["password"]] if js["user"] or js["password"] else []
    return jaydebeapi.connect(js["driver"], js["url"], args, js["jars"])


def _jdbc_list_tables(conn, schema=None):
    md = conn.jconn.getMetaData()
    rs = md.getTables(None, schema, "%", None)
    tables = []
    while rs.next():
        if rs.getString("TABLE_TYPE") in ("TABLE", "VIEW"):
            tables.append(rs.getString("TABLE_NAME"))
    rs.close()
    return tables


def _jdbc_read_schema(conn, table, schema=None):
    md = conn.jconn.getMetaData()
    pks = set()
    rs = md.getPrimaryKeys(None, schema, table)
    while rs.next():
        pks.add(rs.getString("COLUMN_NAME"))
    rs.close()

    columns = []
    rs = md.getColumns(None, schema, table, "%")
    while rs.next():
        data_type = rs.getInt("DATA_TYPE")
        name = rs.getString("COLUMN_NAME")
        ttype = jdbc_talend_type(data_type)
        pattern = _JDBC_DATE_PATTERN.get(data_type, "yyyy-MM-dd HH:mm:ss" if ttype == "id_Date" else "")
        columns.append(
            {
                "name": name,
                "type": ttype,
                "db_type": rs.getString("TYPE_NAME"),
                "length": rs.getInt("COLUMN_SIZE") or -1,
                "precision": rs.getInt("DECIMAL_DIGITS") or 0,
                "key": name in pks,
                "nullable": rs.getInt("NULLABLE") != 0,  # 0 = NoNulls
                "pattern": pattern,
            }
        )
    rs.close()
    if not columns:
        raise ValueError(f"No columns found for JDBC table {table}")
    return columns


def read_table_schema(connection, table, connections_file=DEFAULT_CONNECTIONS_FILE, schema=None):
    """Connect to the DB and return the table's column schema for a job spec.
    Uses JDBC when the connection declares "jdbc", else SQLAlchemy."""
    js = _jdbc_settings(_load_connections(connections_file).get(connection, {}))
    if js:
        conn = _jdbc_connect(js)
        try:
            return _jdbc_read_schema(conn, table, schema or js["schema"])
        finally:
            conn.close()

    engine, cfg_schema = _engine(connection, connections_file)
    schema = schema or cfg_schema
    insp = inspect(engine)

    pk = set((insp.get_pk_constraint(table, schema=schema) or {}).get("constrained_columns") or [])

    columns = []
    for col in insp.get_columns(table, schema=schema):
        sa_type = col["type"]
        name = col["name"]
        columns.append(
            {
                "name": name,
                "type": talend_type(sa_type),
                "db_type": str(sa_type).split("(")[0],
                "length": getattr(sa_type, "length", None) or getattr(sa_type, "precision", None) or -1,
                "precision": getattr(sa_type, "scale", None) or 0,
                "key": name in pk,
                "nullable": bool(col.get("nullable", True)),
                "pattern": _date_pattern(sa_type),
            }
        )
    engine.dispose()
    if not columns:
        raise ValueError(f"No columns found for {connection}.{table}")
    return columns


def list_tables(connection, connections_file=DEFAULT_CONNECTIONS_FILE, schema=None):
    js = _jdbc_settings(_load_connections(connections_file).get(connection, {}))
    if js:
        conn = _jdbc_connect(js)
        try:
            return _jdbc_list_tables(conn, schema or js["schema"])
        finally:
            conn.close()

    engine, cfg_schema = _engine(connection, connections_file)
    insp = inspect(engine)
    tables = insp.get_table_names(schema=schema or cfg_schema)
    engine.dispose()
    return tables


if __name__ == "__main__":
    import sys

    if len(sys.argv) == 2:
        print(f"Tables in {sys.argv[1]}:", list_tables(sys.argv[1]))
    elif len(sys.argv) >= 3:
        for c in read_table_schema(sys.argv[1], sys.argv[2]):
            print(c)
    else:
        print("usage: python db_schema.py <connection> [table]")
