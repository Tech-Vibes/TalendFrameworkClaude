"""
Talend Metadata-Driven Job Generator
====================================

Simple explanation:
This script creates Talend jobs automatically from metadata.

It reads:
1. table_config.csv
   - What job to generate
   - Source name
   - Target name
   - Source type: DB or FILE
   - Target type: DB or FILE

2. column_mapping.csv
   - Columns
   - Datatypes
   - Target columns
   - tMap expressions

3. Talend template files
   - V_FullLoad_0.1.item
   - V_FullLoad_0.1.properties

Important:
- You do NOT need to define source_component or target_component.
- Script auto-detects source and target components from template.
"""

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

TEMPLATE_ITEM = BASE / "templates/V_FullLoad_0.1.item"
TEMPLATE_PROP = BASE / "templates/V_FullLoad_0.1.properties"

OUTPUT = BASE / "generated"
OUTPUT.mkdir(exist_ok=True)

ID_REGISTRY_FILE = OUTPUT / "id_registry.csv"

EXISTING_TALEND_JOBS_DIR = Path(
    r"C:\TOS_DI-V8.0.120250226\Talend-Studio-20250226_1030-V8.0.1\workspace\TalendCloud-908685576\TALENDCLOUD\process"
)


# ============================================================
# 2. Default tMap Name
# ============================================================

DEFAULT_TMAP_COMPONENT = "tMap_1"


# ============================================================
# 3. Basic Helpers
# ============================================================

def clean(value, default=""):
    if pd.isna(value):
        return default
    return str(value).strip()


def xml_escape(value):
    value = clean(value)
    return (
        value.replace("&", "&amp;")
             .replace('"', "&quot;")
             .replace("<", "&lt;")
             .replace(">", "&gt;")
             .replace("\n", "&#xD;&#xA;")
    )


def xml_sql(sql):
    return "&quot;" + xml_escape(sql) + "&quot;"


def build_file_expr(context_name, file_name):
    return f'{context_name}+&quot;/{xml_escape(file_name)}&quot;'


def build_source_query(source_table, job_cols):
    cols = (
        job_cols.sort_values("column_order")["db_column_name"]
        .astype(str)
        .str.strip()
        .tolist()
    )
    return "SELECT\n    " + ",\n    ".join(cols) + f"\nFROM {source_table}"


# ============================================================
# 4. Auto-Detect Talend Components
# ============================================================

def find_template_components(item_text):
    """
    Finds all Talend nodes from the template.

    Returns list like:
        [
          {"componentName": "tFileInputDelimited", "uniqueName": "tFileInputDelimited_1"},
          {"componentName": "tMap", "uniqueName": "tMap_1"}
        ]
    """

    components = []

    node_pattern = r'<node\b[^>]*componentName="([^"]+)"[^>]*>.*?</node>'

    for node_match in re.finditer(node_pattern, item_text, flags=re.DOTALL):
        component_name = node_match.group(1)
        node_text = node_match.group(0)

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
    Auto-detect source components.

    DB source examples:
        tDBInput
        tOracleInput
        tMysqlInput
        tMSSqlInput
        tSnowflakeInput

    FILE source examples:
        tFileInputDelimited
    """

    components = find_template_components(item_text)
    detected = []

    for comp in components:
        cname = comp["componentName"].lower()
        uname = comp["uniqueName"]

        if source_type == "FILE":
            if "fileinput" in cname:
                detected.append(uname)

        elif source_type == "DB":
            if "input" in cname and "fileinput" not in cname and "map" not in cname:
                detected.append(uname)

    return detected


def detect_target_components(item_text, target_type):
    """
    Auto-detect target components.

    DB target examples:
        tDBOutput
        tOracleOutput
        tMysqlOutput
        tSnowflakeOutput

    FILE target examples:
        tFileOutputDelimited
    """

    components = find_template_components(item_text)
    detected = []

    for comp in components:
        cname = comp["componentName"].lower()
        uname = comp["uniqueName"]

        if target_type == "FILE":
            if "fileoutput" in cname:
                detected.append(uname)

        elif target_type == "DB":
            if "output" in cname and "fileoutput" not in cname and "map" not in cname:
                detected.append(uname)

    return detected


def detect_file_delete_components(item_text):
    components = find_template_components(item_text)
    return [
        comp["uniqueName"]
        for comp in components
        if comp["componentName"].lower() == "tfiledelete"
    ]


# ============================================================
# 5. Talend ID Handling
# ============================================================

def extract_talend_ids(text):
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
    existing_ids = set()

    if not scan_dir.exists():
        print(f"WARNING: Existing Talend jobs directory not found: {scan_dir}")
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
    with ID_REGISTRY_FILE.open("w", newline="", encoding="utf-8") as file:
        fieldnames = ["job_name", "version", "template_id", "generated_id"]
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()

        for (job_name, version, template_id), generated_id in sorted(registry.items()):
            writer.writerow({
                "job_name": job_name,
                "version": version,
                "template_id": template_id,
                "generated_id": generated_id
            })


def deterministic_id(job_name, version, template_id, salt=0):
    seed = f"{job_name}|{version}|{template_id}|{salt}"
    return "_" + hashlib.md5(seed.encode("utf-8")).hexdigest()


def get_or_create_id(job_name, version, template_id, registry, existing_ids, generated_ids):
    key = (job_name, version, template_id)

    if key in registry:
        registered_id = registry[key]

        if registered_id in generated_ids:
            raise Exception(f"Duplicate generated ID in current run: {registered_id}")

        generated_ids.add(registered_id)
        return registered_id

    salt = 0

    while True:
        candidate_id = deterministic_id(job_name, version, template_id, salt)

        if candidate_id not in existing_ids and candidate_id not in generated_ids:
            registry[key] = candidate_id
            generated_ids.add(candidate_id)
            return candidate_id

        salt += 1


def replace_all_template_ids(item_text, prop_text, job_name, version, registry, existing_ids, generated_ids):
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
# 6. Schema XML
# ============================================================

def build_column_xml(row, use_target=False):
    if use_target:
        column_name = clean(row.get("target_column", row["column_name"]))
        db_column_name = clean(row.get("target_db_column", column_name))
    else:
        column_name = clean(row["column_name"])
        db_column_name = clean(row.get("db_column_name", column_name))

    key_flag = clean(row.get("key_flag", "false"), "false").lower()
    talend_type = clean(row.get("talend_type", "id_String"), "id_String")
    db_type = clean(row.get("db_type", "VARCHAR"), "VARCHAR")
    nullable = clean(row.get("nullable", "true"), "true").lower()
    date_pattern = clean(row.get("date_pattern", ""))
    length = clean(row.get("length", "255"), "255")
    precision = clean(row.get("precision", "0"), "0")
    default_value = clean(row.get("default_value", ""))
    comment = clean(row.get("comment", ""))

    return (
        f'<column comment="{xml_escape(comment)}" '
        f'default="{xml_escape(default_value)}" '
        f'key="{key_flag}" '
        f'length="{length}" '
        f'name="{xml_escape(column_name)}" '
        f'nullable="{nullable}" '
        f'originalDbColumnName="{xml_escape(db_column_name)}" '
        f'pattern="{xml_escape(date_pattern)}" '
        f'precision="{precision}" '
        f'sourceType="{xml_escape(db_type)}" '
        f'type="{xml_escape(talend_type)}" '
        f'usefulColumn="true">\n'
        f'  <additionalField key="Comment" value="{xml_escape(comment)}"/>\n'
        f'  <additionalField key="DbColumnName" value="{xml_escape(db_column_name)}"/>\n'
        f'  <additionalField key="DBTYPE" value="{xml_escape(db_type)}"/>\n'
        f'</column>'
    )


# ============================================================
# 7. tMap XML
# ============================================================

def build_mapper_entry(row, direction):
    if direction == "input":
        name = clean(row["column_name"])
        talend_type = clean(row.get("talend_type", "id_String"), "id_String")
        nullable = clean(row.get("nullable", "true"), "true").lower()

        return (
            f'<mapperTableEntries name="{xml_escape(name)}" '
            f'type="{xml_escape(talend_type)}" '
            f'nullable="{nullable}"/>'
        )

    target_column = clean(row.get("target_column", row["column_name"]))
    talend_type = clean(row.get("talend_type", "id_String"), "id_String")
    nullable = clean(row.get("nullable", "true"), "true").lower()
    transform_expr = clean(row.get("transform_expr", f"row3.{clean(row['column_name'])}"))

    return (
        f'<mapperTableEntries name="{xml_escape(target_column)}" '
        f'expression="{xml_escape(transform_expr)}" '
        f'type="{xml_escape(talend_type)}" '
        f'nullable="{nullable}"/>'
    )


# ============================================================
# 8. XML Replacement Helpers
# ============================================================

def replace_component_param(item_text, component_unique_name, param_name, new_value):
    node_pattern = r'(<node\b[^>]*>.*?</node>)'

    def update_node(match):
        node = match.group(1)

        if f'name="UNIQUE_NAME" value="{component_unique_name}"' not in node:
            return node

        param_pattern = rf'(<elementParameter[^>]*name="{param_name}" value=")(.*?)("[^>]*/>)'

        updated_node, count = re.subn(
            param_pattern,
            rf'\1{new_value}\3',
            node,
            count=1,
            flags=re.DOTALL
        )

        if count == 0:
            print(f"INFO: {param_name} not found in {component_unique_name}")

        return updated_node

    return re.sub(node_pattern, update_node, item_text, flags=re.DOTALL)


def replace_node_metadata(item_text, component_unique_name, new_metadata_xml):
    node_pattern = r'(<node\b[^>]*>.*?</node>)'

    def update_node(match):
        node = match.group(1)

        if f'name="UNIQUE_NAME" value="{component_unique_name}"' not in node:
            return node

        metadata_pattern = r'(<metadata\b[^>]*>)(.*?)(</metadata>)'

        updated_node, count = re.subn(
            metadata_pattern,
            rf'\1\n{new_metadata_xml}\n\3',
            node,
            count=1,
            flags=re.DOTALL
        )

        if count == 0:
            print(f"WARNING: metadata not found in {component_unique_name}")

        return updated_node

    return re.sub(node_pattern, update_node, item_text, flags=re.DOTALL)


def replace_tmap_node(item_text, input_entries, output_entries):
    mapper_xml = f"""
<nodeData xsi:type="TalendMapper:MapperData">
  <uiProperties shellMaximized="true"/>
  <varTables sizeState="INTERMEDIATE" name="Var"/>
  <outputTables sizeState="INTERMEDIATE" name="Out">
    {output_entries}
  </outputTables>
  <inputTables sizeState="INTERMEDIATE" name="row3" matchingMode="UNIQUE_MATCH" lookupMode="LOAD_ONCE">
    {input_entries}
  </inputTables>
</nodeData>
"""

    pattern = (
        r'(<node componentName="tMap"[^>]*>.*?'
        r'<metadata[^>]*name="Out"[^>]*>.*?</metadata>\s*)'
        r'<nodeData xsi:type="TalendMapper:MapperData">.*?</nodeData>'
    )

    new_text, count = re.subn(
        pattern,
        rf'\1{mapper_xml}',
        item_text,
        count=1,
        flags=re.DOTALL
    )

    if count == 0:
        print("WARNING: Could not replace tMap nodeData")

    return new_text


# ============================================================
# 9. Apply Source / Target Rules
# ============================================================

def apply_source_settings(item_text, source_type, source_components, source_value, source_sql):
    for component in source_components:

        if source_type == "DB":
            item_text = replace_component_param(item_text, component, "QUERY", source_sql)
            item_text = replace_component_param(
                item_text,
                component,
                "TABLE",
                f"&quot;{xml_escape(source_value)}&quot;"
            )

        elif source_type == "FILE":
            item_text = replace_component_param(
                item_text,
                component,
                "FILENAME",
                build_file_expr("context.inDir", source_value)
            )

        else:
            raise Exception(f"Unsupported source_type: {source_type}")

    return item_text


def apply_target_settings(item_text, target_type, target_components, target_value):
    for component in target_components:

        if target_type == "DB":
            item_text = replace_component_param(
                item_text,
                component,
                "TABLE",
                f"&quot;{xml_escape(target_value)}&quot;"
            )

        elif target_type == "FILE":
            item_text = replace_component_param(
                item_text,
                component,
                "FILENAME",
                build_file_expr("context.outDir", target_value)
            )

        else:
            raise Exception(f"Unsupported target_type: {target_type}")

    return item_text


# ============================================================
# 10. Load Metadata
# ============================================================

table_df = pd.read_csv(TABLE_CONFIG)
mapping_df = pd.read_csv(COLUMN_MAPPING)

existing_ids = scan_existing_talend_ids(EXISTING_TALEND_JOBS_DIR)
id_registry = load_id_registry()
generated_ids_this_run = set()


# ============================================================
# 11. Main Process
# ============================================================

for _, row in table_df.iterrows():

    job_name = clean(row["job_name"])
    version = clean(row["version"], "0.1")
    source_value = clean(row["source"])
    target_value = clean(row["target"])
    load_type = clean(row["load_type"]).lower()

    source_type = clean(row.get("source_type", "DB")).upper()
    target_type = clean(row.get("target_type", "DB")).upper()

    if load_type != "full":
        raise Exception(f"Unsupported load_type: {load_type}")

    job_cols = mapping_df[
        (mapping_df["job_name"].astype(str).str.strip() == job_name) &
        (mapping_df["active_flag"].astype(str).str.upper().str.strip() == "Y")
    ].sort_values("column_order")

    if job_cols.empty:
        raise Exception(f"No active column mapping found for job_name={job_name}")

    item_text = TEMPLATE_ITEM.read_text(encoding="utf-8")
    prop_text = TEMPLATE_PROP.read_text(encoding="utf-8")

    source_components = detect_source_components(item_text, source_type)
    target_components = detect_target_components(item_text, target_type)
    file_delete_components = detect_file_delete_components(item_text)

    if not source_components:
        raise Exception(f"No source components detected for source_type={source_type} in job={job_name}")

    if not target_components:
        raise Exception(f"No target components detected for target_type={target_type} in job={job_name}")

    query_mode = clean(row.get("query_generation_mode", "AUTO")).upper()

    if source_type == "DB":
        if query_mode == "AUTO":
            source_query = build_source_query(source_value, job_cols)
        elif query_mode == "CUSTOM":
            source_query = clean(row.get("source_query", ""))
            if source_query == "":
                raise Exception(f"source_query is required for CUSTOM job_name={job_name}")
        else:
            raise Exception(f"Invalid query_generation_mode={query_mode} for job_name={job_name}")
    else:
        source_query = ""

    print("-" * 80)
    print(f"Processing Job      : {job_name}")
    print(f"Source Type         : {source_type}")
    print(f"Target Type         : {target_type}")
    print(f"Source Components   : {source_components}")
    print(f"Target Components   : {target_components}")
    print(f"Delete Components   : {file_delete_components}")

    item_text, prop_text = replace_all_template_ids(
        item_text,
        prop_text,
        job_name,
        version,
        id_registry,
        existing_ids,
        generated_ids_this_run
    )

    source_columns_xml = "\n".join(
        build_column_xml(r, use_target=False)
        for _, r in job_cols.iterrows()
    )

    target_columns_xml = "\n".join(
        build_column_xml(r, use_target=True)
        for _, r in job_cols.iterrows()
    )

    tmap_input_entries = "\n    ".join(
        build_mapper_entry(r, "input")
        for _, r in job_cols.iterrows()
    )

    tmap_output_entries = "\n    ".join(
        build_mapper_entry(r, "output")
        for _, r in job_cols.iterrows()
    )

    source_sql = xml_sql(source_query) if source_query else ""

    item_text = apply_source_settings(
        item_text,
        source_type,
        source_components,
        source_value,
        source_sql
    )

    item_text = apply_target_settings(
        item_text,
        target_type,
        target_components,
        target_value
    )

    for component in file_delete_components:
        item_text = replace_component_param(
            item_text,
            component,
            "FILENAME",
            build_file_expr("context.outDir", target_value)
        )

    for component in source_components:
        item_text = replace_node_metadata(item_text, component, source_columns_xml)

    item_text = replace_node_metadata(item_text, DEFAULT_TMAP_COMPONENT, target_columns_xml)

    for component in target_components:
        item_text = replace_node_metadata(item_text, component, target_columns_xml)

    item_text = replace_tmap_node(
        item_text,
        tmap_input_entries,
        tmap_output_entries
    )

    item_text = item_text.replace("V_FullLoad", job_name)

    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S.000-0400")

    prop_text = prop_text.replace('label="V_FullLoad"', f'label="{job_name}"')
    prop_text = prop_text.replace('displayName="V_FullLoad"', f'displayName="{job_name}"')
    prop_text = prop_text.replace('version="0.1"', f'version="{version}"')
    prop_text = prop_text.replace(
        'href="V_FullLoad_0.1.item#/"',
        f'href="{job_name}_{version}.item#/"'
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

    print(f"Generated .item       : {out_item.name}")
    print(f"Generated .properties : {out_prop.name}")


save_id_registry(id_registry)

print("-" * 80)
print("Done. All Talend jobs generated successfully.")
print(f"ID registry saved at: {ID_REGISTRY_FILE}")