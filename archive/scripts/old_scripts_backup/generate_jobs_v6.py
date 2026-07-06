

import csv
import hashlib
import re
from datetime import datetime
from pathlib import Path

import pandas as pd


# ============================================================
# 1. Folder Setup
# ============================================================

BASE = Path("C:/TalendFramework")

TABLE_CONFIG = BASE / "metadata/table_config.csv"
COLUMN_MAPPING = BASE / "metadata/column_mapping.csv"
COMPONENT_MAPPING = BASE / "metadata/component_mapping.csv"

TEMPLATE_DIR = BASE / "templates"

OUTPUT = BASE / "generated"
OUTPUT.mkdir(exist_ok=True)

ID_REGISTRY_FILE = OUTPUT / "id_registry.csv"

EXISTING_TALEND_JOBS_DIR = Path(
    r"C:\TOS_DI-V8.0.120250226\Talend-Studio-20250226_1030-V8.0.1\workspace\TalendCloud-908685576\TALENDCLOUD\process"
)

DEFAULT_TMAP_COMPONENT = "tMap_1"


# ============================================================
# 2. Small Utility Functions
# ============================================================

def clean(value, default=""):
    """
    Converts blank CSV values into clean text.
    """
    if pd.isna(value):
        return default
    return str(value).strip()


def is_yes(value):
    """
    Converts Y/YES/TRUE/1 into True.
    """
    return clean(value).upper() in ["Y", "YES", "TRUE", "1"]


def xml_escape(value):
    """
    Makes text safe for Talend XML.
    """
    value = clean(value)

    return (
        value.replace("&", "&amp;")
             .replace('"', "&quot;")
             .replace("<", "&lt;")
             .replace(">", "&gt;")
             .replace("\n", "&#xD;&#xA;")
    )


def xml_sql(sql):
    """
    Talend stores SQL as quoted XML text.
    """
    return "&quot;" + xml_escape(sql) + "&quot;"


def build_file_expr(context_name, file_name):
    """
    Builds Talend file path expression.

    Example:
        context.inDir+"/employee.csv"
        context.outDir+"/employee_out.csv"
    """
    return f'{context_name}+&quot;/{xml_escape(file_name)}&quot;'


# ============================================================
# 3. Template Selection
# ============================================================

def get_template_files(row):
    """
    Picks the correct Talend template based on table_config.csv.

    Example:
        template_name = V_DBFullLoad
        version       = 0.1

    Template files:
        C:/TalendFramework/templates/V_DBFullLoad_0.1.item
        C:/TalendFramework/templates/V_DBFullLoad_0.1.properties
    """

    template_name = clean(row.get("template_name", ""))

    if not template_name:
        raise Exception(
            "template_name is required in table_config.csv. "
            "Example: V_DBFullLoad or V_DBDeltaLoad"
        )

    version = clean(row.get("version", "0.1"), "0.1")

    template_item = TEMPLATE_DIR / f"{template_name}_{version}.item"
    template_prop = TEMPLATE_DIR / f"{template_name}_{version}.properties"

    if not template_item.exists():
        raise Exception(f"Template .item not found: {template_item}")

    if not template_prop.exists():
        raise Exception(f"Template .properties not found: {template_prop}")

    return template_name, template_item, template_prop


def get_template_label(prop_text, fallback_template_name):
    """
    Reads original template label from .properties.

    Example:
        label="V_DBFullLoad"

    If not found, use template_name.
    """
    label_match = re.search(r'label="([^"]+)"', prop_text)

    if label_match:
        return label_match.group(1)

    return fallback_template_name


# ============================================================
# 4. Talend ID Handling
# ============================================================

def extract_talend_ids(text):
    """
    Extracts Talend internal IDs.

    Talend IDs usually start with underscore.
    """
    ids = set()

    patterns = [
        r'xmi:id="([^"]+)"',
        r'id="([^"]+)"',
        r'property="([^"]+)"',
        r'state="([^"]+)"',
        r'item="([^"]+)"',
        r'process="([^"]+)"',
    ]

    for pattern in patterns:
        ids.update(re.findall(pattern, text))

    return {i for i in ids if i.startswith("_")}


def scan_existing_talend_ids(scan_dir):
    """
    Scans existing Talend workspace to avoid duplicate IDs.
    """
    existing_ids = set()

    if not scan_dir.exists():
        print(f"WARNING: Existing Talend folder not found: {scan_dir}")
        return existing_ids

    for file_path in scan_dir.rglob("*"):
        if file_path.suffix.lower() in [".item", ".properties"]:
            try:
                text = file_path.read_text(encoding="utf-8", errors="ignore")
                existing_ids.update(extract_talend_ids(text))
            except Exception as error:
                print(f"WARNING: Could not read {file_path}: {error}")

    print(f"Scanned existing Talend IDs: {len(existing_ids)}")
    return existing_ids


def load_id_registry():
    """
    Loads generated ID registry.

    This helps regenerate the same job with the same IDs.
    """
    registry = {}

    if not ID_REGISTRY_FILE.exists():
        return registry

    with ID_REGISTRY_FILE.open("r", newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)

        for row in reader:
            key = (
                row["job_name"],
                row["version"],
                row["template_id"]
            )
            registry[key] = row["generated_id"]

    return registry


def save_id_registry(registry):
    """
    Saves generated ID registry.
    """
    with ID_REGISTRY_FILE.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=["job_name", "version", "template_id", "generated_id"]
        )
        writer.writeheader()

        for (job_name, version, template_id), generated_id in sorted(registry.items()):
            writer.writerow({
                "job_name": job_name,
                "version": version,
                "template_id": template_id,
                "generated_id": generated_id
            })


def deterministic_id(job_name, version, template_id, salt=0):
    """
    Generates Talend-like stable ID.

    Format:
        _ + 32 hex characters
    """
    seed = f"{job_name}|{version}|{template_id}|{salt}"
    return "_" + hashlib.md5(seed.encode("utf-8")).hexdigest()


def get_or_create_id(job_name, version, template_id, registry, existing_ids, generated_ids):
    """
    Gets existing generated ID or creates a new safe one.
    """
    key = (job_name, version, template_id)

    if key in registry:
        generated_id = registry[key]
        generated_ids.add(generated_id)
        return generated_id

    salt = 0

    while True:
        candidate = deterministic_id(job_name, version, template_id, salt)

        if candidate not in existing_ids and candidate not in generated_ids:
            registry[key] = candidate
            generated_ids.add(candidate)
            return candidate

        salt += 1


def replace_all_template_ids(item_text, prop_text, job_name, version, registry, existing_ids, generated_ids):
    """
    Replaces template IDs with generated unique IDs.

    This is required so Talend Studio recognizes every generated job as unique.
    """
    combined = item_text + "\n" + prop_text
    template_ids = sorted(extract_talend_ids(combined))

    id_map = {}

    for template_id in template_ids:
        id_map[template_id] = get_or_create_id(
            job_name,
            version,
            template_id,
            registry,
            existing_ids,
            generated_ids
        )

    for old_id, new_id in id_map.items():
        item_text = item_text.replace(old_id, new_id)
        prop_text = prop_text.replace(old_id, new_id)

    return item_text, prop_text


# ============================================================
# 5. Component Detection
# ============================================================

def find_template_components(item_text):
    """
    Finds Talend components from .item file.

    Example result:
        componentName=tFileInputDelimited
        UNIQUE_NAME=tFileInputDelimited_1
    """
    components = []
    node_pattern = r'<node\b[^>]*componentName="([^"]+)"[^>]*>.*?</node>'

    for match in re.finditer(node_pattern, item_text, flags=re.DOTALL):
        component_name = match.group(1)
        node_text = match.group(0)

        unique_match = re.search(
            r'<elementParameter[^>]*name="UNIQUE_NAME" value="([^"]+)"',
            node_text
        )

        if unique_match:
            components.append({
                "componentName": component_name,
                "uniqueName": unique_match.group(1)
            })

    return components


def detect_source_components(item_text, source_type):
    """
    Auto-detects source components for simple FULL jobs.
    """
    result = []

    for comp in find_template_components(item_text):
        cname = comp["componentName"].lower()

        if source_type == "FILE" and "fileinput" in cname:
            result.append(comp["uniqueName"])

        elif source_type == "DB" and "input" in cname and "fileinput" not in cname:
            result.append(comp["uniqueName"])

    return result


def detect_target_components(item_text, target_type):
    """
    Auto-detects target components for simple FULL jobs.
    """
    result = []

    for comp in find_template_components(item_text):
        cname = comp["componentName"].lower()

        if target_type == "FILE" and "fileoutput" in cname:
            result.append(comp["uniqueName"])

        elif target_type == "DB" and "output" in cname and "fileoutput" not in cname:
            result.append(comp["uniqueName"])

    return result


# ============================================================
# 6. Query and Schema Building
# ============================================================

def build_source_query(source_name, cols):
    """
    Builds AUTO SQL query.

    Example:
        SELECT
            EMP_ID,
            FIRST_NAME
        FROM EMPLOYEE
    """
    db_cols = (
        cols.sort_values("column_order")["db_column_name"]
        .astype(str)
        .str.strip()
        .tolist()
    )

    return "SELECT\n    " + ",\n    ".join(db_cols) + f"\nFROM {source_name}"


def build_column_xml(row, use_target=False):

    if use_target:
        column_name = clean(row.get("target_column", row["column_name"]))
        db_column_name = clean(row.get("target_db_column", column_name))

        talend_type = clean(
            row.get(
                "target_talend_type",
                row.get("talend_type", "id_String")
            )
        )

    else:
        column_name = clean(row["column_name"])
        db_column_name = clean(row.get("db_column_name", column_name))

        talend_type = clean(
            row.get(
                "source_talend_type",
                row.get("talend_type", "id_String")
            )
        )

    return (
        f'<column comment="{xml_escape(row.get("comment", ""))}" '
        f'default="{xml_escape(row.get("default_value", ""))}" '
        f'key="{clean(row.get("key_flag", "false")).lower()}" '
        f'length="{clean(row.get("length", "255"))}" '
        f'name="{xml_escape(column_name)}" '
        f'nullable="{clean(row.get("nullable", "true")).lower()}" '
        f'originalDbColumnName="{xml_escape(db_column_name)}" '
        f'pattern="{xml_escape(row.get("date_pattern", ""))}" '
        f'precision="{clean(row.get("precision", "0"))}" '
        f'sourceType="{xml_escape(row.get("db_type", "VARCHAR"))}" '
        f'type="{xml_escape(row.get("talend_type", "id_String"))}" '
        f'usefulColumn="true">\n'
        f'  <additionalField key="Comment" value="{xml_escape(row.get("comment", ""))}"/>\n'
        f'  <additionalField key="DbColumnName" value="{xml_escape(db_column_name)}"/>\n'
        f'  <additionalField key="DBTYPE" value="{xml_escape(row.get("db_type", "VARCHAR"))}"/>\n'
        f'</column>'
    )


def build_mapper_entry(row, direction):

    if direction == "input":

        talend_type = clean(
            row.get(
                "source_talend_type",
                row.get("talend_type", "id_String")
            )
        )

        return (
            f'<mapperTableEntries '
            f'name="{xml_escape(row["column_name"])}" '
            f'type="{xml_escape(talend_type)}" '
            f'nullable="{clean(row.get("nullable", "true")).lower()}"/>'
        )

    target_column = clean(row.get("target_column", row["column_name"]))
    transform_expr = clean(row.get("transform_expr", f"row1.{clean(row['column_name'])}"))

    return (
        f'<mapperTableEntries name="{xml_escape(target_column)}" '
        f'expression="{xml_escape(transform_expr)}" '
        f'type="{xml_escape(row.get("talend_type", "id_String"))}" '
        f'nullable="{clean(row.get("nullable", "true")).lower()}"/>'
    )


def get_main_source_cols(job_cols):
    """
    For FULL jobs: all columns.
    For DELTA jobs: excludes lookup/audit-only columns from main source.
    """
    if "delta_role" not in job_cols.columns:
        return job_cols

    return job_cols[
        ~job_cols["delta_role"].astype(str).str.upper().str.strip().isin(["LOOKUP", "AUDIT"])
    ]


def get_lookup_cols(job_cols):
    """
    Gets lookup columns for DELTA jobs.
    """
    if "lookup_flag" not in job_cols.columns:
        return job_cols.iloc[0:0]

    lookup_cols = job_cols[
        job_cols["lookup_flag"].astype(str).str.upper().str.strip().isin(["Y", "YES", "TRUE"])
    ]

    key_cols = job_cols[
        job_cols["key_flag"].astype(str).str.upper().str.strip().isin(["Y", "YES", "TRUE"])
    ]

    return pd.concat([key_cols, lookup_cols]).drop_duplicates(subset=["column_name"])


def get_target_cols(job_cols):
    """
    Target excludes lookup-only columns.
    """
    if "delta_role" not in job_cols.columns:
        return job_cols

    return job_cols[
        job_cols["delta_role"].astype(str).str.upper().str.strip() != "LOOKUP"
    ]


# ============================================================
# 7. XML Replacement Helpers
# ============================================================

def replace_component_param(item_text, component_name, param_name, new_value):
    """
    Replaces one parameter in one Talend component.
    """
    node_pattern = r'(<node\b[^>]*>.*?</node>)'

    def update_node(match):
        node = match.group(1)

        if f'name="UNIQUE_NAME" value="{component_name}"' not in node:
            return node

        param_pattern = rf'(<elementParameter[^>]*name="{param_name}" value=")(.*?)("[^>]*/>)'

        updated, count = re.subn(
            param_pattern,
            rf'\1{new_value}\3',
            node,
            count=1,
            flags=re.DOTALL
        )

        if count == 0:
            print(f"INFO: {param_name} not found in {component_name}")

        return updated

    return re.sub(node_pattern, update_node, item_text, flags=re.DOTALL)


def replace_node_metadata(item_text, component_name, metadata_xml):
    """
    Replaces schema inside one Talend component.
    """
    node_pattern = r'(<node\b[^>]*>.*?</node>)'

    def update_node(match):
        node = match.group(1)

        if f'name="UNIQUE_NAME" value="{component_name}"' not in node:
            return node

        updated, count = re.subn(
            r'(<metadata\b[^>]*>)(.*?)(</metadata>)',
            rf'\1\n{metadata_xml}\n\3',
            node,
            count=1,
            flags=re.DOTALL
        )

        if count == 0:
            print(f"WARNING: metadata not found in {component_name}")

        return updated

    return re.sub(node_pattern, update_node, item_text, flags=re.DOTALL)


def build_input_table_xml(flow_name, entries, lookup=False):
    """
    Builds tMap input table.
    """
    return f"""
  <inputTables sizeState="INTERMEDIATE" name="{xml_escape(flow_name)}" matchingMode="UNIQUE_MATCH" lookupMode="LOAD_ONCE">
    {entries}
  </inputTables>
"""


def replace_tmap_node(item_text, input_tables_xml, output_entries):
    """
    Replaces tMap nodeData with dynamic input/output mappings.
    """
    mapper_xml = f"""
<nodeData xsi:type="TalendMapper:MapperData">
  <uiProperties shellMaximized="true"/>
  <varTables sizeState="INTERMEDIATE" name="Var"/>
  <outputTables sizeState="INTERMEDIATE" name="Out">
    {output_entries}
  </outputTables>
  {input_tables_xml}
</nodeData>
"""

    pattern = (
        r'(<node componentName="tMap"[^>]*>.*?'
        r'<metadata[^>]*name="Out"[^>]*>.*?</metadata>\s*)'
        r'<nodeData xsi:type="TalendMapper:MapperData">.*?</nodeData>'
    )

    updated, count = re.subn(
        pattern,
        rf'\1{mapper_xml}',
        item_text,
        count=1,
        flags=re.DOTALL
    )

    if count == 0:
        print("WARNING: tMap nodeData section not replaced")

    return updated


# ============================================================
# 8. Source and Target Component Updates
# ============================================================

def apply_source_component(item_text, component, component_type, source_name, query_text, schema_xml):

    ctype = clean(component_type).upper()

    if ctype in ["DB_INPUT", "DB_LOOKUP"]:

        item_text = replace_component_param(
            item_text,
            component,
            "QUERY",
            xml_sql(query_text)
        )

        item_text = replace_component_param(
            item_text,
            component,
            "TABLE",
            f"&quot;{xml_escape(source_name)}&quot;"
        )

    elif ctype in ["FILE_INPUT", "FILE_LOOKUP"]:

        if "tFileList_1_CURRENT_FILEPATH" in item_text:
            print(f"INFO: Keeping template file path for {component}")

        else:
            item_text = replace_component_param(
                item_text,
                component,
                "FILENAME",
                build_file_expr("context.inDir", source_name)
            )

    item_text = replace_node_metadata(
        item_text,
        component,
        schema_xml
    )

    return item_text


def apply_target_component(item_text, component, component_type, target_name, schema_xml, output_file=""):
    ctype = clean(component_type).upper()

    if ctype == "DB_OUTPUT":
        item_text = replace_component_param(
            item_text,
            component,
            "TABLE",
            f"&quot;{xml_escape(target_name)}&quot;"
        )

    elif ctype in ["FILE_OUTPUT", "FILE_REJECT"]:
        final_file_name = clean(output_file)

        # If output_file is blank, use target as file name only when target looks like a file
        if not final_file_name and clean(target_name).lower().endswith(".csv"):
            final_file_name = clean(target_name)

        if final_file_name:
            item_text = replace_component_param(
                item_text,
                component,
                "FILENAME",
                build_file_expr("context.outDir", final_file_name)
            )
        else:
            print(f"INFO: Keeping template output filename for {component}")

    item_text = replace_node_metadata(item_text, component, schema_xml)
    return item_text


# ============================================================
# 9. Load Metadata Files
# ============================================================

table_df = pd.read_csv(TABLE_CONFIG)
mapping_df = pd.read_csv(COLUMN_MAPPING)

if COMPONENT_MAPPING.exists():
    component_df = pd.read_csv(COMPONENT_MAPPING)
else:
    component_df = pd.DataFrame()

existing_ids = scan_existing_talend_ids(EXISTING_TALEND_JOBS_DIR)
id_registry = load_id_registry()
generated_ids_this_run = set()


# ============================================================
# 10. Main Generation Loop
# ============================================================

for _, row in table_df.iterrows():

    job_name = clean(row["job_name"])
    version = clean(row["version"], "0.1")
    source_name = clean(row["source"])
    target_name = clean(row["target"])
    load_type = clean(row["load_type"]).upper()
    source_type = clean(row.get("source_type", "DB")).upper()
    target_type = clean(row.get("target_type", "DB")).upper()
    # Optional output filename for file targets
    output_file = clean(row.get("output_file", ""))

    template_name, template_item, template_prop = get_template_files(row)

    job_cols = mapping_df[
        (mapping_df["job_name"].astype(str).str.strip() == job_name) &
        (mapping_df["active_flag"].astype(str).str.upper().str.strip() == "Y")
    ].sort_values("column_order")

    if job_cols.empty:
        raise Exception(f"No active column mapping found for job_name={job_name}")

    print("-" * 80)
    print(f"Generating Job : {job_name}")
    print(f"Template       : {template_name}")
    print(f"Load Type      : {load_type}")
    print(f"Source         : {source_name}")
    print(f"Target         : {target_name}")

    item_text = template_item.read_text(encoding="utf-8")
    prop_text = template_prop.read_text(encoding="utf-8")

    template_label = get_template_label(prop_text, template_name)

    item_text, prop_text = replace_all_template_ids(
        item_text,
        prop_text,
        job_name,
        version,
        id_registry,
        existing_ids,
        generated_ids_this_run
    )

    main_cols = get_main_source_cols(job_cols)
    lookup_cols = get_lookup_cols(job_cols)
    target_cols = get_target_cols(job_cols)

    source_schema_xml = "\n".join(build_column_xml(r, False) for _, r in main_cols.iterrows())
    lookup_schema_xml = "\n".join(build_column_xml(r, False) for _, r in lookup_cols.iterrows())
    target_schema_xml = "\n".join(build_column_xml(r, True) for _, r in target_cols.iterrows())

    output_entries = "\n    ".join(build_mapper_entry(r, "output") for _, r in target_cols.iterrows())

    job_component_df = component_df[
        (component_df.get("job_name", "").astype(str).str.strip() == job_name) &
        (component_df.get("active_flag", "").astype(str).str.upper().str.strip() == "Y")
    ] if not component_df.empty else pd.DataFrame()
    
    print("Component mapping rows found:", len(job_component_df))

if not job_component_df.empty:
    print(job_component_df[["component_name", "component_type", "schema_role"]])

    input_tables_xml = ""

    # --------------------------------------------------------
    # Simple job: no component_mapping.csv rows
    # --------------------------------------------------------
    if job_component_df.empty:

        source_components = detect_source_components(item_text, source_type)
        target_components = detect_target_components(item_text, target_type)

        if not source_components:
            raise Exception(f"No source components detected for job={job_name}")

        if not target_components:
            raise Exception(f"No target components detected for job={job_name}")

        query_mode = clean(row.get("query_generation_mode", "AUTO")).upper()

        if source_type == "DB":
            if query_mode == "CUSTOM":
                source_query = clean(row.get("source_query", ""))
            else:
                source_query = build_source_query(source_name, main_cols)

            for comp in source_components:
                item_text = apply_source_component(
                    item_text,
                    comp,
                    "DB_INPUT",
                    source_name,
                    source_query,
                    source_schema_xml
                )

        else:
            for comp in source_components:
                item_text = apply_source_component(
                    item_text,
                    comp,
                    "FILE_INPUT",
                    source_name,
                    "",
                    source_schema_xml
                )

        for comp in target_components:
            target_component_type = "DB_OUTPUT" if target_type == "DB" else "FILE_OUTPUT"

            item_text = apply_target_component(
                item_text,
                comp,
                target_component_type,
                target_name,
                target_schema_xml,
                output_file
            )

        input_entries = "\n    ".join(build_mapper_entry(r, "input") for _, r in main_cols.iterrows())
        input_tables_xml = build_input_table_xml("row1", input_entries)

    # --------------------------------------------------------
    # Advanced job: uses component_mapping.csv
    # --------------------------------------------------------
    else:

        for _, comp_row in job_component_df.iterrows():

            comp_name = clean(comp_row["component_name"])
            comp_type = clean(comp_row["component_type"]).upper()
            schema_role = clean(comp_row.get("schema_role", "")).upper()
            flow_name = clean(comp_row.get("flow_name", ""))

            comp_source = clean(comp_row.get("source_name", source_name))
            comp_target = clean(comp_row.get("target_name", target_name))
            query_mode = clean(comp_row.get("query_mode", "AUTO")).upper()
            query_text = clean(comp_row.get("query_text", ""))

            if schema_role == "SOURCE":
                cols_for_schema = main_cols
                schema_xml = source_schema_xml

                if query_mode == "AUTO" and comp_type in ["DB_INPUT", "DB_LOOKUP"]:
                    query_text = build_source_query(comp_source, main_cols)

                if not flow_name:
                    flow_name = "row1"

            elif schema_role == "LOOKUP":
                cols_for_schema = lookup_cols
                schema_xml = lookup_schema_xml

                if query_mode == "AUTO" and comp_type in ["DB_INPUT", "DB_LOOKUP"]:
                    query_text = build_source_query(comp_source, lookup_cols)

                if not flow_name:
                    flow_name = "row2"

            else:
                cols_for_schema = target_cols
                schema_xml = target_schema_xml

            if comp_type in ["DB_INPUT", "DB_LOOKUP", "FILE_INPUT", "FILE_LOOKUP"]:

                item_text = apply_source_component(
                    item_text,
                    comp_name,
                    comp_type,
                    comp_source,
                    query_text,
                    schema_xml
                )

                entries = "\n    ".join(
                    build_mapper_entry(r, "input")
                    for _, r in cols_for_schema.iterrows()
                )

                input_tables_xml += build_input_table_xml(
                    flow_name,
                    entries,
                    lookup=(schema_role == "LOOKUP")
                )

            elif comp_type in ["DB_OUTPUT", "FILE_OUTPUT", "FILE_REJECT"]:

    item_text = apply_target_component(
        item_text,
        comp_name,
        comp_type,
        comp_target,
        schema_xml,
        output_file
    )

    item_text = replace_node_metadata(item_text, DEFAULT_TMAP_COMPONENT, target_schema_xml)

    item_text = replace_tmap_node(
        item_text,
        input_tables_xml,
        output_entries
    )

    item_text = item_text.replace(template_label, job_name)

    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S.000-0400")

    prop_text = prop_text.replace(f'label="{template_label}"', f'label="{job_name}"')
    prop_text = prop_text.replace(f'displayName="{template_label}"', f'displayName="{job_name}"')
    prop_text = prop_text.replace('version="0.1"', f'version="{version}"')

    prop_text = re.sub(
        r'href="[^"]+\.item#/"',
        f'href="{job_name}_{version}.item#/"',
        prop_text
    )

    prop_text = re.sub(
        r'key="modified_date" value="[^"]+"',
        f'key="modified_date" value="{now}"',
        prop_text
    )

    prop_text = re.sub(
        r'key="created_date" value="[^"]+"',
        f'key="created_date" value="{now}"',
        prop_text
    )

    out_item = OUTPUT / f"{job_name}_{version}.item"
    out_prop = OUTPUT / f"{job_name}_{version}.properties"

    out_item.write_text(item_text, encoding="utf-8")
    out_prop.write_text(prop_text, encoding="utf-8")

    print(f"Generated: {out_item.name}")
    print(f"Generated: {out_prop.name}")


save_id_registry(id_registry)

print("-" * 80)
print("Done. All Talend jobs generated successfully.")
print(f"ID registry saved at: {ID_REGISTRY_FILE}")