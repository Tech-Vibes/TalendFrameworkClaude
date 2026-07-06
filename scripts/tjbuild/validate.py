"""Structural validation of a generated .item via a real XML parse.

Pure leaf module: catches mis-wiring (dangling connections, unresolved splice
tokens, bad tMap output metanames) at generation time instead of in Studio.
"""


def validate_item_structure(item_text):
    """Structural invariants on a generated .item, checked with a real XML parse.
    Catches mis-wiring at generation time (instead of in Studio). Returns a list
    of problems ([] = OK)."""
    from lxml import etree

    problems = []
    try:
        root = etree.fromstring(item_text.encode("utf-8"))
    except etree.XMLSyntaxError as e:
        return [f"not well-formed XML: {e}"]

    # No unresolved splice tokens left behind.
    for tok in (
        "__FLOW_NODES__",
        "__FLOW_CONNECTIONS__",
        "__FLOW_SUBJOBS__",
        "__FLOW_HEAD__",
        "__SOURCE__",
        "__TARGET__",
        "__COMP_DEFAULT_FILE_DIR__",
    ):
        if tok in item_text:
            problems.append(f"unresolved token {tok}")

    # Every connection endpoint must reference a real node (the classic symptom
    # of a bad splice is a connection to a node that does not exist).
    node_names = set()
    for node in root.findall("node"):
        for ep in node.findall("elementParameter"):
            if ep.get("name") == "UNIQUE_NAME":
                node_names.add(ep.get("value"))
    for conn in root.findall("connection"):
        for end in ("source", "target"):
            ref = conn.get(end)
            if ref and ref not in node_names:
                problems.append(f"connection {end}='{ref}' has no matching node")

    # A connection leaving a tMap must name one of that tMap's output tables.
    for node in root.findall("node"):
        if node.get("componentName") != "tMap":
            continue
        uname = next(
            (ep.get("value") for ep in node.findall("elementParameter") if ep.get("name") == "UNIQUE_NAME"),
            None,
        )
        outs = {ot.get("name") for ot in node.iter("outputTables")}
        for conn in root.findall("connection"):
            if (
                conn.get("source") == uname
                and conn.get("connectorName") == "FLOW"
                and conn.get("metaname") not in outs
            ):
                problems.append(
                    f"tMap '{uname}' output connection metaname "
                    f"'{conn.get('metaname')}' not in {sorted(outs)}"
                )
    return problems
