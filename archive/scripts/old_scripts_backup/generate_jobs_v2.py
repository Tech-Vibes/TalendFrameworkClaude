"""
Talend Metadata-Driven Job Generator

This script generates Talend .item and .properties files using:
    1. table_config.csv
    2. column_mapping.csv
    3. Talend template .item/.properties files

Major features:
    - AUTO source query generation from column_mapping.csv
    - CUSTOM source query from table_config.csv
    - Dynamic source schema
    - Dynamic target schema
    - Dynamic tMap expressions
    - Dynamic output CSV file name using target table
    - Stable deterministic Talend IDs
    - Existing Talend repository ID scanning
    - ID registry to avoid duplicate IDs over time
"""

import hashlib
import pandas as pd
from pathlib import Path
from datetime import datetime
import re
import csv


# ============================================================
# 1. Framework Paths
# ============================================================

BASE = Path("C:/TalendFramework")

TABLE_CONFIG = BASE / "metadata/table_config.csv"
COLUMN_MAPPING = BASE / "metadata/column_mapping.csv"

TEMPLATE_ITEM = BASE / "templates/V_FullLoad_0.1.item"
TEMPLATE_PROP = BASE / "templates/V_FullLoad_0.1.properties"

OUTPUT = BASE / "generated"
OUTPUT.mkdir(exist_ok=True)

ID_REGISTRY_FILE = BASE / "generated/id_registry.csv"

# Your existing Talend jobs directory for ID scanning
EXISTING_TALEND_JOBS_DIR = Path(
    r"C:\TOS_DI-V8.0.120250226\Talend-Studio-20250226_1030-V8.0.1\workspace\TalendCloud-908685576\TALENDCLOUD\process"
)


# ============================================================
# 2. Template Component Names
# ============================================================

INPUT_COMPONENTS = ["tDBInput_1", "tDBInput_3"]

TARGET_COMPONENTS = [
    "tDBOutput_1",
    "tFileOutputDelimited_1"
]

FILE_COMPONENTS = [
    "tFileOutputDelimited_1",
    "tFileDelete_1"
]


# ============================================================
# 3. Basic Utility Functions
# ============================================================

def clean(v, default=""):
    if pd.isna(v):
        return default
    return str(v).strip()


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


def build_source_query(source_table, job_cols):
    cols = (
        job_cols.sort_values("column_order")["db_column_name"]
        .astype(str)
        .str.strip()
        .tolist()
    )

    return "SELECT\n    " + ",\n    ".join(cols) + f"\nFROM {source_table}"


def build_output_file_expr(target_table):
    return f'context.outDir+&quot;/{xml_escape(target_table)}.csv&quot;'


# ============================================================
# 4. Existing ID Scan + Registry
# ============================================================

def extract_talend_ids(text):
    """
    Extract only real Talend internal IDs from XML attributes.
    This prevents replacing job names like V_FullLoad.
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

    # Keep only Talend-style IDs that start with underscore
    return {i for i in ids if i.startswith("_")}


def scan_existing_talend_ids(scan_dir):
    """
    Scan existing Talend repository folder to collect already-used IDs.
    This prevents generated jobs from accidentally reusing IDs already
    present in existing Talend jobs.
    """
    existing_ids = set()

    if not scan_dir.exists():
        print(f"WARNING: Existing Talend jobs directory not found: {scan_dir}")
        return existing_ids

    for file_path in scan_dir.rglob("*"):
        if file_path.suffix.lower() in [".item", ".properties"]:
            try:
                text = file_path.read_text(encoding="utf-8", errors="ignore")
                existing_ids.update(extract_talend_ids(text))
            except Exception as e:
                print(f"WARNING: Could not read {file_path}: {e}")

    print(f"Scanned existing Talend IDs: {len(existing_ids)}")
    return existing_ids


def load_id_registry():
    """
    Load previously generated IDs.
    This keeps regeneration stable.
    """
    registry = {}

    if not ID_REGISTRY_FILE.exists():
        return registry

    with ID_REGISTRY_FILE.open("r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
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
    Save generated ID mapping.
    """
    with ID_REGISTRY_FILE.open("w", newline="", encoding="utf-8") as f:
        fieldnames = ["job_name", "version", "template_id", "generated_id"]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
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
    Generate stable deterministic Talend ID.

    Seed includes:
        job_name + version + original template ID + optional salt

    Salt is only used if collision is detected.
    """
    seed = f"{job_name}|{version}|{template_id}|{salt}"
    return "_" + hashlib.md5(seed.encode("utf-8")).hexdigest()


def get_or_create_id(job_name, version, template_id, registry, existing_ids, generated_ids):
    """
    Get stable ID from registry, or generate a new one.

    Collision protection checks:
        1. Existing Talend repository IDs
        2. IDs generated during current run
    """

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
    """
    Replace IDs in both .item and .properties files.

    Important:
        Same old template ID gets same new generated ID in both files.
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
# 5. Schema XML Generation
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
# 6. tMap XML Generation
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
# 7. XML Replacement Helpers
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
# 8. Load Metadata and Existing IDs
# ============================================================

table_df = pd.read_csv(TABLE_CONFIG)
mapping_df = pd.read_csv(COLUMN_MAPPING)

existing_ids = scan_existing_talend_ids(EXISTING_TALEND_JOBS_DIR)
id_registry = load_id_registry()
generated_ids_this_run = set()


# ============================================================
# 9. Main Generation Loop
# ============================================================

for _, row in table_df.iterrows():

    job_name = clean(row["job_name"])
    version = clean(row["version"], "0.1")
    source_table = clean(row["source"])
    target_table = clean(row["target"])
    load_type = clean(row["load_type"]).lower()

    if load_type == "full":
        template_item = TEMPLATE_ITEM
        template_prop = TEMPLATE_PROP
    else:
        raise Exception(f"Unsupported load_type: {load_type}")

    job_cols = mapping_df[
        (mapping_df["job_name"].astype(str).str.strip() == job_name) &
        (mapping_df["active_flag"].astype(str).str.upper().str.strip() == "Y")
    ].sort_values("column_order")

    if job_cols.empty:
        raise Exception(f"No active column mapping found for job_name={job_name}")

    query_mode = clean(row.get("query_generation_mode", "AUTO")).upper()

    if query_mode == "AUTO":
        source_query = build_source_query(source_table, job_cols)

    elif query_mode == "CUSTOM":
        source_query = clean(row.get("source_query", ""))

        if source_query == "":
            raise Exception(f"source_query is required for CUSTOM job_name={job_name}")

    else:
        raise Exception(f"Invalid query_generation_mode={query_mode} for job_name={job_name}")

    print(f"Processing Job : {job_name}")
    print(f"Query Mode     : {query_mode}")
    print(f"Target File    : {target_table}.csv")
    print(f"Source Query   : {source_query}")

    item_text = template_item.read_text(encoding="utf-8")
    prop_text = template_prop.read_text(encoding="utf-8")

    # Replace IDs safely before other replacements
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

    source_sql = xml_sql(source_query)
    output_file_expr = build_output_file_expr(target_table)

    for input_component in INPUT_COMPONENTS:
        item_text = replace_component_param(item_text, input_component, "QUERY", source_sql)
        item_text = replace_component_param(
            item_text,
            input_component,
            "TABLE",
            f"&quot;{xml_escape(source_table)}&quot;"
        )

    item_text = replace_component_param(
        item_text,
        "tDBOutput_1",
        "TABLE",
        f"&quot;{xml_escape(target_table)}&quot;"
    )

    for file_component in FILE_COMPONENTS:
        item_text = replace_component_param(
            item_text,
            file_component,
            "FILENAME",
            output_file_expr
        )

    for input_component in INPUT_COMPONENTS:
        item_text = replace_node_metadata(
            item_text,
            input_component,
            source_columns_xml
        )

    item_text = replace_node_metadata(
        item_text,
        "tMap_1",
        target_columns_xml
    )

    for target_component in TARGET_COMPONENTS:
        item_text = replace_node_metadata(
            item_text,
            target_component,
            target_columns_xml
        )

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

    print(f"Generated: {out_item.name}")
    print(f"Generated: {out_prop.name}")
    print("-" * 60)


save_id_registry(id_registry)

print("Done. All Talend jobs generated successfully.")
print(f"ID registry saved at: {ID_REGISTRY_FILE}")