"""
Template mode — reuse a certified golden job, swap only the variable bits.

A job config can name a TEMPLATE instead of describing components:

  { "job": "Load_Orders_Prod", "template": "db_jdbc_to_file",
    "from": { "connection": "mysql_prod", "table": "orders",
              "custom_sql": "SELECT * FROM orders" },
    "to":   { "path": "context.outDir+\"/orders.csv\"" } }

Templates resolve from the Studio workspace's process/Template folder (your
curated golden jobs) and metadata/templates (framework seeds). The resolver loads
the .item, substitutes connection / query / target path / job identity, RE-IDs
every internal id so it can't collide with the template's own deployed job, and
keeps everything else verbatim.

Schema-swap (opt-in) adapts a PASS-THROUGH template to a different table's
columns: enable it with the descriptor "schema_swap": true (or config
"replace_schema": true) plus from.connection + from.table, and the resolver
fetches the schema, replaces the source+target column metadata and the flow
traces, and auto-builds the SELECT. Refused for tMap templates (the mapping would
break) — use the generation path (presets) for those.

  python scripts/template_mode.py             # list templates
  python scripts/template_mode.py <name>      # describe a template
"""

import json
import re
from pathlib import Path

import db_schema
import framework_paths as fp
import talend_job_builder as tjb
import tck_jdbc

TEMPLATES_DIR = fp.METADATA_DIR / "templates"
_VER_RE = re.compile(r"_\d+\.\d+$")  # strip the Talend version suffix (_0.1)


def _template_dirs():
    """Where templates live, in priority order: the Studio workspace 'Template'
    folder (your curated golden jobs) first, then metadata/templates (framework
    seeds). Extend via framework.json "template_dirs": ["...", ...]."""
    dirs = [fp.WORKSPACE_PROCESS / "Template", TEMPLATES_DIR]
    dirs += [Path(d) for d in getattr(fp, "_cfg", {}).get("template_dirs", [])]
    return [d for d in dirs if d.exists()]


def _logical(stem):
    return _VER_RE.sub("", stem)  # V_DBtoFileFullLoad_0.1 -> V_DBtoFileFullLoad


def _find_template(name):
    """The .item Path for a logical template name, searching all template dirs."""
    for d in _template_dirs():
        for p in sorted(d.glob("*.item")):
            if _logical(p.stem) == name:
                return p
    return None


def list_templates():
    names = {}
    for d in _template_dirs():
        for p in sorted(d.glob("*.item")):
            names.setdefault(_logical(p.stem), p)
    return sorted(names)


def describe(name):
    """Template descriptor: the .json beside the .item, overlaid by an optional
    metadata/templates/<name>.json (lets us annotate workspace templates without
    editing the workspace)."""
    meta = {}
    p = _find_template(name)
    if p and p.with_suffix(".json").exists():
        meta.update(json.loads(p.with_suffix(".json").read_text(encoding="utf-8")))
    overlay = TEMPLATES_DIR / f"{name}.json"
    if overlay.exists() and (not p or overlay != p.with_suffix(".json")):
        meta.update(json.loads(overlay.read_text(encoding="utf-8")))
    return meta


def _load_template(name):
    p = _find_template(name)
    if not p:
        raise FileNotFoundError(f"Template '{name}' not found. Available: {list_templates()}")
    return p.read_text(encoding="utf-8")


def _esc(v):
    return tjb.xml_escape(v)


def _sub_attr(text, param_name, value, count=1):
    """Replace the value="" of the elementParameter named `param_name`."""
    pat = re.compile(r'(name="' + re.escape(param_name) + r'" value=")[^"]*(")')
    return pat.sub(lambda m: m.group(1) + _esc(value) + m.group(2), text, count=count)


def _sub_in_node(text, component_name, param_name, value):
    """Replace a param value ONLY inside the node of `component_name` (e.g. set
    tableName on JDBCOutput without touching the input's same-named param)."""
    node_re = re.compile(r'<node componentName="' + re.escape(component_name) + r'".*?</node>', re.S)
    return node_re.sub(lambda m: _sub_attr(m.group(0), param_name, value, count=1), text, count=1)


def _sub_jdbc_connection(text, url, jdbc_class, jar_mvn):
    text = _sub_attr(text, "configuration.jdbcUrl", url)
    text = _sub_attr(text, "configuration.jdbcClass", jdbc_class)
    if jar_mvn:
        text = re.sub(
            r'(elementRef="configuration.jdbcDriver\[\].path" value=")[^"]*(")',
            lambda m: m.group(1) + _esc(jar_mvn) + m.group(2),
            text,
            count=1,
        )
    return text


def _sub_query(text, query):
    # JDBC (tacokit) sqlQuery, else a classic QUERY param.
    if "configuration.dataSet.sqlQuery" in text:
        return _sub_attr(text, "configuration.dataSet.sqlQuery", query)
    return _sub_attr(text, "QUERY", query)


def _sub_file_target(text, path):
    return _sub_attr(text, "FILENAME", path, count=1)


def _detect_flow(text):
    """Read-only parse to find the data flow: returns (source_node, target_node,
    row_label, has_tmap). The context-load FLOW (-> tContextLoad) is ignored."""
    from lxml import etree

    root = etree.fromstring(text.encode("utf-8"))
    comp = {}
    for n in root.findall("node"):
        u = next(
            (ep.get("value") for ep in n.findall("elementParameter") if ep.get("name") == "UNIQUE_NAME"), None
        )
        if u:
            comp[u] = n.get("componentName")
    has_tmap = "tMap" in comp.values()
    data = [
        (c.get("source"), c.get("target"), c.get("label"))
        for c in root.findall("connection")
        if c.get("connectorName") == "FLOW" and comp.get(c.get("target")) != "tContextLoad"
    ]
    if len(data) == 1:
        return (*data[0], has_tmap)
    return (None, None, None, has_tmap)


def _columns_xml(columns):
    norm = tjb.normalize_schema(columns)
    return "\n".join("    " + tjb.column_xml(c).strip() for c in norm)


def _replace_node_flow_columns(text, node_unique, columns):
    """Replace the FLOW <metadata> columns of one node (matched by UNIQUE_NAME)."""
    node_re = re.compile(r"<node\b[^>]*>.*?</node>", re.S)
    cols = _columns_xml(columns)

    def repl(m):
        node = m.group(0)
        if f'name="UNIQUE_NAME" value="{node_unique}"' not in node:
            return node
        # Replace a populated FLOW metadata, or expand a self-closing one.
        node2, n = re.subn(
            r'(<metadata connector="FLOW"[^>]*?)(?:/>|>.*?</metadata>)',
            lambda mm: f"{mm.group(1)}>\n{cols}\n    </metadata>",
            node,
            count=1,
            flags=re.S,
        )
        return node2 if n else node

    return node_re.sub(repl, text)


def _replace_traces(text, row_label, columns):
    """Rebuild the TRACES_CONNECTION_FILTER of the data-flow connection."""
    traces = "\n".join(
        f'      <elementValue elementRef="TRACE_COLUMN" value="{_esc(c["name"])}" id="{i * 3}"/>\n'
        f'      <elementValue elementRef="TRACE_COLUMN_CHECKED" value="true" id="{i * 3 + 1}"/>\n'
        f'      <elementValue elementRef="TRACE_COLUMN_CONDITION" value="" id="{i * 3 + 2}"/>'
        for i, c in enumerate(columns)
    )
    conn_re = re.compile(
        r'(<connection\b[^>]*\blabel="' + re.escape(row_label) + r'"[^>]*>.*?'
        r'name="TRACES_CONNECTION_FILTER"[^>]*>).*?(\s*</elementParameter>)',
        re.S,
    )
    return conn_re.sub(lambda m: m.group(1) + "\n" + traces + m.group(2), text, count=1)


def _swap_schema(text, columns):
    """Replace the template's data-flow schema with `columns` (source + target
    node metadata + connection traces). Returns (text, note). No-op + reason if
    the template isn't a safe pass-through (e.g. has a tMap)."""
    src, tgt, row, has_tmap = _detect_flow(text)
    if has_tmap:
        return text, "skipped schema-swap: template has a tMap (mapping would break)"
    if not (src and tgt and row):
        return text, "skipped schema-swap: could not identify a single data flow"
    text = _replace_node_flow_columns(text, src, columns)
    text = _replace_node_flow_columns(text, tgt, columns)
    text = _replace_traces(text, row, columns)
    return text, f"schema-swapped {len(columns)} columns ({src} -> {tgt})"


def _reid(text, job, version):
    """Remap every internal id (_<hash>) to a fresh one seeded by the new job, so
    a template-derived job never collides with the template's own deployed job."""
    ids = sorted(set(re.findall(r'"(_[0-9a-zA-Z]{20,})"', text)), key=len, reverse=True)
    idf = tjb.IdFactory(f"{job}|{version}|template")
    for old in ids:
        text = text.replace(old, idf.new(old))
    return text


def resolve(cfg, catalog=None, existing_ids=None, project_meta=None):
    """Resolve a template config into (item_text, properties_text)."""
    name = cfg["template"]
    job = cfg.get("job") or cfg.get("job_name")
    version = cfg.get("version", "0.1")
    frm, to = cfg.get("from", {}), cfg.get("to", {})

    text = _load_template(name)
    conn = frm.get("connection")
    notes = []

    # 0. Schema-swap (opt-in): adapt a pass-through template to a different
    # table's columns. Enabled by the template descriptor ("schema_swap": true)
    # or the config ("replace_schema": true), and only when from.connection +
    # from.table are given. Refused for tMap templates.
    columns = None
    want_swap = cfg.get("replace_schema", describe(name).get("schema_swap", False))
    if want_swap and conn and frm.get("table"):
        columns = db_schema.read_table_schema(conn, frm["table"])
        text, note = _swap_schema(text, columns)
        notes.append(note)

    # 1. Connection swap (JDBC/tacokit).
    if conn:
        cinfo = fp.load_connections().get(conn, {})
        if isinstance(cinfo, dict) and isinstance(cinfo.get("jdbc"), dict):
            j = cinfo["jdbc"]
            jars = j.get("jars") or ([j["jar"]] if j.get("jar") else [])
            jar_mvn = j.get("driver_mvn") or (tck_jdbc.jar_to_mvn(fp.expand_env(jars[0])) if jars else "")
            text = _sub_jdbc_connection(text, fp.expand_env(j["url"]), j["driver"], jar_mvn)

    # 2. Query swap (explicit custom_sql, else auto SELECT of the new columns).
    if frm.get("custom_sql"):
        text = _sub_query(text, '"' + frm["custom_sql"] + '"')
    elif columns:
        col_list = ", ".join(c["name"] for c in columns)
        text = _sub_query(text, f'"SELECT {col_list} FROM {frm["table"]}"')
    elif frm.get("table"):
        text = _sub_query(text, f'"SELECT * FROM {frm["table"]}"')

    # 3. Target swap: file path (FILENAME) and/or JDBC output table (db->db
    #    templates — tacokit JDBCOutput's configuration.dataSet.tableName).
    if to.get("path"):
        text = _sub_file_target(text, to["path"])
    if to.get("table"):
        text = _sub_in_node(text, "JDBCOutput", "configuration.dataSet.tableName", f'"{to["table"]}"')

    # 4. Fresh internal ids (avoid collision with the template's own job).
    text = _reid(text, job, version)

    # 5. New .properties (job identity + project link).
    id_factory = tjb.IdFactory(f"{job}|{version}", taken=existing_ids or set())
    props = tjb.build_properties({"job_name": job, "version": version}, id_factory, project_meta)
    return text, props, notes


def main(argv=None):
    import sys

    argv = sys.argv[1:] if argv is None else argv
    if argv:
        name = argv[0]
        meta = describe(name)
        print(f"template: {name}")
        print(f"  {meta.get('desc', '(no descriptor)')}")
        if meta.get("substitutes"):
            print(f"  substitutes: {meta['substitutes']}")
        if meta.get("note"):
            print(f"  note: {meta['note']}")
    else:
        dirs = ", ".join(str(d) for d in _template_dirs())
        print(f"Templates (from: {dirs}):")
        for t in list_templates():
            print(f"  {t:28} {describe(t).get('desc', '')}")
        if not list_templates():
            print("  (none found — add a golden job to the workspace Template folder)")


if __name__ == "__main__":
    main()
