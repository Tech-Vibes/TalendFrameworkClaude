"""
Talend Repository Metadata Reader
=================================

Reads DB connection + table schemas that already live in the Talend Studio
repository (Repository -> Metadata -> Db Connections). When you retrieve a table
in Studio, Talend stores its columns - name, DB type, Talend type, length,
nullable - inside metadata/connections/<Connection>_<ver>.item.

This lets the job generator AUTO-FETCH a DB table's schema/mapping straight from
what Studio already knows about the database, with no live DB credentials.

Public API
----------
  list_connections(workspace_metadata)            -> [connection_name, ...]
  list_tables(conn_name, workspace_metadata)      -> [table_name, ...]
  read_table_schema(conn_name, table, workspace_metadata) -> [column dict, ...]

A column dict matches the job-spec schema shape:
  {name, type (id_*), db_type, length, precision, key, nullable, pattern}
"""

import re
from pathlib import Path

import framework_paths as fp

# Default Studio repository metadata folder (from the central config).
DEFAULT_WORKSPACE_METADATA = fp.WORKSPACE_METADATA

_TABLE_START = re.compile(r'<(?:ownedElement|elements)\b[^>]*xsi:type="relational:TdTable"[^>]*>')
_COLUMN_RE = re.compile(r'<feature\b[^>]*xsi:type="relational:TdColumn"[^>]*/?>')


def _attr(text, name):
    m = re.search(rf'\b{name}="([^"]*)"', text)
    return m.group(1) if m else ""


def _connections_dir(workspace_metadata):
    return Path(workspace_metadata) / "connections"


def find_connection_file(conn_name, workspace_metadata=DEFAULT_WORKSPACE_METADATA):
    """Locate a connection's .item by name (version-agnostic)."""
    conn_dir = _connections_dir(workspace_metadata)
    exact = list(conn_dir.glob(f"{conn_name}_*.item"))
    if exact:
        return exact[0]
    # case-insensitive fallback
    for path in conn_dir.glob("*.item"):
        if path.stem.rsplit("_", 1)[0].lower() == conn_name.lower():
            return path
    raise FileNotFoundError(
        f"DB connection '{conn_name}' not found under {conn_dir}. "
        f"Available: {[p.stem.rsplit('_', 1)[0] for p in conn_dir.glob('*.item')]}"
    )


def list_connections(workspace_metadata=DEFAULT_WORKSPACE_METADATA):
    conn_dir = _connections_dir(workspace_metadata)
    if not conn_dir.exists():
        return []
    return sorted({p.stem.rsplit("_", 1)[0] for p in conn_dir.glob("*.item")})


def _table_slices(text):
    """Yield (table_name, table_text) for each table in a connection .item.
    A table owns every TdColumn between its start tag and the next table start."""
    starts = [(m.start(), _attr(m.group(0), "name")) for m in _TABLE_START.finditer(text)]
    for i, (pos, name) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(text)
        yield name, text[pos:end]


def list_tables(conn_name, workspace_metadata=DEFAULT_WORKSPACE_METADATA):
    text = find_connection_file(conn_name, workspace_metadata).read_text(encoding="utf-8", errors="ignore")
    return [name for name, _ in _table_slices(text) if name]


def read_table_schema(conn_name, table, workspace_metadata=DEFAULT_WORKSPACE_METADATA):
    """Return the column schema for one table, ready to drop into a job spec."""
    text = find_connection_file(conn_name, workspace_metadata).read_text(encoding="utf-8", errors="ignore")

    target = None
    for name, slice_text in _table_slices(text):
        if name == table or name.lower() == table.lower():
            target = slice_text
            break
    if target is None:
        raise ValueError(
            f"Table '{table}' not found in connection '{conn_name}'. "
            f"Tables: {list_tables(conn_name, workspace_metadata)}"
        )

    # Primary-key columns are listed in a PrimaryKey constraint by name.
    pk_cols = set()
    pk_block = re.search(r'xsi:type="relational:PrimaryKey".*?</constraints>', target, re.S)
    if pk_block:
        pk_cols = set(re.findall(r'\bname="([^"]+)"', pk_block.group(0)[40:]))

    columns = []
    for col_text in _COLUMN_RE.findall(target):
        name = _attr(col_text, "name")
        if not name:
            continue
        talend_type = _attr(col_text, "talendType") or "id_String"
        db_type = _attr(col_text, "sourceType")
        length = _attr(col_text, "length") or "-1"
        precision = _attr(col_text, "precision") or "0"
        nullable = _attr(col_text, "nullable")
        key_attr = _attr(col_text, "key")
        # Patterns are stored XML-escaped (&quot;dd-MM-yyyy&quot;); hand back the
        # plain pattern so the generator can re-quote it once.
        pattern = _attr(col_text, "pattern").replace("&quot;", '"').strip().strip('"')
        is_key = key_attr.lower() in ("true", "1") or name in pk_cols
        columns.append(
            {
                "name": name,
                "type": talend_type,
                "db_type": db_type,
                "length": int(length) if str(length).lstrip("-").isdigit() else -1,
                "precision": int(precision) if str(precision).isdigit() else 0,
                "key": is_key,
                "nullable": (nullable.lower() != "false") if nullable else not is_key,
                "pattern": pattern,
            }
        )
    if not columns:
        raise ValueError(f"No columns found for table '{table}' in connection '{conn_name}'.")
    return columns


if __name__ == "__main__":
    import sys

    if len(sys.argv) == 1:
        print("Connections:", list_connections())
    elif len(sys.argv) == 2:
        print(f"Tables in {sys.argv[1]}:", list_tables(sys.argv[1]))
    else:
        for c in read_table_schema(sys.argv[1], sys.argv[2]):
            print(c)
