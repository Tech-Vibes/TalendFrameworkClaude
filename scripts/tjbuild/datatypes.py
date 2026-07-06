"""Talend datatype helpers — logical-name -> id_* mapping and XML/Java escaping.

Pure leaf module (no other tjbuild dependencies). Extracted from the builder so
these heavily-reused primitives can be unit-tested in isolation.
"""

# Map common "logical" type names to Talend id_* types so a config can say
# "integer" instead of "id_Integer".
TYPE_ALIASES = {
    "string": "id_String",
    "str": "id_String",
    "varchar": "id_String",
    "char": "id_String",
    "text": "id_String",
    "nvarchar": "id_String",
    "int": "id_Integer",
    "integer": "id_Integer",
    "long": "id_Long",
    "bigint": "id_Long",
    "short": "id_Short",
    "float": "id_Float",
    "double": "id_Double",
    "decimal": "id_BigDecimal",
    "numeric": "id_BigDecimal",
    "bigdecimal": "id_BigDecimal",
    "bool": "id_Boolean",
    "boolean": "id_Boolean",
    "date": "id_Date",
    "datetime": "id_Date",
    "timestamp": "id_Date",
    "byte": "id_Byte",
    "bytes": "id_byte[]",
    "object": "id_Object",
}


def norm_type(value, default="id_String"):
    if not value:
        return default
    value = str(value).strip()
    if value.startswith("id_"):
        return value
    return TYPE_ALIASES.get(value.lower(), default)


def xml_escape(value):
    """Escape text for a Talend XML attribute value."""
    if value is None:
        return ""
    return (
        str(value)
        .replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "&#xD;&#xA;")
    )


def java_string(value):
    """Wrap a plain value as a Talend/Java double-quoted string expression."""
    return "&quot;" + xml_escape(value) + "&quot;"


def is_expression(value):
    """A setting that is already a Java expression (context.x, globalMap, quoted)."""
    v = str(value).strip()
    return (
        v.startswith("context.")
        or v.startswith("globalMap")
        or v.startswith("((")
        or v.startswith('"')
        or v.startswith("&quot;")
    )
