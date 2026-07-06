"""
Talend Job Builder - core engine
================================

Builds a Talend Standard job (.item + .properties) FROM SCRATCH using the
component catalog produced by extract_components.py.

Unlike the older template-substitution generators, this does not need a
hand-built template per job pattern. Given a small job spec that says
"this is the source, this is the target" (optionally a tMap in between),
it:

  * emits a <node> for every component, with every elementParameter
    defaulted from the real installed component definition, then overridden
    by the user's settings;
  * attaches the schema to each flow node;
  * auto-maps source columns to target columns by name (building tMap
    input/output tables when a tMap is present);
  * wires FLOW connections source -> [tMap] -> target;
  * generates deterministic, collision-free Talend internal IDs;
  * writes a matching .properties file.

This module is imported by generate_jobs_generic.py. It has no third-party
dependencies.

Contents (search for the banner comments to jump):
  1. Talend datatype helpers        norm_type, xml_escape, java_string
  2. Deterministic Talend IDs        IdFactory, scan_existing_ids
  3. Schema columns                  column_xml, metadata_block, normalize_schema
  4. Component nodes                  build_node, emit_param_lines, _coerce_setting
  5. tMap node (+ lookups, router)    build_tmap_node, _input/_output_table_xml
  6. Connections / subjobs            flow_connection, run_if_connection
  7. Job-level boilerplate            JOB_PARAMETERS, context_block
  8. Audit / stats scaffolding        END_STATS_STANDARD, build_accumulator_code
  9. Watermark / S3 / reconcile gate  build_watermark_*, build_s3_*, build_reconcile_gate
 10. Runtime knobs + run scripts      RUNTIME_KNOBS, build_run_scripts
 11. Flow assembly                    _build_flow, build_item
 12. Wrapper (skeleton) mode          harvest_wrapper, build_item_wrapped, _inject_context_params
 13. .properties + generate_job       build_properties, generate_job
"""

import hashlib
import json
import re
from pathlib import Path

# Paths come from the central config (framework_paths). Override there, not here.
import framework_paths as _fp

# Leaf helpers extracted into the tjbuild package; imported so the builder's
# internal code (and external callers via tjb.*) keep referencing them directly.
from tjbuild import (  # noqa: F401
    RUNTIME_KNOBS,
    TYPE_ALIASES,
    IdFactory,
    build_run_scripts,
    column_xml,
    is_expression,
    java_string,
    metadata_block,
    norm_type,
    normalize_schema,
    runtime_context_params,
    scan_existing_ids,
    validate_item_structure,
    xml_escape,
)

# Resolves Talend's __COMP_DEFAULT_FILE_DIR__ placeholder; override per-job via
# spec["default_file_dir"].
DEFAULT_FILE_DIR = _fp.DEFAULT_FILE_DIR

_BASE = _fp.BASE
TEMPLATE_DIR = _fp.TEMPLATE_DIR

# Studio workspace process folder; used to detect project linkage for .properties.
_WORKSPACE_PROCESS = _fp.WORKSPACE_PROCESS

# Default "golden" job to harvest the house scaffolding wrapper from, and which
# of its nodes form the variable data flow (everything else is reusable
# scaffolding). Override per-job via spec["wrapper_source"] / spec["wrapper_flow"].
# Normal runs use the cached templates/scaffold_house.wrapper.item and never
# touch this; it's only read when re-harvesting (rebuild_wrapper / missing cache).
# Resolve to the first place the golden job actually exists: a fresh generated
# copy, else the preserved copy in the Studio workspace deploy folder.
_GOLDEN_JOB = "Load_Employee_Dynamic_0.1.item"
_WRAPPER_SOURCE_CANDIDATES = [
    _BASE / "generated" / _GOLDEN_JOB,
    _fp.DEPLOY_TARGET / _GOLDEN_JOB,
]
DEFAULT_WRAPPER_SOURCE = next(
    (p for p in _WRAPPER_SOURCE_CANDIDATES if p.exists()),
    _WRAPPER_SOURCE_CANDIDATES[-1],  # fall back to the deploy copy's path
)
DEFAULT_WRAPPER_FLOW = {
    "head": "tFileList_1",  # subjob head of the flow (file iterator)
    "source": "tFileInputDelimited_2",
    "target": "tFileOutputDelimited_1",
}


# ============================================================
# Component nodes
# ============================================================

# Parameters we always control ourselves; never copy a raw catalog default for
# these (they are positional or identity values).
_SKIP_DEFAULT = {"SCHEMA", "SCHEMA_REJECT", "SCHEMAREJECT", "INTERMEDIATESCHEMA"}


def element_param_xml(field, name, value, show=True):
    """Emit one <elementParameter>. `value` is PLAIN text; escaped here once."""
    show_attr = "" if show else ' show="false"'
    if value is None:
        return f'    <elementParameter field="{field}" name="{name}"{show_attr}/>'
    return f'    <elementParameter field="{field}" name="{name}" value="{xml_escape(value)}"{show_attr}/>'


def default_value_for(param):
    """Render a catalog default into the value form used inside a node."""
    default = param.get("default", "")
    if param.get("items") and param.get("items_default"):
        for item in param["items"]:
            if item["name"] == param["items_default"]:
                return item["value"]
    # Plain value (escaped once at emit time). Empty default -> empty value.
    return default


def table_param_xml(name, rows, columns):
    """Emit a TABLE elementParameter with one <elementValue> per row/cell.

    `rows` is a list of strings (single-column tables like DRIVER_JAR's JAR_NAME)
    or a list of dicts keyed by column name (multi-column tables). `columns` is
    the catalog param's `items` (each {name: <column>}).
    """
    col0 = columns[0]["name"] if columns else "VALUE"
    out = [f'    <elementParameter field="TABLE" name="{name}">']
    for row in rows:
        if isinstance(row, dict):
            for c in columns:
                out.append(
                    f'      <elementValue elementRef="{c["name"]}" value="{xml_escape(row.get(c["name"], ""))}"/>'
                )
        else:
            out.append(f'      <elementValue elementRef="{col0}" value="{xml_escape(row)}"/>')
    out.append("    </elementParameter>")
    return "\n".join(out)


def build_node(comp, catalog, idx, schema, role, downstream_row=None, pos=None):
    """Build one <node> ... </node> block for a component instance.
    `pos` = (x, y) places the node deliberately; otherwise a simple row layout."""
    ctype = comp["type"]
    unique = comp["name"]
    settings = comp.get("settings", {})

    cat = catalog.get(ctype)
    if cat is None:
        raise ValueError(
            f"Component '{ctype}' is not in the catalog. Run extract_components.py, "
            f"or check the component name. (instance '{unique}')"
        )

    comp_version = cat.get("version", "0.101")
    pos_x, pos_y = pos if pos else (256 + idx * 192, 288)

    # tRowGenerator is special: it carries a VALUES table (column -> generator
    # expression) plus per-column FUNCTION_INFO, which is how it emits sample
    # data. Build it with the dedicated writer.
    if ctype == "tRowGenerator":
        return build_rowgenerator_node(comp, cat, schema or [], (pos_x, pos_y))

    lines = [
        f'  <node componentName="{ctype}" componentVersion="{comp_version}"'
        f' offsetLabelX="0" offsetLabelY="0" posX="{pos_x}" posY="{pos_y}">',
    ]
    lines.extend(emit_param_lines(cat, unique, settings))

    # Schema metadata for flow-bearing nodes.
    if schema and role in {"SOURCE", "TARGET"}:
        lines.append(metadata_block("FLOW", unique, schema))

    lines.append("  </node>")
    return "\n".join(lines)


# ============================================================
# tRowGenerator (sample-data source)
# ============================================================

# Type-based default generators, using only functions proven in a real Studio
# job, so a column with no explicit `generator` still produces sensible data.
_ROWGEN_DEFAULTS = {
    "id_String": ("TalendDataGenerator", "getFirstName", []),
    "id_Date": (
        "TalendDate",
        "getRandomDate",
        [("min", '"2000-01-01" '), ("max", '"2026-01-01" ')],
    ),
    "id_Boolean": ("Numeric", "random", [("min value", "0 "), ("max value", "1 ")]),
}


def _rowgen_default(col, is_first_key):
    """Pick a sensible default generator for a column with none specified."""
    t = norm_type(col.get("type"))
    if t in ("id_Integer", "id_Long") and is_first_key:
        return ("Numeric", "sequence", [("sequence identifier", '"s1" '), ("start value", "1 "), ("step", "1 ")])
    if t in ("id_Integer", "id_Long"):
        return ("Numeric", "random", [("min value", "1 "), ("max value", "100 ")])
    if t in ("id_Double", "id_Float", "id_BigDecimal"):
        return ("Numeric", "random", [("min value", "1 "), ("max value", "10000 ")])
    return _ROWGEN_DEFAULTS.get(t, ("TalendDataGenerator", "getFirstName", []))


def _rowgen_parts(col, is_first_key):
    """Return (array_expr, function_info_dict) for one tRowGenerator column.

    `col["generator"]` may be:
      - a raw expression string  ("Numeric.random(1 ,10 )") — used verbatim; the
        FUNCTION_INFO is parsed best-effort (runs correctly; editor may show it
        as a custom expression),
      - a dict {class, name, params:[{name,value}|value]} — full fidelity,
      - or absent — a type-based default is chosen.
    """
    gen = col.get("generator")
    if isinstance(gen, str) and gen.strip():
        expr = gen.strip()
        m = re.match(r"\s*([A-Za-z_][\w.]*)\.(\w+)\s*\(", expr)
        cls = m.group(1) if m else ""
        name = m.group(2) if m else expr
        return expr, {"NAME": name, "PARAMETERS": [], "PARAMETER_CLASS_NAME": cls}

    if isinstance(gen, dict):
        cls = gen.get("class", "")
        name = gen.get("name", "")
        raw_params = gen.get("params", []) or []
    else:
        cls, name, raw_params = _rowgen_default(col, is_first_key)

    params = []
    for p in raw_params:
        if isinstance(p, dict):
            params.append((p.get("name", ""), str(p.get("value", ""))))
        elif isinstance(p, (list, tuple)) and len(p) == 2:  # (name, value) pair
            params.append((str(p[0]), str(p[1])))
        else:  # bare value; synthesize a label
            params.append((f"arg{len(params) + 1}", str(p)))
    expr = f"{cls}.{name}(" + ",".join(v for _n, v in params) + ")"
    info = {
        "NAME": name,
        "PARAMETERS": [{"PARAMETER_NAME": n, "PARAMETER_VALUE": v} for n, v in params],
        "PARAMETER_CLASS_NAME": cls,
    }
    return expr, info


def build_rowgenerator_node(comp, cat, schema, pos):
    """Build a working <node> for tRowGenerator: the VALUES table drives data
    generation; each metadata column carries a FUNCTION_INFO additionalField so
    the RowGenerator editor round-trips."""
    unique = comp["name"]
    settings = comp.get("settings", {})
    nb_rows = str(settings.get("NB_ROWS", comp.get("nb_rows", 100)))
    comp_version = cat.get("version", "0.102")
    pos_x, pos_y = pos

    # Normalize only if not already normalized (a second pass would drop
    # pattern_xml, since normalized dicts key it differently than raw input).
    if schema and "target_name" not in schema[0]:
        schema = normalize_schema(schema)
    first_key = next((c["name"] for c in schema if c.get("key")), schema[0]["name"] if schema else None)

    # VALUES table + per-column FUNCTION_INFO, kept in lockstep.
    value_rows, columns_xml, eid = [], [], 0
    for col in schema:
        expr, info = _rowgen_parts(col, col["name"] == first_key)
        value_rows.append(
            f'      <elementValue elementRef="SCHEMA_COLUMN" value="{xml_escape(col["name"])}" id="{eid}"/>'
        )
        value_rows.append(
            f'      <elementValue elementRef="ARRAY" value="{xml_escape(expr)}" id="{eid + 1}"/>'
        )
        eid += 2
        info_json = xml_escape(json.dumps(info, separators=(",", ":")))
        # column_xml emits a self-closing <column .../>; re-open it to nest the
        # FUNCTION_INFO additionalField that the RowGenerator editor reads.
        open_tag = column_xml(col).rstrip()[:-2] + ">"  # turn ".../>" into "...>"
        columns_xml.append(
            f"{open_tag}\n"
            f'        <additionalField key="FUNCTION_INFO" value="{info_json}"/>\n'
            f"      </column>"
        )

    values_block = (
        '    <elementParameter field="TABLE" name="VALUES" show="false">\n'
        + "\n".join(value_rows)
        + "\n    </elementParameter>"
    )
    meta = (
        f'    <metadata connector="FLOW" name="{xml_escape(unique)}">\n'
        + "\n".join(columns_xml)
        + "\n    </metadata>"
    )
    return (
        f'  <node componentName="tRowGenerator" componentVersion="{comp_version}"'
        f' offsetLabelX="0" offsetLabelY="0" posX="{pos_x}" posY="{pos_y}">\n'
        f'    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{xml_escape(unique)}" show="false"/>\n'
        f'    <elementParameter field="TEXT" name="NB_ROWS" value="{xml_escape(nb_rows)}" show="false"/>\n'
        f"{values_block}\n"
        f'    <elementParameter field="EXTERNAL" name="MAP" value=""/>\n'
        f'    <elementParameter field="TEXT" name="CONNECTION_FORMAT" value="row"/>\n'
        f"{meta}\n"
        f"  </node>"
    )


def emit_param_lines(cat, unique, settings, keep_structural=False):
    """Emit every catalog parameter for a component (UNIQUE_NAME + defaults
    overridden by settings + CONNECTION_FORMAT). Shared by all node builders so
    each node carries its component's full, real parameter set."""
    lines = [element_param_xml("TEXT", "UNIQUE_NAME", unique, show=False)]
    seen = {"UNIQUE_NAME"}
    for param in cat.get("parameters", []):
        pname = param["name"]
        if pname in _SKIP_DEFAULT or pname in seen:
            continue
        seen.add(pname)
        field = param["field"]
        if field in {"SCHEMA_TYPE", "EXTERNAL", "IMAGE", "PROPERTY_TYPE"}:
            if field == "PROPERTY_TYPE":
                lines.append(element_param_xml("TECHNICAL", f"{pname}:PROPERTY_TYPE", "BUILT_IN", show=False))
            elif keep_structural and field in {"EXTERNAL", "IMAGE"}:
                # tMap MAP/PREVIEW: present with empty value (Studio fills them).
                lines.append(f'    <elementParameter field="{field}" name="{pname}" value=""/>')
            continue

        # A TABLE param given a list value (e.g. DRIVER_JAR) becomes grid rows.
        if pname in settings and field == "TABLE" and isinstance(settings[pname], list):
            lines.append(table_param_xml(pname, settings[pname], param.get("items", [])))
            continue

        if pname in settings:
            value = _coerce_setting(field, settings[pname], param)
        else:
            value = default_value_for(param)
        lines.append(element_param_xml(field, pname, value, show=param.get("show", True)))

    if "CONNECTION_FORMAT" not in seen:
        lines.append(element_param_xml("TEXT", "CONNECTION_FORMAT", "row"))
    return lines


def _coerce_setting(field, value, param=None):
    """Turn a user-supplied setting into the right PLAIN value for its field.

    Users write natural values: booleans as true/false; TEXT/FILE/DBTABLE fields
    as the Java expression they'd type in Studio (e.g. context.inDir+"/f.csv",
    ",", "SELECT * FROM t"); and list fields as the friendly option NAME
    (e.g. SNAPPY, OVERWRITE) which is resolved to the component's defined item
    VALUE. XML escaping happens once, later, at emit time.
    """
    value = str(value)
    if field in {"CHECK", "RADIO"}:
        return value.lower()
    # List fields: map the chosen option NAME -> the component's item VALUE
    # (e.g. COMPRESSION "SNAPPY" -> '"SNAPPY"'), so the generated Java is valid.
    if field in {"OPENED_LIST", "CLOSED_LIST"} and param and param.get("items"):
        for item in param["items"]:
            if value == item["name"]:
                return item["value"]
            if value == item["value"]:
                return item["value"]
    return value


# ============================================================
# tMap node (transform) with auto-mapping
# ============================================================


def _input_table_xml(table):
    """One <inputTables> block. `table` = {row, columns, lookup, inner_join}.

    A lookup table's join-key column carries an `expression` that points at the
    main row's key (e.g. row1.EmployeeId), which is how tMap expresses a join.
    """
    # Every input table (main and lookups) carries the lookup-model settings,
    # exactly like a hand-built tMap; the main table is the first "lookup".
    inner = ' innerJoin="true"' if table.get("inner_join") else ""
    extra = ""  # attributes folded into the opening tag below
    entries = []
    for c in table["columns"]:
        expr = c.get("join_expr", "")
        # A lookup join key carries the main-row expression as its "Expr. key".
        # No operator attribute: the bare expression IS the simple-key join,
        # exactly like the working generated job. (operator="=" switches Talend
        # to an explicit-condition mode that does not render as an Expr. key.)
        extra_attr = f' expression="{xml_escape(expr)}"' if expr else ""
        entries.append(
            f'        <mapperTableEntries name="{xml_escape(c["name"])}"{extra_attr}'
            f' type="{c["type"]}" nullable="{str(c["nullable"]).lower()}"/>'
        )
    body = "\n".join(entries)
    return (
        f'      <inputTables sizeState="INTERMEDIATE" name="{table["row"]}"'
        f' matchingMode="{table.get("matching", "UNIQUE_MATCH")}"'
        f' lookupMode="LOAD_ONCE"{inner}{extra}>\n'
        f"{body}\n"
        f"      </inputTables>"
    )


def _output_table_xml(table, main_row):
    """One <outputTables> block. `table` = {name, columns, filter}. A filter
    routes rows (e.g. inserts vs updates) — exactly how a delta router splits."""
    entries = "\n".join(
        f'        <mapperTableEntries name="{xml_escape(c["target_name"])}"'
        f' expression="{xml_escape(c["expression"] or (main_row + "." + c["name"]))}"'
        f' type="{c["type"]}" nullable="{str(c["nullable"]).lower()}"/>'
        for c in table["columns"]
    )
    flt = table.get("filter")
    flt_attr = f' expressionFilter="{xml_escape(flt)}" activateExpressionFilter="true"' if flt else ""
    return (
        f'      <outputTables sizeState="INTERMEDIATE" name="{table["name"]}"'
        f'{flt_attr} reject="false" rejectInnerJoin="false">\n'
        f"{entries}\n"
        f"      </outputTables>"
    )


def build_tmap_node(comp, catalog, idx, output_tables, input_tables, main_row, pos=None):
    """Build a tMap node: N input tables (main + lookups) + 1..N output tables.

    output_tables : ordered list of {name, columns, filter}. Multiple outputs
                    with filters implement an insert/update/reject router.
    input_tables  : ordered list of {row, columns, lookup, inner_join}
    main_row      : the main input row name, used as default expression source
    pos           : (x, y) for a deliberate layout
    """
    unique = comp["name"]
    cat = catalog.get("tMap", {})
    comp_version = cat.get("version", "0.102")
    pos_x, pos_y = pos if pos else (256 + idx * 192, 288)

    # Full tMap parameter set from the catalog (LINK_STYLE, ROWS_BUFFER_SIZE,
    # etc.) so Studio loads the component cleanly. LINK_STYLE defaults to AUTO.
    settings = dict(comp.get("settings", {}))
    settings.setdefault("LINK_STYLE", "AUTO")
    param_lines = "\n".join(emit_param_lines(cat, unique, settings, keep_structural=True))

    # One <metadata> block per output flow (the schema each output carries).
    meta_blocks = "\n".join(
        metadata_block("FLOW", t["name"], [dict(c, name=c["target_name"]) for c in t["columns"]])
        for t in output_tables
    )
    output_tables_xml = "\n".join(_output_table_xml(t, main_row) for t in output_tables)
    input_tables_xml = "\n".join(_input_table_xml(t) for t in input_tables)

    return f'''  <node componentName="tMap" componentVersion="{comp_version}" offsetLabelX="0" offsetLabelY="0" posX="{pos_x}" posY="{pos_y}">
{param_lines}
{meta_blocks}
    <nodeData xsi:type="TalendMapper:MapperData">
      <uiProperties shellMaximized="true"/>
      <varTables sizeState="INTERMEDIATE" name="Var" minimized="true"/>
{output_tables_xml}
{input_tables_xml}
    </nodeData>
  </node>'''


# ============================================================
# Connections
# ============================================================


def flow_connection(source_unique, target_unique, row_label, columns, metaname=None, line_style="0"):
    # metaname identifies the schema the connection carries. For most flows it
    # is the source component; for a connection LEAVING a tMap it must be the
    # tMap OUTPUT TABLE name, or Studio cannot bind the mapping to the output.
    # line_style: "0" = main flow, "8" = a tMap LOOKUP flow (Talend uses this to
    # tell main inputs from lookups; without it a lookup is treated as main).
    metaname = metaname or source_unique
    traces = "\n".join(
        f'      <elementValue elementRef="TRACE_COLUMN" value="{xml_escape(c["name"])}" id="{i * 3}"/>\n'
        f'      <elementValue elementRef="TRACE_COLUMN_CHECKED" value="true" id="{i * 3 + 1}"/>\n'
        f'      <elementValue elementRef="TRACE_COLUMN_CONDITION" value="" id="{i * 3 + 2}"/>'
        for i, c in enumerate(columns)
    )
    return f'''  <connection connectorName="FLOW" label="{row_label}" lineStyle="{line_style}" metaname="{metaname}" offsetLabelX="0" offsetLabelY="0" source="{source_unique}" target="{target_unique}">
    <elementParameter field="TABLE" name="TRACES_CONNECTION_FILTER" show="false">
{traces}
    </elementParameter>
    <elementParameter field="CHECK" name="MONITOR_CONNECTION" value="false"/>
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{row_label}" show="false"/>
  </connection>'''


def subjob_block(head_unique):
    return f'''  <subjob>
    <elementParameter field="CHECK" name="SHOW_SUBJOB_TITLE" value="true" show="false"/>
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{head_unique}" show="false"/>
    <elementParameter field="COLOR" name="SUBJOB_TITLE_COLOR" value="0;93;185"/>
    <elementParameter field="COLOR" name="SUBJOB_COLOR" value="0;93;185"/>
  </subjob>'''


# ============================================================
# Job-level boilerplate
# ============================================================

JOB_PARAMETERS = """  <parameters>
    <elementParameter field="CLOSED_LIST" name="LOG4J_RUN_LEVEL" value="Info" show="false"/>
    <elementParameter field="TEXT" name="SCREEN_OFFSET_X" value="0" show="false"/>
    <elementParameter field="TEXT" name="SCREEN_OFFSET_Y" value="0" show="false"/>
    <elementParameter field="TEXT" name="REPOSITORY_CONNECTION_ID" value="" show="false"/>
    <elementParameter field="CHECK" name="IMPLICITCONTEXT_USE_PROJECT_SETTINGS" value="true" show="false"/>
    <elementParameter field="CHECK" name="STATANDLOG_USE_PROJECT_SETTINGS" value="true" show="false"/>
    <elementParameter field="CHECK" name="MULTI_THREAD_EXECATION" value="false"/>
    <elementParameter field="TEXT" name="PARALLELIZE_UNIT_SIZE" value="25000"/>
    <elementParameter field="CHECK" name="IMPLICIT_TCONTEXTLOAD" value="false"/>
    <elementParameter field="CHECK" name="ON_STATCATCHER_FLAG" value="false"/>
    <elementParameter field="CHECK" name="ON_LOGCATCHER_FLAG" value="false"/>
    <elementParameter field="CHECK" name="ON_METERCATCHER_FLAG" value="false"/>
    <elementParameter field="ENCODING_TYPE" name="ENCODING" value="ISO-8859-15" show="false"/>
    <elementParameter field="TECHNICAL" name="ENCODING:ENCODING_TYPE" value="ISO-8859-15" show="false"/>
    <elementParameter field="CHECK" name="CATCH_RUNTIME_ERRORS" value="true" show="false"/>
    <elementParameter field="CHECK" name="CATCH_USER_ERRORS" value="true" show="false"/>
    <elementParameter field="CHECK" name="CATCH_USER_WARNING" value="true" show="false"/>
    <elementParameter field="CHECK" name="CATCH_REALTIME_STATS" value="false" show="false"/>
  </parameters>"""


def _set_job_multithread(text, spec):
    """Honour the optional job-level "Multi thread execution" flag (Job > Extra).

    spec["multi_thread"] (bool/str) flips MULTI_THREAD_EXECATION; the optional
    spec["parallelize_unit_size"] sets PARALLELIZE_UNIT_SIZE. Left untouched when
    multi_thread is unset, so the golden/harvested default stands. Works on both
    the bare JOB_PARAMETERS and a harvested wrapper (every Standard job carries
    this parameter)."""
    mt = spec.get("multi_thread")
    if mt is None:
        return text
    on = mt is True or str(mt).strip().lower() in ("y", "yes", "true", "1", "on")
    text = re.sub(
        r'(name="MULTI_THREAD_EXECATION" value=")[^"]*(")',
        rf"\g<1>{'true' if on else 'false'}\g<2>",
        text,
        count=1,
    )
    unit = spec.get("parallelize_unit_size")
    if unit is not None:
        text = re.sub(
            r'(name="PARALLELIZE_UNIT_SIZE" value=")[^"]*(")',
            rf"\g<1>{xml_escape(str(unit))}\g<2>",
            text,
            count=1,
        )
    return text


def context_block(context_names):
    params = []
    for name, ctype in context_names:
        internal = "_ctx" + hashlib.md5(name.encode()).hexdigest()[:18]
        params.append(
            f'    <contextParameter comment="" name="{name}" prompt="{name}?"'
            f' promptNeeded="false" repositoryContextId="built-in" type="{ctype}"'
            f' value="" internalId="{internal}"/>'
        )
    inner = "\n".join(params)
    return f'  <context confirmationNeeded="false" hide="false" name="Default">\n{inner}\n  </context>'


# ============================================================
# Full job assembly
# ============================================================


def collect_context_names(spec):
    """Find context.X references in settings so we can declare them."""
    names = {"inDir": "id_String", "outDir": "id_String"}
    pat = re.compile(r"context\.([A-Za-z_][A-Za-z0-9_]*)")
    for comp in spec["components"]:
        for value in comp.get("settings", {}).values():
            for m in pat.findall(str(value)):
                names.setdefault(m, "id_String")
    return sorted(names.items())


# ============================================================
# Audit / stats scaffolding (opt-in via spec["scaffolding"] == "audit")
# ============================================================

AUDIT_CONTEXT = [
    ("JobName", "id_String"),
    ("PID", "id_String"),
    ("jobStartTime", "id_String"),
    ("jobEndTime", "id_String"),
    ("Job_Status", "id_String"),
    ("jobDuration", "id_String"),
    ("srcRecordCount", "id_Integer"),
    ("tgtRecordCount", "id_Integer"),
    ("rejectRecordCount", "id_Integer"),
]


def build_watermark_filter(wm, main_row="row1"):
    """tMap output filter for an incremental load: keep source rows whose
    watermark column is newer than the last watermark."""
    col = wm["column"]
    param = wm.get("param", "lastWatermark")
    pat = wm.get("pattern", "yyyy-MM-dd HH:mm:ss")
    return (
        f'{main_row}.{col} != null && {main_row}.{col}.after(TalendDate.parseDate("{pat}", context.{param}))'
    )


def build_watermark_read_code(wm):
    """Java (begin step) to load the last watermark and stamp the new one as the
    run start time. Store = 'file' (read a state file) or 'parameter' (passed in)."""
    param = wm.get("param", "lastWatermark")
    newp = wm.get("new_param", "newWatermark")
    pat = wm.get("pattern", "yyyy-MM-dd HH:mm:ss")
    default = wm.get("default", "1900-01-01 00:00:00")
    lines = []
    if wm.get("store") == "file":
        fexpr = wm["file"]  # a Java expression, e.g. context.controlDir+"/wm.txt"
        lines += [
            "try {",
            f"  context.{param} = new String(java.nio.file.Files.readAllBytes("
            f"java.nio.file.Paths.get({fexpr}))).trim();",
            f'  if (context.{param}.isEmpty()) context.{param} = "{default}";',
            "} catch (Exception e) {",
            f'  context.{param} = "{default}";',
            "}",
        ]
    else:
        lines += [f'if (context.{param} == null || context.{param}.isEmpty()) context.{param} = "{default}";']
    lines += [
        f'context.{newp} = TalendDate.getDate("{pat}");',
        f'System.out.println("lastWatermark : " + context.{param});',
    ]
    return "\n".join(lines)


def build_watermark_write_code(wm):
    """Java (end step) to persist the new watermark for the next run."""
    newp = wm.get("new_param", "newWatermark")
    if wm.get("store") == "file":
        fexpr = wm["file"]
        return (
            "try {\n"
            f"  java.nio.file.Files.write(java.nio.file.Paths.get({fexpr}), "
            f"context.{newp}.getBytes());\n"
            f'  System.out.println("newWatermark written : " + context.{newp});\n'
            "} catch (Exception e) { e.printStackTrace(); }"
        )
    # parameter store: surface it for the caller (scheduler/parent) to persist.
    # Later this is where an audit-table update would go.
    return f'System.out.println("newWatermark : " + context.{newp});'


# The house-standard End_Stats body. COMMON to every job — it reads the totals
# accumulated by the per-record step (SRC/LKP/TGT/REJECT_TOTAL), computes status
# and duration, and prints the summary. The only per-job variation lives in the
# accumulator (build_accumulator_code), where the NB_LINE references differ.
END_STATS_STANDARD = (
    "context.jobEndTime = TalendDate.getDate(\"yyyy-MM-dd'T'HH:mm:ss.SSSSSS\");\n"
    'context.srcRecordCount = globalMap.get("SRC_TOTAL") != null ? (Integer) globalMap.get("SRC_TOTAL") : 0;\n'
    'context.lkpRecordCount = globalMap.get("LKP_TOTAL") != null ? (Integer) globalMap.get("LKP_TOTAL") : 0;\n'
    'context.tgtRecordCount = globalMap.get("TGT_TOTAL") != null ? (Integer) globalMap.get("TGT_TOTAL") : 0;\n'
    'context.rejectRecordCount = globalMap.get("REJECT_TOTAL") != null ? (Integer) globalMap.get("REJECT_TOTAL") : 0;\n'
    'context.Job_Status = (context.rejectRecordCount == 0) ? "Success" : "Rejects";\n'
    "java.text.SimpleDateFormat format = new java.text.SimpleDateFormat(\"yyyy-MM-dd'T'HH:mm:ss.SSSSSS\");\n"
    "Date d1 = null;\n"
    "Date d2 = null;\n"
    "try {\n"
    "    d1 = format.parse(context.jobStartTime);\n"
    "    d2 = format.parse(context.jobEndTime);\n"
    "} catch (ParseException e) {\n"
    "    e.printStackTrace();\n"
    "}\n"
    "long diff = d2.getTime() - d1.getTime();\n"
    "long diffMilliseconds = diff % 1000;\n"
    "long diffSeconds = (diff / 1000) % 60;\n"
    "long diffMinutes = (diff / (60 * 1000)) % 60;\n"
    "long diffHours = (diff / (60 * 60 * 1000)) % 24;\n"
    'context.jobDuration = diffHours + ":" + diffMinutes + ":" + diffSeconds + ":" + diffMilliseconds;\n'
    'System.out.println("Job_Status:"+context.Job_Status);\n'
    'System.out.println("jobEndTime:"+context.jobEndTime);\n'
    'System.out.println("SRC_RecordCount:"+context.srcRecordCount);\n'
    'System.out.println("LKP_RecordCount:"+context.lkpRecordCount);\n'
    'System.out.println("TGT_RecordCount:"+context.tgtRecordCount);\n'
    'System.out.println("Reject_RecordCount:"+context.rejectRecordCount);\n'
    'System.out.println("jobDuration:"+context.jobDuration);'
)


def _nb(name):
    """Java snippet reading a component's NB_LINE return (0 if absent)."""
    return f'(globalMap.get("{name}_NB_LINE") != null ? (Integer) globalMap.get("{name}_NB_LINE") : 0)'


def build_accumulator_code(source_name, lookup_names, target_specs):
    """Per-record step (tJava_4): the ONLY per-job-varying stats code. Reads the
    actual source/lookup/target NB_LINE for this job and accumulates the totals
    the standard End_Stats prints, plus per-output counts (inserts/updates)."""
    lines = [f"int src = {_nb(source_name)};"]
    lines.append("int lkp = " + (" + ".join(_nb(n) for n in lookup_names) if lookup_names else "0") + ";")
    tgt_terms = []
    for name, label in target_specs:
        var = re.sub(r"\W", "_", label) + "Count"
        lines.append(f"int {var} = {_nb(name)};")
        lines.append(f'globalMap.put("{label}_COUNT", {var});')
        lines.append(f'System.out.println("{label} rows : " + {var});')
        tgt_terms.append(var)
    lines.append("int tgt = " + (" + ".join(tgt_terms) if tgt_terms else "0") + ";")
    lines += [
        'int src_total = ((Integer) globalMap.get("SRC_TOTAL")) + src;',
        'int lkp_total = ((Integer) globalMap.get("LKP_TOTAL")) + lkp;',
        'int tgt_total = ((Integer) globalMap.get("TGT_TOTAL")) + tgt;',
        'globalMap.put("SRC_TOTAL", src_total);',
        'globalMap.put("LKP_TOTAL", lkp_total);',
        'globalMap.put("TGT_TOTAL", tgt_total);',
        'globalMap.put("REJECT_TOTAL", src_total - tgt_total);',
    ]
    return "\n".join(lines)


def build_end_stats_code(source_name, target_specs):
    """Java for the End_Stats tJava: read NB_LINE for the source and EACH output
    target (labelled, e.g. inserts/updates) so per-output counts are captured.
    target_specs = [(component_unique_name, label), ...]."""
    lines = [
        "context.jobEndTime = TalendDate.getDate(\"yyyy-MM-dd'T'HH:mm:ss.SSSSSS\");",
        f'int src = globalMap.get("{source_name}_NB_LINE") != null '
        f'? (Integer) globalMap.get("{source_name}_NB_LINE") : 0;',
        "context.srcRecordCount = src;",
        'System.out.println("Source rows read : " + src);',
    ]
    total_terms = []
    for name, label in target_specs:
        var = re.sub(r"\W", "_", label) + "Count"
        lines += [
            f'int {var} = globalMap.get("{name}_NB_LINE") != null '
            f'? (Integer) globalMap.get("{name}_NB_LINE") : 0;',
            f'globalMap.put("{label}_COUNT", {var});',
            f'System.out.println("{label} rows : " + {var});',
        ]
        total_terms.append(var)
    if total_terms:
        lines += [
            f"int tgt = {' + '.join(total_terms)};",
            "context.tgtRecordCount = tgt;",
            "context.rejectRecordCount = src - tgt;",
            'context.Job_Status = (context.rejectRecordCount == 0) ? "Success" : "Rejects";',
        ]
    return "\n".join(lines)


def _tjava_node(unique, code, idx, label=""):
    label_param = (
        f'\n    <elementParameter field="TEXT" name="LABEL" value="{xml_escape(label)}"/>' if label else ""
    )
    return f'''  <node componentName="tJava" componentVersion="0.101" offsetLabelX="0" offsetLabelY="0" posX="{250 + idx * 230}" posY="400">
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{unique}" show="false"/>
    <elementParameter field="MEMO_EDITOR_JAVA" name="CODE" value="{xml_escape(code)}"/>
    <elementParameter field="MEMO_EDITOR_IMPORT" name="IMPORT" value="//import java.util.List;"/>{label_param}
    <elementParameter field="TEXT" name="CONNECTION_FORMAT" value="row"/>
    <metadata connector="FLOW" name="{unique}"/>
  </node>'''


def _tprejob_node(unique):
    return f'''  <node componentName="tPrejob" componentVersion="0.102" offsetLabelX="13" offsetLabelY="0" posX="40" posY="400">
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{unique}" show="false"/>
    <elementParameter field="TEXT" name="CONNECTION_FORMAT" value="row"/>
  </node>'''


def _trigger_connection(connector, label, line_style, source, target, name):
    return f'''  <connection connectorName="{connector}" label="{label}" lineStyle="{line_style}" metaname="{source}" offsetLabelX="0" offsetLabelY="0" source="{source}" target="{target}">
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{name}" show="false"/>
  </connection>'''


def audit_scaffolding(source_unique, target_specs):
    """Return (nodes, connections, subjob_heads) wrapping the main flow with
    begin/end stats, mirroring the V_FileFullLoad house style but self-contained
    (no external joblets required). target_specs = [(unique_name, label)]."""
    begin_code = (
        "context.JobName = jobName;\n"
        'context.PID = "" + this.pid;\n'
        "context.jobStartTime = TalendDate.getDate(\"yyyy-MM-dd'T'HH:mm:ss.SSSSSS\");\n"
        'System.out.println("JobName:" + context.JobName);\n'
        'System.out.println("Job_StartTime:" + context.jobStartTime);\n'
        'System.out.println("PID:" + context.PID);'
    )
    end_code = build_end_stats_code(source_unique, target_specs)

    prejob = "tPrejob_1"
    begin = "tJava_1"
    end = "tJava_2"

    nodes = [
        _tprejob_node(prejob),
        _tjava_node(begin, begin_code, 1, label="Begin_Stats"),
        _tjava_node(end, end_code, 4, label="End_Stats"),
    ]
    connections = [
        _trigger_connection("COMPONENT_OK", "OnComponentOk", "3", prejob, begin, "OnComponentOk1"),
        _trigger_connection("SUBJOB_OK", "OnSubjobOk", "1", source_unique, end, "OnSubjobOk1"),
    ]
    subjob_heads = [prejob, end]
    return nodes, connections, subjob_heads


def component_kind(ctype, catalog):
    """Classify a component as FILE / DB / OTHER from its catalog families.

    Used to shape the generated flow: file sources iterate a directory, DB
    sources query directly.
    """
    cat = catalog.get(ctype, {})
    fams = " ".join(cat.get("families", [])).lower()
    name = ctype.lower()
    if "file" in fams or "file" in name:
        return "FILE"
    if "database" in fams or "elt" in fams or "cloud db" in fams or "nosql" in fams:
        return "DB"
    if any(
        name.startswith(p)
        for p in (
            "tmysql",
            "toracle",
            "tpostgres",
            "tmssql",
            "tjdbc",
            "tdb2",
            "tsnowflake",
            "tredshift",
            "tsybase",
            "tgreenplum",
            "tvertica",
            "tteradata",
            "tinformix",
            "tnetezza",
            "thive",
            "tdb",
        )
    ):
        return "DB"
    return "OTHER"


def build_tfilelist_node(unique, idx, directory_expr, filemask='"*"', pos=None):
    """Build a tFileList node that iterates files in a directory (house pattern)."""
    pos_x, pos_y = pos if pos else (64, 288)
    return f'''  <node componentName="tFileList" componentVersion="0.102" offsetLabelX="0" offsetLabelY="0" posX="{pos_x}" posY="{pos_y}">
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{unique}" show="false"/>
    <elementParameter field="DIRECTORY" name="DIRECTORY" value="{xml_escape(directory_expr)}"/>
    <elementParameter field="CLOSED_LIST" name="LIST_MODE" value="FILES"/>
    <elementParameter field="CHECK" name="INCLUDSUBDIR" value="false"/>
    <elementParameter field="CLOSED_LIST" name="CASE_SENSITIVE" value="YES"/>
    <elementParameter field="CHECK" name="ERROR" value="false"/>
    <elementParameter field="CHECK" name="GLOBEXPRESSIONS" value="true"/>
    <elementParameter field="TABLE" name="FILES">
      <elementValue elementRef="FILEMASK" value="{xml_escape(filemask)}" id="0"/>
    </elementParameter>
    <elementParameter field="RADIO" name="ORDER_BY_NOTHING" value="true"/>
    <elementParameter field="RADIO" name="ORDER_BY_FILENAME" value="false"/>
    <elementParameter field="RADIO" name="ORDER_BY_FILESIZE" value="false"/>
    <elementParameter field="RADIO" name="ORDER_BY_MODIFIEDDATE" value="false"/>
    <elementParameter field="RADIO" name="ORDER_ACTION_ASC" value="true"/>
    <elementParameter field="RADIO" name="ORDER_ACTION_DESC" value="false"/>
    <elementParameter field="CHECK" name="IFEXCLUDE" value="false"/>
    <elementParameter field="TEXT" name="EXCLUDEFILEMASK" value="&quot;*.txt&quot;" show="false"/>
    <elementParameter field="CHECK" name="FORMAT_FILEPATH_TO_SLASH" value="false"/>
    <elementParameter field="TEXT" name="CONNECTION_FORMAT" value="row"/>
  </node>'''


def iterate_connection(source, target):
    return _trigger_connection("ITERATE", "Iterate", "7", source, target, "Iterate1")


def _build_flow(spec, catalog):
    """Build just the data-flow region, SHAPED BY the source/target kind:

      - FILE source  -> tFileList -> ITERATE -> source -> [tMap] -> target
                        (the source reads the currently iterated file)
      - DB source    -> source(query) -> [tMap] -> target   (no tFileList)

    Iteration auto-defaults to ON for file sources; override with
    spec["iterate"] or the source component's "iterate" flag. Returns a dict
    with the generated node/connection blocks and the key unique names
    (source / target / subjob head).
    """
    components = spec["components"]
    schema = normalize_schema(spec.get("schema", []))
    source_schema = normalize_schema(spec["source_schema"]) if spec.get("source_schema") else schema
    output_schema = normalize_schema(spec["output_schema"]) if spec.get("output_schema") else schema

    sources = [c for c in components if c.get("role", "").upper() == "SOURCE"]
    targets = [c for c in components if c.get("role", "").upper() == "TARGET"]
    transforms = [c for c in components if c.get("role", "").upper() == "TRANSFORM"]
    lookups = [c for c in components if c.get("role", "").upper() == "LOOKUP"]

    if not sources or not targets:
        raise ValueError("Job spec must contain at least one SOURCE and one TARGET component.")

    source = sources[0]
    target = targets[0]
    tmap = transforms[0] if transforms else None
    if lookups and not tmap:
        raise ValueError("LOOKUP components require a tMap (add a TRANSFORM component).")

    # Shape the flow by source kind: file sources iterate a directory.
    source_kind = component_kind(source["type"], catalog)
    iterate = source.get("iterate", spec.get("iterate", source_kind == "FILE"))

    nodes = []
    connections = []
    head = source["name"]
    source_prebuilt = False
    jdbc_conn_name = None  # set when a JDBC source builds the shared connection

    # JDBC (tacokit) source: a real JDBCConnection + JDBCInput pair replaces the
    # classic source node. The connection is the subjob head; OnComponentOk fires
    # the input (same subjob), which reads via that existing connection. Driver
    # sets spec["_jdbc"] (the connection's jdbc config) for jdbc-connection jobs.
    jdbc = spec.get("_jdbc")
    if jdbc:
        import framework_paths as _fpx
        import tck_jdbc

        conn_name, input_name = "tDBConnection_1", source["name"]
        table = source.get("schema_from_db", {}).get("table", "")
        query = source.get("settings", {}).get("QUERY") or f'"SELECT * FROM {table}"'
        jars = jdbc.get("jars") or ([jdbc["jar"]] if jdbc.get("jar") else [])
        jar_mvn = jdbc.get("driver_mvn") or (tck_jdbc.jar_to_mvn(_fpx.expand_env(jars[0])) if jars else "")
        nodes.append(
            tck_jdbc.build_jdbc_connection_node(
                conn_name,
                _fpx.expand_env(jdbc["url"]),
                jdbc["driver"],
                jar_mvn,
                user=_fpx.expand_env(jdbc.get("user", "")),
                password=_fpx.expand_env(jdbc.get("password", "")),
                pos=(256, 288),
            )
        )
        nodes.append(
            tck_jdbc.build_jdbc_input_node(input_name, conn_name, query, source_schema, pos=(448, 288))
        )
        connections.append(
            _trigger_connection(
                "COMPONENT_OK", "OnComponentOk", "3", conn_name, input_name, "OnComponentOk_JDBC"
            )
        )
        head = conn_name
        jdbc_conn_name = conn_name
        source_prebuilt = True
        iterate = False

    if iterate:
        # tFileList iterates context.inDir and feeds the file source one file
        # at a time; the source reads the current iterated file path.
        list_name = source.get("iterate_list_name", "tFileList_1")
        list_dir = source.get("iterate_dir", "context.inDir")
        list_mask = source.get("iterate_filemask", '"*"')
        nodes.append(build_tfilelist_node(list_name, 0, list_dir, list_mask, pos=(64, 288)))
        connections.append(iterate_connection(list_name, source["name"]))
        source = dict(source)  # don't mutate the caller's spec
        src_settings = dict(source.get("settings", {}))
        src_settings.setdefault("FILENAME", f'((String)globalMap.get("{list_name}_CURRENT_FILEPATH"))')
        source["settings"] = src_settings
        head = list_name

    if tmap:
        main_row = "row1"
        out_name = "out1"
        if not source_prebuilt:
            nodes.append(build_node(source, catalog, 0, source_schema, "SOURCE", pos=(256, 288)))
        input_tables = [{"row": main_row, "columns": source_schema, "lookup": False, "inner_join": False}]
        connections.append(flow_connection(source["name"], tmap["name"], main_row, source_schema))

        for li, lk in enumerate(lookups):
            lk_row = f"row{li + 2}"
            inner = str(lk.get("join_type", "INNER")).upper().startswith("INNER")
            lk_schema = normalize_schema(lk.get("schema", []))
            if not inner:
                # LEFT OUTER: lookup columns can be null on no-match, so make them
                # nullable. Talend then generates object types (Integer, not int),
                # which is what lets null-check filters (row2.key == null) compile.
                lk_schema = [dict(c, nullable=True) for c in lk_schema]
            joins = lk.get("join_keys", [])
            join_map = {pair[1]: pair[0] for pair in joins}
            lk_cols = []
            for col in lk_schema:
                col = dict(col)
                if col["name"] in join_map:
                    col["join_expr"] = f"{main_row}.{join_map[col['name']]}"
                lk_cols.append(col)
            nodes.append(build_node(lk, catalog, li + 3, lk_schema, "SOURCE", pos=(256, 448 + li * 112)))
            input_tables.append({"row": lk_row, "columns": lk_cols, "lookup": True, "inner_join": inner})
            # lineStyle="8" marks this as a tMap lookup flow (not a main flow).
            connections.append(flow_connection(lk["name"], tmap["name"], lk_row, lk_schema, line_style="8"))

        # Build the tMap output table(s). A single output (default) or several
        # filtered outputs (a delta insert/update/reject router) when the spec
        # declares `outputs` and each TARGET names which `output` it receives.
        if spec.get("outputs"):
            output_tables = []
            for out in spec["outputs"]:
                cols = normalize_schema(out.get("columns", spec.get("output_schema", [])))
                output_tables.append({"name": out["name"], "filter": out.get("filter"), "columns": cols})
            out_by_name = {o["name"]: o for o in output_tables}

            nodes.append(
                build_tmap_node(tmap, catalog, 1, output_tables, input_tables, main_row, pos=(560, 288))
            )

            # Route each TARGET to the output it names (target["output"]).
            target_specs = []
            for ti, tgt in enumerate(targets):
                out_name = tgt.get("output") or output_tables[ti]["name"]
                out_def = out_by_name.get(out_name, output_tables[0])
                tgt_schema = [dict(c, name=c["target_name"]) for c in out_def["columns"]]
                nodes.append(
                    build_node(tgt, catalog, 2 + ti, tgt_schema, "TARGET", pos=(896, 288 + ti * 128))
                )
                connections.append(
                    flow_connection(tmap["name"], tgt["name"], out_name, tgt_schema, metaname=out_name)
                )
                target_specs.append((tgt["name"], out_name))
        else:
            out_name = "out1"
            # A watermark (incremental) delta filters the single output to rows
            # newer than the last watermark.
            wm = spec.get("watermark")
            out_filter = (
                build_watermark_filter(wm, main_row)
                if (wm and str(spec.get("delta_type", "")).lower() == "watermark")
                else None
            )
            output_tables = [{"name": out_name, "filter": out_filter, "columns": output_schema}]
            nodes.append(
                build_tmap_node(tmap, catalog, 1, output_tables, input_tables, main_row, pos=(560, 288))
            )
            target_schema = [dict(c, name=c["target_name"]) for c in output_schema]
            nodes.append(build_node(target, catalog, 2, target_schema, "TARGET", pos=(896, 288)))
            # The connection leaving the tMap carries the OUTPUT TABLE name as its
            # metaname so Studio binds it to that tMap output (and its mappings).
            connections.append(
                flow_connection(tmap["name"], target["name"], out_name, target_schema, metaname=out_name)
            )
            target_specs = [(target["name"], "target")]
    else:
        if not source_prebuilt:
            nodes.append(build_node(source, catalog, 0, schema, "SOURCE", pos=(256, 288)))
        # JDBC (tacokit) target: a real JDBCOutput writing via the shared
        # connection (db->db over JDBC). Driver sets spec["_jdbc_out"] = {table,
        # data_action, create_if_not_exists}.
        jdbc_out = spec.get("_jdbc_out")
        if jdbc_out and jdbc_conn_name:
            import tck_jdbc

            nodes.append(
                tck_jdbc.build_jdbc_output_node(
                    target["name"],
                    jdbc_conn_name,
                    jdbc_out["table"],
                    schema,
                    data_action=jdbc_out.get("data_action", "INSERT"),
                    create_if_not_exists=jdbc_out.get("create_if_not_exists", False),
                    pos=(704, 288),
                )
            )
        else:
            nodes.append(build_node(target, catalog, 1, schema, "TARGET", pos=(560, 288)))
        connections.append(flow_connection(source["name"], target["name"], "row1", schema))
        target_specs = [(target["name"], "target")]

    return {
        "nodes": nodes,
        "connections": connections,
        "source": source["name"],
        "target": target["name"],
        "tmap": tmap["name"] if tmap else None,
        "targets": target_specs,  # [(unique_name, label)] for per-output stats
        "lookups": [lk["name"] for lk in lookups],
        "head": head,  # subjob head of the data flow (tFileList when iterating)
    }


def build_item(spec, catalog):
    """Return the full .item XML text for a job spec.

    Three modes:
      - spec["wrapper"]: splice the generated flow into a harvested house
        scaffolding skeleton (prejob, context-load, stats, joblets).
      - spec["scaffolding"] == "audit": self-contained begin/end stats wrapper.
      - otherwise: a bare SOURCE -> [tMap] -> TARGET job.
    """
    if spec.get("wrapper"):
        return build_item_wrapped(spec, catalog)

    header = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<talendfile:ProcessType xmi:version="2.0" xmlns:xmi="http://www.omg.org/XMI"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        ' xmlns:TalendMapper="http://www.talend.org/mapper"'
        ' xmlns:talendfile="platform:/resource/org.talend.model/model/TalendFile.xsd"'
        ' defaultContext="Default" jobType="Standard">'
    )

    context_names = collect_context_names(spec)
    use_audit = str(spec.get("scaffolding", "")).lower() == "audit"
    if use_audit:
        existing = {n for n, _ in context_names}
        context_names = context_names + [c for c in AUDIT_CONTEXT if c[0] not in existing]

    parts = [header, context_block(context_names), JOB_PARAMETERS]

    flow = _build_flow(spec, catalog)
    nodes = list(flow["nodes"])
    connections = list(flow["connections"])
    subjob_heads = [flow["head"]]

    if use_audit:
        audit_nodes, audit_conns, audit_heads = audit_scaffolding(flow["source"], flow["targets"])
        nodes.extend(audit_nodes)
        connections.extend(audit_conns)
        subjob_heads = audit_heads[:1] + subjob_heads + audit_heads[1:]

    parts.extend(nodes)
    parts.extend(connections)
    for head in subjob_heads:
        parts.append(subjob_block(head))
    parts.append("</talendfile:ProcessType>")

    text = "\n".join(parts) + "\n"
    text = _set_job_multithread(text, spec)
    default_dir = spec.get("default_file_dir", DEFAULT_FILE_DIR)
    return text.replace("__COMP_DEFAULT_FILE_DIR__", default_dir)


# ============================================================
# Wrapper (skeleton) mode: reuse harvested house scaffolding
# ============================================================

_NODE_RE = re.compile(r"[ \t]*<node\b.*?</node>\n?", re.S)
_CONN_RE = re.compile(r"[ \t]*<connection\b.*?</connection>\n?", re.S)
_SUBJOB_RE = re.compile(r"[ \t]*<subjob>.*?</subjob>\n?", re.S)
_UNIQUE_RE = re.compile(r'name="UNIQUE_NAME" value="([^"]+)"')


def _strip_marked(text, block_re, should_drop, marker):
    """Remove blocks for which should_drop(block) is True, leaving `marker`
    once at the position of the first dropped block."""
    pieces = []
    last = 0
    inserted = False
    for m in block_re.finditer(text):
        if should_drop(m.group(0)):
            pieces.append(text[last : m.start()])
            if not inserted:
                indent = re.match(r"[ \t]*", m.group(0)).group(0)
                pieces.append(f"{indent}{marker}\n")
                inserted = True
            last = m.end()
    pieces.append(text[last:])
    return "".join(pieces)


def harvest_wrapper(golden_text, flow_map):
    """Turn a golden .item into a reusable scaffolding wrapper.

    Removes the variable data-flow nodes/connections/subjobs (the components in
    flow_map) and leaves markers (__FLOW_NODES__, __FLOW_CONNECTIONS__,
    __FLOW_SUBJOBS__) where the generated flow will be spliced in. Bridge
    connections and stats code that referenced the flow are rewritten to tokens
    (__FLOW_HEAD__, __SOURCE__, __TARGET__) so the generator can bind them to
    the freshly generated component names.
    """
    flow_names = set(flow_map.values())

    def conn_endpoints(block):
        s = re.search(r'\bsource="([^"]+)"', block)
        t = re.search(r'\btarget="([^"]+)"', block)
        return (s.group(1) if s else None, t.group(1) if t else None)

    def has_flow_name(block):
        m = _UNIQUE_RE.search(block)
        return m is not None and m.group(1) in flow_names

    # 1. Drop flow nodes.
    text = _strip_marked(golden_text, _NODE_RE, has_flow_name, "__FLOW_NODES__")

    # 2. Drop flow-internal connections (both ends inside the flow).
    def drop_conn(block):
        s, t = conn_endpoints(block)
        return s in flow_names and t in flow_names

    text = _strip_marked(text, _CONN_RE, drop_conn, "__FLOW_CONNECTIONS__")

    # 3. Drop flow subjob heads.
    def drop_subjob(block):
        m = _UNIQUE_RE.search(block)
        return m is not None and m.group(1) in flow_names

    text = _strip_marked(text, _SUBJOB_RE, drop_subjob, "__FLOW_SUBJOBS__")

    # 4. Tokenize remaining references to the flow (bridge connections + stats
    #    Java code that reads <comp>_NB_LINE).
    text = text.replace(flow_map["head"], "__FLOW_HEAD__")
    text = text.replace(flow_map["source"], "__SOURCE__")
    text = text.replace(flow_map["target"], "__TARGET__")
    return text


def load_or_harvest_wrapper(spec):
    name = spec["wrapper"]
    wrapper_path = TEMPLATE_DIR / f"{name}.wrapper.item"
    if wrapper_path.exists() and not spec.get("rebuild_wrapper"):
        return wrapper_path.read_text(encoding="utf-8")

    golden = Path(spec.get("wrapper_source", DEFAULT_WRAPPER_SOURCE))
    if not golden.exists():
        raise FileNotFoundError(
            f"Wrapper golden job not found: {golden}. Set spec['wrapper_source'] "
            "to a real .item to harvest the scaffolding from."
        )
    flow_map = spec.get("wrapper_flow", DEFAULT_WRAPPER_FLOW)
    wrapper_text = harvest_wrapper(golden.read_text(encoding="utf-8"), flow_map)
    TEMPLATE_DIR.mkdir(exist_ok=True)
    wrapper_path.write_text(wrapper_text, encoding="utf-8")
    return wrapper_text


def _next_free_name(name, taken):
    """Return a non-colliding variant of `name` (bump/append a numeric suffix)."""
    m = re.match(r"^(.*?)(\d+)$", name)
    base, n = (m.group(1), int(m.group(2))) if m else (name + "_", 1)
    i = n + 1
    while f"{base}{i}" in taken:
        i += 1
    return f"{base}{i}"


def _inject_context_params(text, params):
    """Add contextParameter entries to the <context> block if not already present.
    Each param is (name, type) or (name, type, default_value)."""
    existing = set(re.findall(r'<contextParameter[^>]*name="(\w+)"', text))
    lines = []
    for entry in params:
        name, ctype = entry[0], entry[1]
        default = entry[2] if len(entry) > 2 else ""
        if name in existing:
            continue
        existing.add(name)
        internal = "_wm" + hashlib.md5(name.encode()).hexdigest()[:18]
        lines.append(
            f'    <contextParameter comment="" name="{name}" prompt="{name}?"'
            f' promptNeeded="false" repositoryContextId="built-in" type="{ctype}"'
            f' value="{xml_escape(default)}" internalId="{internal}"/>'
        )
    if not lines:
        return text
    return text.replace("</context>", "\n".join(lines) + "\n  </context>", 1)


def _insert_before(text, needle, content):
    """Insert `content` immediately before the first `needle` occurrence.
    Fails loudly if the anchor is missing (silent no-op would mis-wire)."""
    if needle not in text:
        raise ValueError(f"splice anchor not found: {needle!r}")
    return text.replace(needle, content + needle, 1)


def run_if_connection(source, target, condition, name):
    """A RUN_IF trigger: target fires only when `condition` (Java) is true."""
    return f'''  <connection connectorName="RUN_IF" label="If" lineStyle="6" metaname="{source}" offsetLabelX="0" offsetLabelY="0" source="{source}" target="{target}">
    <elementParameter field="MEMO_JAVA" name="CONDITION" value="{xml_escape(condition)}"/>
    <elementParameter field="TEXT" name="UNIQUE_NAME" value="{name}" show="false"/>
  </connection>'''


def build_reconcile_gate(spec, catalog, end_node="tJava_1"):
    """Return (tDie node, RUN_IF connection, context_params) that FAIL the job
    (non-zero JVM exit, so Autosys/TAC sees failure) when rejects exceed the
    threshold. rejectRecordCount = src - tgt, so this also catches silent row
    loss (not every source row reached the target)."""
    rc = spec["reconcile"]
    maxr = rc.get("max_rejects", 0)
    exit_code = str(rc.get("exit_code", 1))
    die = "tDie_Reconcile_1"
    msg = (
        '"Reconciliation FAILED for "+jobName+": src="+context.srcRecordCount'
        '+" tgt="+context.tgtRecordCount+" reject="+context.rejectRecordCount'
        '+" (max allowed "+context.maxRejects+")"'
    )
    comp = {"type": "tDie", "name": die, "settings": {"MESSAGE": msg, "CODE": exit_code, "EXIT_JVM": "true"}}
    node = build_node(comp, catalog, 7, [], "OTHER", pos=(896, 640))
    condition = "context.rejectRecordCount > context.maxRejects"
    conn = run_if_connection(end_node, die, condition, "runIf_Reconcile")
    return node, conn, [("maxRejects", "id_Integer", str(maxr))]


def build_s3_command(s3cfg):
    """Build the Java expression for the aws s3 cp command (IAM-role creds by
    default; --profile/--region added only when configured). Bucket/prefix/region
    are context vars so they can be overridden at runtime."""
    parts = [
        '"aws s3 cp "',
        "context.stagingDir",
        '" s3://"',
        "context.s3Bucket",
        '"/"',
        "context.s3Prefix",
        '"/ --recursive"',
    ]
    if s3cfg.get("region"):
        parts += ['" --region "', "context.s3Region"]
    if s3cfg.get("auth") == "profile" and s3cfg.get("profile"):
        parts += [f'" --profile {s3cfg["profile"]}"']
    return "+".join(parts)


def build_s3_upload(spec, catalog, end_node="tJava_1"):
    """Return (node, connection, context_params) that push the staged output to
    S3 via `aws s3 cp`, fired from End_Stats so it only runs on success."""
    s3cfg = spec["s3"]
    system = "tSystem_S3_1"
    command = build_s3_command(s3cfg)
    comp = {"type": "tSystem", "name": system, "settings": {"USE_SINGLE_COMMAND": "true", "COMMAND": command}}
    node = build_node(comp, catalog, 6, [], "OTHER", pos=(560, 640))
    conn = _trigger_connection("COMPONENT_OK", "OnComponentOk", "3", end_node, system, "OnComponentOk_S3")
    ctx = [
        ("s3Bucket", "id_String", s3cfg.get("bucket", "")),
        ("s3Prefix", "id_String", s3cfg.get("prefix", "")),
    ]
    if s3cfg.get("region"):
        ctx.append(("s3Region", "id_String", s3cfg.get("region")))
    return node, conn, ctx


def find_stats_nodes(text):
    """Identify the three house stats tJava nodes by their CODE signature (not by
    fixed unique names), so renaming them in the golden job can't silently
    mis-wire the splice. Returns {begin, end, accumulator} -> unique name and
    raises if any role can't be found."""
    roles = {}
    for m in re.finditer(r'<node componentName="tJava".*?</node>', text, re.S):
        node = m.group(0)
        u = re.search(r'name="UNIQUE_NAME" value="(\w+)"', node)
        c = re.search(r'name="CODE" value="(.*?)"/>', node, re.S)
        if not u:
            continue
        name, code = u.group(1), (c.group(1) if c else "")
        if "jobEndTime" in code and "jobDuration" in code:
            roles["end"] = name  # End_Stats (status, duration, prints)
        elif "jobStartTime" in code:
            roles["begin"] = name  # Begin_Stats (start time, init totals)
        elif "_NB_LINE" in code or "__SOURCE__" in code:
            roles["accumulator"] = name  # per-record NB_LINE accumulator
    missing = {"begin", "end", "accumulator"} - set(roles)
    if missing:
        raise ValueError(
            f"house wrapper is missing stats node(s) {sorted(missing)} — the golden "
            "job changed; re-check Begin/End/accumulator tJava code signatures"
        )
    return roles


def _edit_tjava_code(text, unique, transform):
    """Apply `transform(old_code_value)` to the CODE of the tJava node named
    `unique`. Raises if the node (or its CODE) is not found — a silent miss
    would leave the wrong stats/watermark code in place."""
    node_re = re.compile(r'<node componentName="tJava".*?</node>', re.S)
    hits = {"node": 0, "code": 0}

    def repl(m):
        node = m.group(0)
        if f'name="UNIQUE_NAME" value="{unique}"' not in node:
            return node
        hits["node"] += 1
        new_node, n = re.subn(
            r'(name="CODE" value=")([^"]*)(")',
            lambda mm: mm.group(1) + transform(mm.group(2)) + mm.group(3),
            node,
            count=1,
        )
        hits["code"] += n
        return new_node

    out = node_re.sub(repl, text)
    if hits["node"] == 0:
        raise ValueError(f"tJava node '{unique}' not found for code edit")
    if hits["code"] == 0:
        raise ValueError(f"CODE parameter not found in tJava node '{unique}'")
    return out


def _append_tjava_code(text, unique, extra):
    """Append `extra` Java to the CODE of the tJava node named `unique`."""
    return _edit_tjava_code(text, unique, lambda old: old + "&#xD;&#xA;" + xml_escape(extra))


def _replace_tjava_code(text, unique, new_code):
    """Replace the CODE element-parameter of the tJava node named `unique`."""
    return _edit_tjava_code(text, unique, lambda _old: xml_escape(new_code))


def _activate_node(text, unique):
    """Set the ACTIVATE flag of the node named `unique` to true (a deactivated
    component is greyed out in Studio and never runs). No-op if absent."""
    node_re = re.compile(r"<node\b[^>]*>.*?</node>", re.S)

    def repl(m):
        node = m.group(0)
        if f'name="UNIQUE_NAME" value="{unique}"' not in node:
            return node
        return re.sub(r'(name="ACTIVATE" value=")false(")', r"\g<1>true\g<2>", node, count=1)

    return node_re.sub(repl, text)


def _enable_joblet_trigger(text, target, source_node):
    """Activate the trigger feeding a wrapper joblet (e.g. SUCCESS_FLOW_1) and
    re-source it from the discovered End_Stats node.

    The harvested house wrapper carries the SUCCESS_FLOW trigger with
    ACTIVATE="false" (deactivated) and a hardcoded source. This flips it on and
    points it at `source_node` (stats["end"]) so the joblet fires on success no
    matter what the End_Stats node is named. No-op if the trigger isn't present.
    """
    pat = re.compile(r'<connection\b[^>]*\btarget="' + re.escape(target) + r'">.*?</connection>', re.S)
    m = pat.search(text)
    if not m:
        return text
    block = m.group(0)
    block = re.sub(r'(\bsource=")[^"]*(")', rf"\g<1>{source_node}\g<2>", block)
    block = re.sub(r'(\bmetaname=")[^"]*(")', rf"\g<1>{source_node}\g<2>", block)
    block = re.sub(r'(name="ACTIVATE" value=")false(")', r"\g<1>true\g<2>", block)
    return text[: m.start()] + block + text[m.end() :]


def _relayout_wrapped(text, flow, stats):
    """Reposition every node into a tidy 3-lane grid:
        lane 1 (y=64)   prejob: tPrejob -> context-load -> begin -> cleanup
        lane 2 (y=240)  data flow: [tFileList] -> source -> [tMap] -> target(s),
                        lookups just below, accumulator at the right
        lane 3 (y=416)  stats/joblets; lane 4 (y=592) gate/S3
    Stats nodes are placed by their discovered names (stats dict), so the layout
    survives a renamed golden job. Nodes not in the map keep their position."""
    PJ, FLOW_Y, ST, GATE, STEP = 64, 240, 416, 592, 192
    pos = {
        # prejob lane (harvested wrapper nodes)
        "tPrejob_1": (48, PJ),
        "tFileInputDelimited_1": (224, PJ),
        "tContextLoad_1": (400, PJ),
        "tFileDelete_1": (784, PJ),
        # stats lane joblets + gate lane; End_Stats aligns under the source (x=64)
        # so OnSubjobOk -> End_Stats -> If -> tDie is one straight vertical.
        "SUCCESS_FLOW_1": (256, ST),
        "ERROR_TRACING_1": (480, ST),
        "tDie_Reconcile_1": (64, GATE),
        "tSystem_S3_1": (256, GATE),
    }
    # stats tJava nodes by discovered role.
    pos[stats["begin"]] = (592, PJ)
    pos[stats["end"]] = (64, ST)
    # data-flow lane, left to right.
    x = 64
    if flow.get("head") and flow["head"] != flow.get("source"):
        pos[flow["head"]] = (x, FLOW_Y)
        x += STEP  # tFileList
    pos[flow["source"]] = (x, FLOW_Y)
    x += STEP
    if flow.get("tmap"):
        pos[flow["tmap"]] = (x, FLOW_Y)
        x += STEP
    for i, (tname, _label) in enumerate(flow.get("targets", [])):
        pos[tname] = (x, FLOW_Y + i * 128)
    x += STEP
    pos[stats["accumulator"]] = (x, FLOW_Y)  # accumulator after target
    for i, lk in enumerate(flow.get("lookups", [])):  # lookups just below source
        pos[lk] = (64 + STEP, FLOW_Y + 160 + i * 112)

    def repl(m):
        node = m.group(0)
        u = re.search(r'name="UNIQUE_NAME" value="(\w+)"', node)
        if u and u.group(1) in pos:
            x_, y_ = pos[u.group(1)]
            node = re.sub(r'posX="-?\d+" posY="-?\d+"', f'posX="{x_}" posY="{y_}"', node, count=1)
        return node

    return re.sub(r"<node\b.*?</node>", repl, text, flags=re.S)


def _resolve_name_collisions(spec, reserved):
    """Rename generated flow components whose names collide with the wrapper's
    reserved scaffolding names, so the common wrapper applies to any config."""
    taken = set(reserved) | {c["name"] for c in spec["components"]}
    new_components = []
    for c in spec["components"]:
        if c["name"] in reserved:
            new_name = _next_free_name(c["name"], taken)
            taken.add(new_name)
            print(
                f"  note: renamed {c.get('role', '?')} '{c['name']}' -> '{new_name}' "
                "(collides with wrapper scaffolding)"
            )
            c = dict(c, name=new_name)
        new_components.append(c)
    return dict(spec, components=new_components)


def build_item_wrapped(spec, catalog):
    """Splice the generated data flow into the harvested house scaffolding."""
    wrapper_text = load_or_harvest_wrapper(spec)

    # Identify the stats tJava nodes by CODE signature, not fixed names, so the
    # golden job can be changed/renamed without silently breaking the splice.
    stats = find_stats_nodes(wrapper_text)

    # Auto-resolve generated names that clash with the scaffolding, then build.
    reserved = set(_UNIQUE_RE.findall(wrapper_text))
    spec = _resolve_name_collisions(spec, reserved)
    flow = _build_flow(spec, catalog)

    # Row labels must be unique across the whole job. The scaffolding's
    # context-load flow uses a low row name (e.g. row1) that would collide with
    # the generated data flow (which also starts at row1 and matches the user's
    # tMap expressions). Rename any colliding scaffolding rows out of the way.
    gen_rows = set(re.findall(r'connectorName="FLOW" label="(row\d+)"', "\n".join(flow["connections"])))
    wrap_rows = re.findall(r'connectorName="FLOW" label="(row\d+)"', wrapper_text)
    used = gen_rows | set(wrap_rows)
    n = 90
    for wr in wrap_rows:
        if wr in gen_rows:
            while f"row{n}" in used:
                n += 1
            new = f"row{n}"
            used.add(new)
            n += 1
            wrapper_text = wrapper_text.replace(f'label="{wr}"', f'label="{new}"')
            wrapper_text = wrapper_text.replace(
                f'name="UNIQUE_NAME" value="{wr}"', f'name="UNIQUE_NAME" value="{new}"'
            )
            print(f"  note: scaffolding row '{wr}' -> '{new}' (frees it for the data flow)")

    text = wrapper_text
    text = text.replace("__FLOW_NODES__", "\n".join(flow["nodes"]))
    text = text.replace("__FLOW_CONNECTIONS__", "\n".join(flow["connections"]))
    text = text.replace("__FLOW_SUBJOBS__", subjob_block(flow["head"]))
    # Bind tokens to the generated component names.
    text = text.replace("__FLOW_HEAD__", flow["head"])
    text = text.replace("__SOURCE__", flow["source"])
    text = text.replace("__TARGET__", flow["target"])

    # Declare any context.X referenced in component settings (e.g. SQLiteDBPath,
    # db_host) plus lkpRecordCount, so the job has a complete context block
    # backed by context.properties.
    text = _inject_context_params(text, [(n, t) for n, t in collect_context_names(spec)])
    text = _inject_context_params(text, [("lkpRecordCount", "id_Integer")])
    # Runtime knobs (threads/commitEvery/batchSize/rowLimit/logLevel) as context
    # vars with their generation-time defaults — overridable at run time.
    text = _inject_context_params(text, runtime_context_params(spec))

    # Stats are split, house-style (nodes found by signature, see find_stats_nodes):
    #  - begin: initialise the running totals (incl. LKP_TOTAL).
    #  - accumulator (per-record): the ONLY per-job code — read this job's actual
    #    source/lookup/target NB_LINE into the totals + per-output counts.
    #  - end (End_Stats): the COMMON standard summary (status, reject, duration).
    text = _append_tjava_code(text, stats["begin"], 'globalMap.put("LKP_TOTAL", 0);')
    text = _replace_tjava_code(
        text,
        stats["accumulator"],
        build_accumulator_code(flow["source"], flow.get("lookups", []), flow["targets"]),
    )

    end_code = END_STATS_STANDARD

    # Watermark (incremental) delta: read the last watermark in the begin step,
    # persist the new one at the end. Declare its context vars.
    wm = spec.get("watermark") if str(spec.get("delta_type", "")).lower() == "watermark" else None
    if wm:
        ctx = [
            (wm.get("param", "lastWatermark"), "id_String"),
            (wm.get("new_param", "newWatermark"), "id_String"),
        ]
        for cname in re.findall(r"context\.(\w+)", wm.get("file", "")):
            ctx.append((cname, "id_String"))
        text = _inject_context_params(text, ctx)
        text = _append_tjava_code(text, stats["begin"], build_watermark_read_code(wm))
        end_code = end_code + "\n" + build_watermark_write_code(wm)

    text = _replace_tjava_code(text, stats["end"], end_code)

    # Activate the SUCCESS_FLOW joblet AND its trigger from End_Stats (the
    # harvested wrapper ships BOTH the node and its connection deactivated). Opt
    # out per job with "success_flow": false.
    if spec.get("success_flow", True):
        text = _activate_node(text, "SUCCESS_FLOW_1")
        text = _enable_joblet_trigger(text, "SUCCESS_FLOW_1", stats["end"])

    # Activate the ERROR_TRACING joblet (a self-contained startable subjob —
    # START=true, no incoming trigger — that runs at job start to set up error
    # logging). Just flip its node on. Opt out with "error_tracing": false.
    if spec.get("error_tracing", True):
        text = _activate_node(text, "ERROR_TRACING_1")

    # Optional: push the staged output to S3 (aws s3 cp), fired from End_Stats so
    # it runs only on success. IAM-role creds by default; bucket/prefix/region
    # are context vars (runtime-overridable).
    if spec.get("s3"):
        s3_node, s3_conn, s3_ctx = build_s3_upload(spec, catalog, stats["end"])
        text = _inject_context_params(text, s3_ctx)
        text = _insert_before(text, "  <connection ", s3_node + "\n")
        text = _insert_before(text, "  <subjob>", s3_conn + "\n")

    # Reconciliation gate: fail the job (non-zero exit) when rejects exceed the
    # threshold — gives Autosys/TAC a trustworthy success/failure signal.
    if spec.get("reconcile", {}).get("enabled"):
        rc_node, rc_conn, rc_ctx = build_reconcile_gate(spec, catalog, stats["end"])
        text = _inject_context_params(text, rc_ctx)
        text = _insert_before(text, "  <connection ", rc_node + "\n")
        text = _insert_before(text, "  <subjob>", rc_conn + "\n")

    # A spliced tMap uses xsi:type="TalendMapper:MapperData". BOTH the xsi and
    # TalendMapper namespaces must be declared on the root, or Talend cannot
    # resolve the mapper data and silently discards every mapping/join.
    root_end = text.find(">")
    root = text[:root_end]
    inject = ""
    if "xmlns:xsi=" not in root:
        inject += ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
    if "xmlns:TalendMapper=" not in root:
        inject += ' xmlns:TalendMapper="http://www.talend.org/mapper"'
    if inject:
        text = text.replace("<talendfile:ProcessType ", f"<talendfile:ProcessType{inject} ", 1)

    # Tidy the whole canvas: reposition EVERY node (wrapper + flow) into a
    # compact 3-lane grid so the job reads cleanly in Studio.
    text = _relayout_wrapped(text, flow, stats)

    text = _set_job_multithread(text, spec)
    default_dir = spec.get("default_file_dir", DEFAULT_FILE_DIR)
    return text.replace("__COMP_DEFAULT_FILE_DIR__", default_dir)


# Project linkage for .properties, auto-detected from a real workspace job so
# generated jobs are fully editable (author link + product version). Falls back
# to the values shipped with this install.
_PROJECT_META = None


def detect_project_meta(process_dir):
    """Read the project's author href and product version from any existing
    job .properties so generated jobs link to the same project."""
    global _PROJECT_META
    if _PROJECT_META is not None:
        return _PROJECT_META
    meta = {
        "author_href": "../../talend.project#_dkwmMmCdEfGJDabyoQwnfg",
        "product_fullname": "Qlik Talend Cloud Enterprise Edition",
        "product_version": "8.0.1.20260521_1039-patch",
    }
    process_dir = Path(process_dir)
    if process_dir.exists():
        for path in process_dir.rglob("*.properties"):
            if "_backup" in path.parts:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            a = re.search(r'<author href="([^"]*talend\.project#[^"]+)"', text)
            v = re.search(r'key="created_product_version" value="([^"]+)"', text)
            f = re.search(r'key="created_product_fullname" value="([^"]+)"', text)
            if a:
                meta["author_href"] = a.group(1)
                if v:
                    meta["product_version"] = v.group(1)
                if f:
                    meta["product_fullname"] = f.group(1)
                break
    _PROJECT_META = meta
    return meta


def build_properties(spec, id_factory, project_meta=None):
    job_name = spec["job_name"]
    version = spec.get("version", "0.1")
    meta = project_meta or {
        "author_href": "../../talend.project#_dkwmMmCdEfGJDabyoQwnfg",
        "product_fullname": "Qlik Talend Cloud Enterprise Edition",
        "product_version": "8.0.1.20260521_1039-patch",
    }
    now = spec.get("timestamp", "2026-06-28T00:00:00.000-0400")

    prop_xmi = id_factory.new("prop_xmi")
    prop_id = id_factory.new("prop_id")
    item_xmi = id_factory.new("item_xmi")
    state_xmi = id_factory.new("state_xmi")
    ap_ids = [id_factory.new(f"ap{i}") for i in range(7)]
    item_key = hashlib.sha256(f"{job_name}|{version}".encode()).hexdigest()
    path = spec.get("repository_path", "")
    full = meta["product_fullname"]
    pver = meta["product_version"]

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<xmi:XMI xmi:version="2.0" xmlns:xmi="http://www.omg.org/XMI" xmlns:TalendProperties="http://www.talend.org/properties">
  <TalendProperties:Property xmi:id="{prop_xmi}" id="{prop_id}" label="{job_name}" version="{version}" statusCode="" item="{item_xmi}" displayName="{job_name}">
    <author href="{meta["author_href"]}"/>
    <additionalProperties xmi:id="{ap_ids[0]}" key="created_product_fullname" value="{full}"/>
    <additionalProperties xmi:id="{ap_ids[1]}" key="created_product_version" value="{pver}"/>
    <additionalProperties xmi:id="{ap_ids[2]}" key="created_date" value="{now}"/>
    <additionalProperties xmi:id="{ap_ids[3]}" key="modified_product_fullname" value="{full}"/>
    <additionalProperties xmi:id="{ap_ids[4]}" key="modified_product_version" value="{pver}"/>
    <additionalProperties xmi:id="{ap_ids[5]}" key="modified_date" value="{now}"/>
    <additionalProperties xmi:id="{ap_ids[6]}" key="item_key" value="{item_key}"/>
  </TalendProperties:Property>
  <TalendProperties:ItemState xmi:id="{state_xmi}" path="{path}"/>
  <TalendProperties:ProcessItem xmi:id="{item_xmi}" property="{prop_xmi}" state="{state_xmi}">
    <process href="{job_name}_{version}.item#/"/>
  </TalendProperties:ProcessItem>
</xmi:XMI>
'''


def generate_job(spec, catalog, output_dir, existing_ids=None):
    """Generate one job's .item and .properties; return the two paths."""
    job_name = spec["job_name"]
    version = spec.get("version", "0.1")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    id_factory = IdFactory(f"{job_name}|{version}", taken=existing_ids)

    item_text = build_item(spec, catalog)
    structural = validate_item_structure(item_text)
    if structural:
        raise ValueError(f"generated .item failed structural checks for {job_name}: " + "; ".join(structural))
    project_meta = detect_project_meta(spec.get("workspace_process_dir", _WORKSPACE_PROCESS))
    prop_text = build_properties(spec, id_factory, project_meta)

    item_path = output_dir / f"{job_name}_{version}.item"
    prop_path = output_dir / f"{job_name}_{version}.properties"
    item_path.write_text(item_text, encoding="utf-8")
    prop_path.write_text(prop_text, encoding="utf-8")

    # Run wrappers for Autosys/TAC: env-overridable JVM + --context_param surface.
    run_dir = output_dir / "run"
    run_dir.mkdir(exist_ok=True)
    sh, bat = build_run_scripts(spec)
    (run_dir / f"run_{job_name}.sh").write_text(sh, encoding="utf-8", newline="\n")
    (run_dir / f"run_{job_name}.bat").write_text(bat, encoding="utf-8", newline="\r\n")

    return item_path, prop_path


def load_catalog(catalog_path):
    return json.loads(Path(catalog_path).read_text(encoding="utf-8"))
