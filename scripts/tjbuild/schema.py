"""Schema column rendering — <column> / <metadata> XML and schema normalization.

Depends only on tjbuild.datatypes.
"""

from tjbuild.datatypes import norm_type, xml_escape


def column_xml(col):
    """One <column .../> line for a node's <metadata> block."""
    name = col["name"]
    return (
        f'      <column comment="{xml_escape(col.get("comment", ""))}"'
        f' key="{str(col.get("key", False)).lower()}"'
        f' length="{col.get("length", -1)}"'
        f' name="{xml_escape(name)}"'
        f' nullable="{str(col.get("nullable", True)).lower()}"'
        f' pattern="{col.get("pattern_xml", "")}"'
        f' precision="{col.get("precision", -1)}"'
        f' sourceType=""'
        f' type="{norm_type(col.get("type"))}"'
        f' originalLength="-1" usefulColumn="true"/>'
    )


def metadata_block(connector, name, columns):
    cols = "\n".join(column_xml(c) for c in columns)
    return f'    <metadata connector="{connector}" name="{xml_escape(name)}">\n{cols}\n    </metadata>'


def normalize_schema(raw_columns):
    """Accept a list of loose column dicts and normalize them."""
    out = []
    for c in raw_columns:
        pattern = c.get("pattern", "")
        if pattern:
            pattern = "&quot;" + xml_escape(str(pattern).strip().strip('"')) + "&quot;"
        out.append(
            {
                "name": str(c["name"]).strip(),
                "type": norm_type(c.get("type")),
                "length": c.get("length", -1),
                "precision": c.get("precision", -1),
                "key": bool(c.get("key", False)),
                "nullable": bool(c.get("nullable", True)),
                "pattern_xml": pattern,
                "comment": c.get("comment", ""),
                # optional tMap output expression / renamed target column
                "target_name": str(c.get("target_name", c["name"])).strip(),
                "expression": c.get("expression", ""),
                # optional tRowGenerator data-generator (raw expr str or dict)
                "generator": c.get("generator"),
            }
        )
    return out
