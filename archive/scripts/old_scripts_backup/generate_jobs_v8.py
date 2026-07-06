"""
Talend Metadata-Driven Job Generator
====================================

Purpose
-------
Generate Talend .item and .properties files from metadata.

This script is designed for enterprise-style Talend migration/framework work,
where many Talend jobs are created from a small set of templates.

Metadata Files
--------------
1. table_config.csv
   One row per Talend job.
   Controls job name, template, default source, default target, load type,
   source type, target type, and optional SQL.

2. component_mapping.csv
   One or more rows per Talend job.
   Controls exactly which Talend component receives source schema, target schema,
   lookup schema, file name, table name, or SQL.

   Best practice:
   - Use component_mapping.csv for production jobs.
   - Auto-detection is only a fallback for very simple templates.

3. column_mapping.csv
   One row per column.
   Controls source column, target column, Talend datatype, DB datatype,
   date pattern, length, precision, and tMap expression if a tMap exists.

Important Design Rules
----------------------
- table_config.csv = job-level defaults.
- component_mapping.csv = component-level control.
- column_mapping.csv = schema/column control.

- If source_name or target_name is blank in component_mapping.csv,
  the script uses source/target from table_config.csv.

- If both table_config and component_mapping have blank source/target,
  the template filename/table value is kept as-is.

- If your template directly connects source -> target without tMap,
  transform_expr is not used by Talend. Source and target datatypes should match.

- If your template has tMap, transform_expr can convert source strings into
  target datatypes such as Integer, BigDecimal, Date, etc.
"""

import csv
import hashlib
import re
from datetime import datetime
from pathlib import Path

import pandas as pd


# ============================================================
# 1. Framework Folder Setup
# ============================================================

BASE = Path("C:/TalendFramework")

METADATA_DIR = BASE / "metadata"
TEMPLATE_DIR = BASE / "templates"
OUTPUT_DIR = BASE / "generated"

TABLE_CONFIG = METADATA_DIR / "table_config.csv"
COLUMN_MAPPING = METADATA_DIR / "column_mapping.csv"
COMPONENT_MAPPING = METADATA_DIR / "component_mapping.csv"

OUTPUT_DIR.mkdir(exist_ok=True)

ID_REGISTRY_FILE = OUTPUT_DIR / "id_registry.csv"

# Existing Talend workspace process folder.
# Used only to scan existing Talend IDs and avoid duplicate generated IDs.
EXISTING_TALEND_JOBS_DIR = Path(
    r"C:\TOS_DI-V8.0.120250226\Talend-Studio-20250226_1030-V8.0.1\workspace\TalendCloud-908685576\TALENDCLOUD\process"
)

DEFAULT_TMAP_COMPONENT = "tMap_1"


# ============================================================
# 2. Small Helper Functions
# ============================================================

def clean(value, default=""):
    """Return a clean string for CSV values."""
    if value is None:
        return default
    try:
        if pd.isna(value):
            return default
    except TypeError:
        pass
    return str(value).strip()


def first_non_blank(*values):
    """Return the first non-blank value from a list."""
    for value in values:
        cleaned_value = clean(value)
        if cleaned_value:
            return cleaned_value
    return ""


def xml_escape(value):
    """Escape text so it is safe inside Talend XML attributes."""
    value = clean(value)
    return (
        value.replace("&", "&amp;")
             .replace('"', "&quot;")
             .replace("<", "&lt;")
             .replace(">", "&gt;")
             .replace("\n", "&#xD;&#xA;")
    )


def xml_sql(sql):
    """Talend stores SQL values surrounded by XML escaped double-quotes."""
    return "&quot;" + xml_escape(sql) + "&quot;"


def build_file_expr(context_name, file_name):
    """
    Build Talend Java expression for a file path.

    Example output in generated XML:
        context.inDir+&quot;/test_data_01.csv&quot;
    """
    return f'{context_name}+&quot;/{xml_escape(file_name)}&quot;'


def normalize_date_pattern(value):
    """
    Normalize Talend date pattern for schema XML.

    Talend generated Java needs quoted patterns:
        ParserUtils.parseTo_Date(temp, "yyyy-MM-dd")

    CSV can contain:
        yyyy-MM-dd
        "yyyy-MM-dd"

    This function stores it as:
        &quot;yyyy-MM-dd&quot;
    """
    value = clean(value)
    if not value:
        return ""

    value = value.strip().strip('"').strip("'")
    if not value:
        return ""

    return f"&quot;{xml_escape(value)}&quot;"


def read_csv(path, required=True):
    """Read a metadata CSV safely as strings."""
    if not path.exists():
        if required:
            raise FileNotFoundError(f"Required metadata file not found: {path}")
        return pd.DataFrame()

    return pd.read_csv(path, dtype=str, keep_default_na=False)


# ============================================================
# 3. Template Selection
# ============================================================

def get_template_files(config_row):
    """Locate template .item and .properties files using table_config.csv."""
    template_name = clean(config_row.get("template_name"))
    if not template_name:
        raise ValueError("template_name is required in table_config.csv")

    version = clean(config_row.get("version"), "0.1")

    template_item = TEMPLATE_DIR / f"{template_name}_{version}.item"
    template_prop = TEMPLATE_DIR / f"{template_name}_{version}.properties"

    if not template_item.exists():
        raise FileNotFoundError(f"Template .item not found: {template_item}")

    if not template_prop.exists():
        raise FileNotFoundError(f"Template .properties not found: {template_prop}")

    return template_name, template_item, template_prop


def get_template_label(properties_text, fallback_template_name):
    """Read the original Talend job label from the template .properties file."""
    label_match = re.search(r'label="([^"]+)"', properties_text)
    return label_match.group(1) if label_match else fallback_template_name


# ============================================================
# 4. Talend ID Handling
# ============================================================

def extract_talend_ids(text):
    """Extract Talend internal IDs from .item/.properties XML."""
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

    return {id_value for id_value in ids if id_value.startswith("_")}


def scan_existing_talend_ids(scan_dir):
    """Scan existing Talend process folder for IDs that should not be reused."""
    existing_ids = set()

    if not scan_dir.exists():
        print(f"WARNING: Existing Talend jobs folder not found: {scan_dir}")
        return existing_ids

    for file_path in scan_dir.rglob("*"):
        if file_path.suffix.lower() in {".item", ".properties"}:
            try:
                text = file_path.read_text(encoding="utf-8", errors="ignore")
                existing_ids.update(extract_talend_ids(text))
            except Exception as error:
                print(f"WARNING: Could not read {file_path}: {error}")

    print(f"Scanned existing Talend IDs: {len(existing_ids)}")
    return existing_ids


def load_id_registry():
    """Load previous generated ID mapping for stable regeneration."""
    registry = {}

    if not ID_REGISTRY_FILE.exists():
        return registry

    with ID_REGISTRY_FILE.open("r", newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        for row in reader:
            key = (row["job_name"], row["version"], row["template_id"])
            registry[key] = row["generated_id"]

    return registry


def save_id_registry(registry):
    """Persist generated ID mapping."""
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
                "generated_id": generated_id,
            })


def deterministic_id(job_name, version, template_id, salt=0):
    """Create a stable Talend-like ID. This is not for security."""
    seed = f"{job_name}|{version}|{template_id}|{salt}"
    return "_" + hashlib.md5(seed.encode("utf-8")).hexdigest()


def get_or_create_id(job_name, version, template_id, registry, existing_ids, generated_ids):
    """Return a stable unique ID for a template ID."""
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
    """Replace every template ID in .item/.properties with a generated unique ID."""
    combined_text = item_text + "\n" + prop_text
    template_ids = sorted(extract_talend_ids(combined_text))

    id_map = {}
    for template_id in template_ids:
        id_map[template_id] = get_or_create_id(
            job_name,
            version,
            template_id,
            registry,
            existing_ids,
            generated_ids,
        )

    for old_id, new_id in id_map.items():
        item_text = item_text.replace(old_id, new_id)
        prop_text = prop_text.replace(old_id, new_id)

    return item_text, prop_text


# ============================================================
# 5. Component Discovery and XML Node Helpers
# ============================================================

def find_template_components(item_text):
    """Read component names and unique names from template .item XML."""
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
                "uniqueName": unique_match.group(1),
            })

    return components


def component_exists(item_text, unique_name):
    """Return True when a component unique name exists in the template."""
    return f'name="UNIQUE_NAME" value="{unique_name}"' in item_text


def detect_source_components(item_text, source_type):
    """Fallback auto-detection for simple templates."""
    source_type = clean(source_type).upper()
    result = []

    for comp in find_template_components(item_text):
        component_name = comp["componentName"].lower()

        if source_type == "FILE" and "fileinput" in component_name:
            result.append(comp["uniqueName"])
        elif source_type == "DB" and "input" in component_name and "fileinput" not in component_name:
            result.append(comp["uniqueName"])

    return result


def detect_target_components(item_text, target_type):
    """Fallback auto-detection for simple templates."""
    target_type = clean(target_type).upper()
    result = []

    for comp in find_template_components(item_text):
        component_name = comp["componentName"].lower()

        if target_type == "FILE" and "fileoutput" in component_name:
            result.append(comp["uniqueName"])
        elif target_type == "DB" and "output" in component_name and "fileoutput" not in component_name:
            result.append(comp["uniqueName"])

    return result


def replace_component_param(item_text, component_name, param_name, new_value):
    """Replace one elementParameter value in one Talend component node."""
    node_pattern = r'(<node\b[^>]*>.*?</node>)'

    def update_node(match):
        node = match.group(1)

        if f'name="UNIQUE_NAME" value="{component_name}"' not in node:
            return node

        param_pattern = rf'(<elementParameter[^>]*name="{param_name}" value=")(.*?)("[^>]*/>)'
        updated_node, count = re.subn(
            param_pattern,
            rf'\1{new_value}\3',
            node,
            count=1,
            flags=re.DOTALL,
        )

        if count == 0:
            print(f"INFO: {param_name} not found in {component_name}; keeping template value.")

        return updated_node

    return re.sub(node_pattern, update_node, item_text, flags=re.DOTALL)


def replace_node_metadata(item_text, component_name, metadata_xml):
    """Replace the first metadata block inside one Talend component node."""
    node_pattern = r'(<node\b[^>]*>.*?</node>)'

    def update_node(match):
        node = match.group(1)

        if f'name="UNIQUE_NAME" value="{component_name}"' not in node:
            return node

        updated_node, count = re.subn(
            r'(<metadata\b[^>]*>)(.*?)(</metadata>)',
            rf'\1\n{metadata_xml}\n\3',
            node,
            count=1,
            flags=re.DOTALL,
        )

        if count == 0:
            print(f"WARNING: metadata not found in {component_name}")

        return updated_node

    return re.sub(node_pattern, update_node, item_text, flags=re.DOTALL)


# ============================================================
# 6. Schema, SQL, and tMap XML Builders
# ============================================================

def build_source_query(source_name, columns_df):
    """Build a SELECT statement from column_mapping.csv."""
    db_columns = (
        columns_df.sort_values("column_order")["db_column_name"]
        .astype(str)
        .str.strip()
        .tolist()
    )

    if not source_name:
        raise ValueError("Cannot build AUTO query because source name is blank.")

    return "SELECT\n    " + ",\n    ".join(db_columns) + f"\nFROM {source_name}"


def get_source_talend_type(row):
    """Return the datatype used by source/input components."""
    return clean(row.get("source_talend_type", row.get("talend_type", "id_String")), "id_String")


def get_target_talend_type(row):
    """Return the datatype used by target/output components."""
    return clean(row.get("target_talend_type", row.get("talend_type", "id_String")), "id_String")


def build_column_xml(row, use_target=False):
    """Build one Talend schema column XML block."""
    if use_target:
        column_name = clean(row.get("target_column", row["column_name"]))
        db_column_name = clean(row.get("target_db_column", column_name))
        talend_type = get_target_talend_type(row)
    else:
        column_name = clean(row["column_name"])
        db_column_name = clean(row.get("db_column_name", column_name))
        talend_type = get_source_talend_type(row)

    return (
        f'<column comment="{xml_escape(row.get("comment", ""))}" '
        f'default="{xml_escape(row.get("default_value", ""))}" '
        f'key="{clean(row.get("key_flag", "false")).lower()}" '
        f'length="{clean(row.get("length", "255"))}" '
        f'name="{xml_escape(column_name)}" '
        f'nullable="{clean(row.get("nullable", "true")).lower()}" '
        f'originalDbColumnName="{xml_escape(db_column_name)}" '
        f'pattern="{normalize_date_pattern(row.get("date_pattern", ""))}" '
        f'precision="{clean(row.get("precision", "0"))}" '
        f'sourceType="{xml_escape(row.get("db_type", "VARCHAR"))}" '
        f'type="{xml_escape(talend_type)}" '
        f'usefulColumn="true">\n'
        f'  <additionalField key="Comment" value="{xml_escape(row.get("comment", ""))}"/>\n'
        f'  <additionalField key="DbColumnName" value="{xml_escape(db_column_name)}"/>\n'
        f'  <additionalField key="DBTYPE" value="{xml_escape(row.get("db_type", "VARCHAR"))}"/>\n'
        f'</column>'
    )


def build_mapper_entry(row, direction):
    """Build one tMap input or output entry."""
    if direction == "input":
        return (
            f'<mapperTableEntries '
            f'name="{xml_escape(row["column_name"])}" '
            f'type="{xml_escape(get_source_talend_type(row))}" '
            f'nullable="{clean(row.get("nullable", "true")).lower()}"/>'
        )

    target_column = clean(row.get("target_column", row["column_name"]))
    transform_expr = clean(row.get("transform_expr", f"row1.{clean(row['column_name'])}"))

    return (
        f'<mapperTableEntries '
        f'name="{xml_escape(target_column)}" '
        f'expression="{xml_escape(transform_expr)}" '
        f'type="{xml_escape(get_target_talend_type(row))}" '
        f'nullable="{clean(row.get("nullable", "true")).lower()}"/>'
    )


def build_input_table_xml(flow_name, entries, lookup=False):
    """Build one tMap input table block."""
    return f"""
  <inputTables sizeState="INTERMEDIATE" name="{xml_escape(flow_name)}" matchingMode="UNIQUE_MATCH" lookupMode="LOAD_ONCE">
    {entries}
  </inputTables>
"""


def replace_tmap_node(item_text, input_tables_xml, output_entries):
    """Replace tMap nodeData only when a tMap exists and can be replaced."""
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

    updated_text, count = re.subn(
        pattern,
        rf'\1{mapper_xml}',
        item_text,
        count=1,
        flags=re.DOTALL,
    )

    if count == 0:
        print("INFO: No replaceable tMap nodeData found; skipping tMap update.")

    return updated_text


def get_main_source_cols(job_cols):
    """Columns used by main source/input flow."""
    if "delta_role" not in job_cols.columns:
        return job_cols

    return job_cols[
        ~job_cols["delta_role"].astype(str).str.upper().str.strip().isin(["LOOKUP", "AUDIT"])
    ]


def get_lookup_cols(job_cols):
    """Columns used by lookup flows."""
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
    """Columns used by target/output flow."""
    if "delta_role" not in job_cols.columns:
        return job_cols

    return job_cols[
        job_cols["delta_role"].astype(str).str.upper().str.strip() != "LOOKUP"
    ]


# ============================================================
# 7. Component Update Logic
# ============================================================

def apply_source_component(item_text, component_name, component_type, source_name, query_text, schema_xml):
    """Apply schema and source parameters to source/lookup components."""
    component_type = clean(component_type).upper()

    if component_type in {"DB_INPUT", "DB_LOOKUP"}:
        if query_text:
            item_text = replace_component_param(item_text, component_name, "QUERY", xml_sql(query_text))
        if source_name:
            item_text = replace_component_param(
                item_text,
                component_name,
                "TABLE",
                f"&quot;{xml_escape(source_name)}&quot;",
            )

    elif component_type in {"FILE_INPUT", "FILE_LOOKUP"}:
        if source_name:
            item_text = replace_component_param(
                item_text,
                component_name,
                "FILENAME",
                build_file_expr("context.inDir", source_name),
            )
        else:
            print(f"INFO: Keeping template input filename for {component_name}")

    item_text = replace_node_metadata(item_text, component_name, schema_xml)
    return item_text


def apply_target_component(item_text, component_name, component_type, target_name, schema_xml, output_file=""):
    """Apply schema and target parameters to output/reject components."""
    component_type = clean(component_type).upper()

    if component_type == "DB_OUTPUT":
        if target_name:
            item_text = replace_component_param(
                item_text,
                component_name,
                "TABLE",
                f"&quot;{xml_escape(target_name)}&quot;",
            )
        else:
            print(f"INFO: Keeping template DB table for {component_name}")

    elif component_type in {"FILE_OUTPUT", "FILE_REJECT"}:
        final_file_name = first_non_blank(output_file, target_name)

        if final_file_name and final_file_name.lower().endswith((".csv", ".txt", ".dat", ".json", ".xml")):
            item_text = replace_component_param(
                item_text,
                component_name,
                "FILENAME",
                build_file_expr("context.outDir", final_file_name),
            )
        else:
            print(f"INFO: Keeping template output filename for {component_name}")

    item_text = replace_node_metadata(item_text, component_name, schema_xml)
    return item_text


# ============================================================
# 8. Validation and Warnings
# ============================================================

def warn_direct_flow_type_mismatch(job_name, item_text, job_cols):
    """Warn when there is no tMap but source and target types differ."""
    has_tmap = component_exists(item_text, DEFAULT_TMAP_COMPONENT)
    if has_tmap:
        return

    mismatches = []
    for _, col in job_cols.iterrows():
        src_type = get_source_talend_type(col)
        tgt_type = get_target_talend_type(col)
        if src_type != tgt_type:
            mismatches.append((clean(col["column_name"]), src_type, tgt_type))

    if mismatches:
        print(f"WARNING: Job {job_name} has no tMap, but source/target types differ.")
        print("         transform_expr will NOT run in direct source->target flows.")
        for col_name, src_type, tgt_type in mismatches[:10]:
            print(f"         {col_name}: {src_type} -> {tgt_type}")
        if len(mismatches) > 10:
            print(f"         ... {len(mismatches) - 10} more mismatch(es)")


def validate_component_mapping_columns(component_df):
    """Check expected component_mapping.csv columns when file exists."""
    if component_df.empty:
        return

    required = {"job_name", "component_name", "component_type", "schema_role", "active_flag"}
    missing = required - set(component_df.columns)

    if missing:
        raise ValueError(f"component_mapping.csv missing required column(s): {sorted(missing)}")


# ============================================================
# 9. Metadata Loading
# ============================================================

table_df = read_csv(TABLE_CONFIG, required=True)
mapping_df = read_csv(COLUMN_MAPPING, required=True)
component_df = read_csv(COMPONENT_MAPPING, required=False)

validate_component_mapping_columns(component_df)

existing_ids = scan_existing_talend_ids(EXISTING_TALEND_JOBS_DIR)
id_registry = load_id_registry()
generated_ids_this_run = set()


# ============================================================
# 10. Main Generation Process
# ============================================================

for _, config_row in table_df.iterrows():

    job_name = clean(config_row["job_name"])
    version = clean(config_row.get("version"), "0.1")
    source_name = clean(config_row.get("source"))
    target_name = clean(config_row.get("target"))
    source_type = clean(config_row.get("source_type"), "DB").upper()
    target_type = clean(config_row.get("target_type"), "DB").upper()
    query_mode = clean(config_row.get("query_generation_mode"), "AUTO").upper()
    output_file = clean(config_row.get("output_file"))

    template_name, template_item, template_prop = get_template_files(config_row)

    job_cols = mapping_df[
        (mapping_df["job_name"].astype(str).str.strip() == job_name) &
        (mapping_df["active_flag"].astype(str).str.upper().str.strip() == "Y")
    ].copy()

    if job_cols.empty:
        raise ValueError(f"No active column mapping found for job_name={job_name}")

    job_cols["column_order"] = pd.to_numeric(job_cols["column_order"], errors="coerce")
    job_cols = job_cols.sort_values("column_order")

    print("-" * 80)
    print(f"Generating Job : {job_name}")
    print(f"Template       : {template_name}")
    print(f"Source         : {source_name or '[template value]'}")
    print(f"Target         : {target_name or '[template value]'}")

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
        generated_ids_this_run,
    )

    warn_direct_flow_type_mismatch(job_name, item_text, job_cols)

    main_cols = get_main_source_cols(job_cols)
    lookup_cols = get_lookup_cols(job_cols)
    target_cols = get_target_cols(job_cols)

    source_schema_xml = "\n".join(build_column_xml(col, use_target=False) for _, col in main_cols.iterrows())
    lookup_schema_xml = "\n".join(build_column_xml(col, use_target=False) for _, col in lookup_cols.iterrows())
    target_schema_xml = "\n".join(build_column_xml(col, use_target=True) for _, col in target_cols.iterrows())

    output_entries = "\n    ".join(build_mapper_entry(col, "output") for _, col in target_cols.iterrows())

    if not component_df.empty:
        job_component_df = component_df[
            (component_df["job_name"].astype(str).str.strip() == job_name) &
            (component_df["active_flag"].astype(str).str.upper().str.strip() == "Y")
        ].copy()
    else:
        job_component_df = pd.DataFrame()

    print(f"Component rows : {len(job_component_df)}")

    input_tables_xml = ""

    # --------------------------------------------------------
    # Controlled path: component_mapping.csv exists for job
    # --------------------------------------------------------
    if not job_component_df.empty:

        print("Mode           : component_mapping.csv controlled path")

        for _, comp_row in job_component_df.iterrows():

            component_role = clean(comp_row.get("component_role")).upper()
            component_name = clean(comp_row["component_name"])
            component_type = clean(comp_row["component_type"]).upper()
            schema_role = clean(comp_row["schema_role"]).upper()
            flow_name = clean(comp_row.get("flow_name"))

            # Optional component-level overrides.
            comp_source_name = first_non_blank(comp_row.get("source_name"), source_name)
            comp_target_name = first_non_blank(comp_row.get("target_name"), target_name)
            comp_query_mode = clean(comp_row.get("query_mode"), query_mode).upper()
            comp_query_text = clean(comp_row.get("query_text"))

            print(
                f"Component      : {component_name} "
                f"role={component_role or '[blank]'} "
                f"type={component_type} "
                f"schema_role={schema_role}"
            )

            if schema_role == "SOURCE":
                cols_for_schema = main_cols
                schema_xml = source_schema_xml
                flow_name = flow_name or "row1"

                if comp_query_mode == "AUTO" and component_type in {"DB_INPUT", "DB_LOOKUP"}:
                    comp_query_text = build_source_query(comp_source_name, main_cols)

            elif schema_role == "LOOKUP":
                cols_for_schema = lookup_cols
                schema_xml = lookup_schema_xml
                flow_name = flow_name or "row2"

                if comp_query_mode == "AUTO" and component_type in {"DB_INPUT", "DB_LOOKUP"}:
                    comp_query_text = build_source_query(comp_source_name, lookup_cols)

            elif schema_role == "TARGET":
                cols_for_schema = target_cols
                schema_xml = target_schema_xml

            else:
                raise ValueError(
                    f"Invalid schema_role={schema_role} for component={component_name}, job={job_name}. "
                    "Use SOURCE, LOOKUP, or TARGET."
                )

            if component_type in {"DB_INPUT", "DB_LOOKUP", "FILE_INPUT", "FILE_LOOKUP"}:
                item_text = apply_source_component(
                    item_text,
                    component_name,
                    component_type,
                    comp_source_name,
                    comp_query_text,
                    schema_xml,
                )

                if component_exists(item_text, DEFAULT_TMAP_COMPONENT):
                    input_entries = "\n    ".join(
                        build_mapper_entry(col, "input") for _, col in cols_for_schema.iterrows()
                    )

                    input_tables_xml += build_input_table_xml(
                        flow_name,
                        input_entries,
                        lookup=(schema_role == "LOOKUP"),
                    )

            elif component_type in {"DB_OUTPUT", "FILE_OUTPUT", "FILE_REJECT"}:
                item_text = apply_target_component(
                    item_text,
                    component_name,
                    component_type,
                    comp_target_name,
                    schema_xml,
                    output_file,
                )

            else:
                raise ValueError(
                    f"Invalid component_type={component_type} for component={component_name}, job={job_name}"
                )

    # --------------------------------------------------------
    # Fallback path: simple auto-detection
    # --------------------------------------------------------
    else:

        print("Mode           : auto-detect fallback path")
        print("WARNING        : Use component_mapping.csv for production templates.")

        source_components = detect_source_components(item_text, source_type)
        target_components = detect_target_components(item_text, target_type)

        if not source_components:
            raise ValueError(f"No source components detected for job={job_name}")

        if not target_components:
            raise ValueError(f"No target components detected for job={job_name}")

        print(f"Source comps   : {source_components}")
        print(f"Target comps   : {target_components}")

        source_query = ""

        if source_type == "DB":
            if query_mode == "CUSTOM":
                source_query = clean(config_row.get("source_query"))
                if not source_query:
                    raise ValueError(f"source_query is required for CUSTOM job={job_name}")
            else:
                source_query = build_source_query(source_name, main_cols)

            for component_name in source_components:
                item_text = apply_source_component(
                    item_text,
                    component_name,
                    "DB_INPUT",
                    source_name,
                    source_query,
                    source_schema_xml,
                )

        elif source_type == "FILE":
            for component_name in source_components:
                item_text = apply_source_component(
                    item_text,
                    component_name,
                    "FILE_INPUT",
                    source_name,
                    "",
                    source_schema_xml,
                )

        else:
            raise ValueError(f"Unsupported source_type={source_type} for job={job_name}")

        for component_name in target_components:
            target_component_type = "DB_OUTPUT" if target_type == "DB" else "FILE_OUTPUT"
            item_text = apply_target_component(
                item_text,
                component_name,
                target_component_type,
                target_name,
                target_schema_xml,
                output_file,
            )

        if component_exists(item_text, DEFAULT_TMAP_COMPONENT):
            input_entries = "\n    ".join(build_mapper_entry(col, "input") for _, col in main_cols.iterrows())
            input_tables_xml = build_input_table_xml("row1", input_entries)

    # --------------------------------------------------------
    # Optional tMap update
    # --------------------------------------------------------
    if component_exists(item_text, DEFAULT_TMAP_COMPONENT):
        item_text = replace_node_metadata(item_text, DEFAULT_TMAP_COMPONENT, target_schema_xml)
        item_text = replace_tmap_node(item_text, input_tables_xml, output_entries)
    else:
        print("INFO: No tMap found in template. Skipping tMap updates.")

    # --------------------------------------------------------
    # Final job name and .properties updates
    # --------------------------------------------------------
    item_text = item_text.replace(template_label, job_name)

    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S.000-0400")

    prop_text = prop_text.replace(f'label="{template_label}"', f'label="{job_name}"')
    prop_text = prop_text.replace(f'displayName="{template_label}"', f'displayName="{job_name}"')
    prop_text = prop_text.replace('version="0.1"', f'version="{version}"')

    prop_text = re.sub(
        r'href="[^"]+\.item#/"',
        f'href="{job_name}_{version}.item#/"',
        prop_text,
    )

    prop_text = re.sub(
        r'key="modified_date" value="[^"]+"',
        f'key="modified_date" value="{now}"',
        prop_text,
    )

    prop_text = re.sub(
        r'key="created_date" value="[^"]+"',
        f'key="created_date" value="{now}"',
        prop_text,
    )

    out_item = OUTPUT_DIR / f"{job_name}_{version}.item"
    out_prop = OUTPUT_DIR / f"{job_name}_{version}.properties"

    out_item.write_text(item_text, encoding="utf-8")
    out_prop.write_text(prop_text, encoding="utf-8")

    print(f"Generated item : {out_item.name}")
    print(f"Generated prop : {out_prop.name}")


save_id_registry(id_registry)

print("-" * 80)
print("Done. All Talend jobs generated successfully.")
print(f"ID registry saved at: {ID_REGISTRY_FILE}")
