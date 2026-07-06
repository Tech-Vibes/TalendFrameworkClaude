"""
Talend Metadata-Driven Job Generator - Enhanced Version
=======================================================

What this script does
---------------------
This script creates Talend job XML files (.item and .properties) from three simple
CSV metadata files. The goal is to avoid manually building hundreds or thousands
of similar Talend jobs.

Think of the CSV files like this:

1. table_config.csv
   One row per job. It says which template to use and what the default source
   and target are.

2. component_mapping.csv
   One or more rows per job. It says exactly which Talend component should be
   updated. This prevents the script from accidentally updating a pre-job config
   file component or the wrong lookup component.

3. column_mapping.csv
   One row per column. It says the column order, datatype, date pattern, length,
   precision, target column name, and tMap expression.

Supported examples
------------------
- File to File Full Load
- DB to File Full Load
- File to File Delta Load with tMap lookup join

Important design rule
---------------------
For production templates, use component_mapping.csv for every job. Auto-detect
is included as a fallback only for very simple templates.

Delta tMap join support
-----------------------
For lookup joins, component_mapping.csv can contain:
    join_type, main_key, lookup_key

Example:
    join_type = LEFT_OUTER
    main_key  = EmployeeId
    lookup_key = EmployeeId

For multiple columns, use pipe-separated values:
    main_key   = EmployeeId|CountryCode
    lookup_key = EmployeeId|CountryCode

The generator creates tMap lookup expression keys like:
    row3.EmployeeId  -> row2.EmployeeId
    row3.CountryCode -> row2.CountryCode

Folder assumptions
------------------
C:/TalendFramework/
    metadata/
        table_config.csv
        column_mapping.csv
        component_mapping.csv
    templates/
        V_FileFullLoad_0.1.item
        V_FileFullLoad_0.1.properties
        V_DBtoFileFullLoad_0.1.item
        V_DBtoFileFullLoad_0.1.properties
        V_FileDeltaLoad_0.1.item
        V_FileDeltaLoad_0.1.properties
    generated/
        generated output files are written here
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

# Existing Talend process folder. The script scans this to avoid duplicate IDs.
EXISTING_TALEND_JOBS_DIR = Path(
    r"C:\TOS_DI-V8.0.120250226\Talend-Studio-20250226_1030-V8.0.1\workspace\TalendCloud-908685576\TALENDCLOUD\process"
)

DEFAULT_TMAP_COMPONENT = "tMap_1"


# ============================================================
# 2. Common Small Helpers
# ============================================================

def clean(value, default=""):
    """Return clean text from a CSV value."""
    if value is None:
        return default
    try:
        if pd.isna(value):
            return default
    except TypeError:
        pass
    return str(value).strip()


def first_non_blank(*values):
    """Return the first non-empty value."""
    for value in values:
        text = clean(value)
        if text:
            return text
    return ""


def is_yes(value):
    """Return True for common yes values."""
    return clean(value).upper() in {"Y", "YES", "TRUE", "1"}


def xml_escape(value):
    """Escape text for XML attribute values."""
    value = clean(value)
    return (
        value.replace("&", "&amp;")
             .replace('"', "&quot;")
             .replace("<", "&lt;")
             .replace(">", "&gt;")
             .replace("\n", "&#xD;&#xA;")
    )


def xml_sql(sql):
    """Talend stores SQL surrounded by XML escaped double-quotes."""
    return "&quot;" + xml_escape(sql) + "&quot;"


def build_file_expr(context_name, file_name):
    """Build a Talend Java file expression such as context.inDir+&quot;/abc.csv&quot;."""
    return f'{context_name}+&quot;/{xml_escape(file_name)}&quot;'


def normalize_date_pattern(value):
    """
    Normalize Talend date pattern.

    In CSV, use either:
        yyyy-MM-dd HH:mm:ss
    or:
        triple-quoted CSV value for yyyy-MM-dd HH:mm:ss

    In the .item file, Talend expects XML escaped quotes:
        &quot;yyyy-MM-dd HH:mm:ss&quot;
    """
    value = clean(value)
    if not value:
        return ""
    value = value.strip().strip('"').strip("'")
    if not value:
        return ""
    return f"&quot;{xml_escape(value)}&quot;"


def read_csv(path, required=True):
    """Read CSV as strings and keep blanks as blanks."""
    if not path.exists():
        if required:
            raise FileNotFoundError(f"Required metadata file not found: {path}")
        return pd.DataFrame()
    return pd.read_csv(path, dtype=str, keep_default_na=False)


# ============================================================
# 3. Template Selection
# ============================================================

def get_template_files(config_row):
    """Find template .item and .properties files based on table_config.csv."""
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
    """Read the original job label from the template .properties file."""
    match = re.search(r'label="([^"]+)"', properties_text)
    return match.group(1) if match else fallback_template_name


# ============================================================
# 4. Talend ID Handling
# ============================================================

def extract_talend_ids(text):
    """Extract internal Talend IDs from XML."""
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
    return {value for value in ids if value.startswith("_")}


def scan_existing_talend_ids(scan_dir):
    """Scan current Talend workspace for IDs so generated IDs stay unique."""
    existing_ids = set()
    if not scan_dir.exists():
        print(f"WARNING: Existing Talend jobs folder not found: {scan_dir}")
        return existing_ids

    for path in scan_dir.rglob("*"):
        if path.suffix.lower() in {".item", ".properties"}:
            try:
                existing_ids.update(extract_talend_ids(path.read_text(encoding="utf-8", errors="ignore")))
            except Exception as error:
                print(f"WARNING: Could not read {path}: {error}")

    print(f"Scanned existing Talend IDs: {len(existing_ids)}")
    return existing_ids


def load_id_registry():
    """Load previous generated IDs so reruns are stable."""
    registry = {}
    if not ID_REGISTRY_FILE.exists():
        return registry

    with ID_REGISTRY_FILE.open("r", newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        for row in reader:
            registry[(row["job_name"], row["version"], row["template_id"])] = row["generated_id"]
    return registry


def save_id_registry(registry):
    """Save generated ID registry."""
    with ID_REGISTRY_FILE.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["job_name", "version", "template_id", "generated_id"])
        writer.writeheader()
        for (job_name, version, template_id), generated_id in sorted(registry.items()):
            writer.writerow({
                "job_name": job_name,
                "version": version,
                "template_id": template_id,
                "generated_id": generated_id,
            })


def deterministic_id(job_name, version, template_id, salt=0):
    """Create a stable Talend-like ID."""
    seed = f"{job_name}|{version}|{template_id}|{salt}"
    return "_" + hashlib.md5(seed.encode("utf-8")).hexdigest()


def get_or_create_id(job_name, version, template_id, registry, existing_ids, generated_ids):
    """Return a unique stable ID for one template ID."""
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
    """Replace template IDs in .item and .properties."""
    all_template_ids = sorted(extract_talend_ids(item_text + "\n" + prop_text))
    id_map = {
        old_id: get_or_create_id(job_name, version, old_id, registry, existing_ids, generated_ids)
        for old_id in all_template_ids
    }

    for old_id, new_id in id_map.items():
        item_text = item_text.replace(old_id, new_id)
        prop_text = prop_text.replace(old_id, new_id)

    return item_text, prop_text


# ============================================================
# 5. Component Discovery and XML Replacement
# ============================================================

def find_template_components(item_text):
    """Return Talend components found in a template .item file."""
    components = []
    node_pattern = r'<node\b[^>]*componentName="([^"]+)"[^>]*>.*?</node>'

    for match in re.finditer(node_pattern, item_text, flags=re.DOTALL):
        component_name = match.group(1)
        node_text = match.group(0)
        unique_match = re.search(r'<elementParameter[^>]*name="UNIQUE_NAME" value="([^"]+)"', node_text)
        if unique_match:
            components.append({
                "componentName": component_name,
                "uniqueName": unique_match.group(1),
            })
    return components


def component_exists(item_text, unique_name):
    """Check if a component exists by UNIQUE_NAME."""
    return f'name="UNIQUE_NAME" value="{unique_name}"' in item_text


def replace_component_param(item_text, component_name, param_name, new_value):
    """Replace one Talend component parameter value."""
    node_pattern = r'(<node\b[^>]*>.*?</node>)'

    def update_node(match):
        node = match.group(1)
        if f'name="UNIQUE_NAME" value="{component_name}"' not in node:
            return node

        param_pattern = rf'(<elementParameter[^>]*name="{param_name}" value=")(.*?)("[^>]*/>)'
        updated_node, count = re.subn(param_pattern, rf'\1{new_value}\3', node, count=1, flags=re.DOTALL)
        if count == 0:
            print(f"INFO: {param_name} not found in {component_name}; keeping template value.")
        return updated_node

    return re.sub(node_pattern, update_node, item_text, flags=re.DOTALL)


def replace_node_metadata(item_text, component_name, metadata_xml):
    """Replace the first metadata block inside a component node."""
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
# 6. Schema, SQL, and tMap Builders
# ============================================================

def get_source_talend_type(row):
    """Datatype used in source/input components."""
    return clean(row.get("source_talend_type", row.get("talend_type", "id_String")), "id_String")


def get_target_talend_type(row):
    """Datatype used in target/output components."""
    return clean(row.get("target_talend_type", row.get("talend_type", "id_String")), "id_String")


def build_source_query(source_name, columns_df):
    """Build AUTO SELECT SQL from metadata columns."""
    if not source_name:
        raise ValueError("Cannot build AUTO query because source is blank.")

    db_columns = columns_df.sort_values("column_order")["db_column_name"].astype(str).str.strip().tolist()
    return "SELECT\n    " + ",\n    ".join(db_columns) + f"\nFROM {source_name}"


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


def build_main_input_entry(row):
    """Build one normal/main tMap input column entry."""
    return (
        f'<mapperTableEntries '
        f'name="{xml_escape(row["column_name"])}" '
        f'type="{xml_escape(get_source_talend_type(row))}" '
        f'nullable="{clean(row.get("nullable", "true")).lower()}"/>'
    )


def split_pipe_list(value):
    """Split pipe-separated metadata into clean values."""
    return [part.strip() for part in clean(value).split("|") if part.strip()]


def find_column_by_name(columns_df, column_name):
    """Find a metadata row by source or target column name."""
    wanted = clean(column_name).lower()
    for _, row in columns_df.iterrows():
        names = {
            clean(row.get("column_name")).lower(),
            clean(row.get("db_column_name")).lower(),
            clean(row.get("target_column")).lower(),
            clean(row.get("target_db_column")).lower(),
            clean(row.get("lookup_column")).lower(),
        }
        if wanted in names:
            return row
    return None


def build_lookup_input_entries(lookup_cols, main_cols, main_flow, main_keys, lookup_keys):
    """
    Build tMap lookup entries.

    Normal lookup column example:
        <mapperTableEntries name="EmployeeId" type="id_Integer" nullable="false"/>

    Join key lookup column example:
        <mapperTableEntries name="EmployeeId" expression="row3.EmployeeId" type="id_Integer" nullable="false"/>

    The expression is what appears in Talend as lookup Expr. key.
    """
    main_keys = split_pipe_list(main_keys)
    lookup_keys = split_pipe_list(lookup_keys)

    if len(main_keys) != len(lookup_keys):
        raise ValueError(
            f"Lookup join key count mismatch. main_key={main_keys}, lookup_key={lookup_keys}"
        )

    expression_by_lookup_column = {}
    for main_key, lookup_key in zip(main_keys, lookup_keys):
        expression_by_lookup_column[lookup_key] = f"{main_flow}.{main_key}"

    entries = []
    for _, row in lookup_cols.iterrows():
        lookup_column_name = first_non_blank(row.get("lookup_column"), row.get("column_name"), row.get("db_column_name"))
        expression = expression_by_lookup_column.get(lookup_column_name, "")

        # If metadata uses column_name as the lookup key name, support that too.
        if not expression:
            expression = expression_by_lookup_column.get(clean(row.get("column_name")), "")

        expression_attr = f' expression="{xml_escape(expression)}"' if expression else ""

        entries.append(
            f'<mapperTableEntries '
            f'name="{xml_escape(lookup_column_name)}"'
            f'{expression_attr} '
            f'type="{xml_escape(get_source_talend_type(row))}" '
            f'nullable="{clean(row.get("nullable", "true")).lower()}"/>'
        )

    return "\n    ".join(entries)


def build_output_entry(row):
    """Build one tMap output entry."""
    target_column = clean(row.get("target_column", row["column_name"]))
    transform_expr = clean(row.get("transform_expr", f"row1.{clean(row['column_name'])}"))

    return (
        f'<mapperTableEntries '
        f'name="{xml_escape(target_column)}" '
        f'expression="{xml_escape(transform_expr)}" '
        f'type="{xml_escape(get_target_talend_type(row))}" '
        f'nullable="{clean(row.get("nullable", "true")).lower()}"/>'
    )


def normalize_join_type(join_type):
    """Convert business-friendly join type text into Talend XML-friendly value."""
    value = clean(join_type).upper().replace(" ", "_").replace("-", "_")
    if value in {"", "LEFT", "LEFT_OUTER", "LEFT_OUTER_JOIN"}:
        return "LEFT_OUTER_JOIN"
    if value in {"INNER", "INNER_JOIN"}:
        return "INNER_JOIN"
    return value


def catch_lookup_inner_join_reject(join_type):
    """Enable tMap output Catch lookup inner join reject when lookup join is INNER."""
    return "true" if normalize_join_type(join_type) == "INNER_JOIN" else "false"

def build_input_table_xml(flow_name, entries, is_lookup=False, join_type=""):
    """Build a tMap input table block."""
    inner_join_attr = ""

    if is_lookup:
        inner_join = "true" if normalize_join_type(join_type) == "INNER_JOIN" else "false"
        inner_join_attr = f' innerJoin="{inner_join}"'

    return f"""
  <inputTables sizeState="INTERMEDIATE" name="{xml_escape(flow_name)}" matchingMode="UNIQUE_MATCH" lookupMode="LOAD_ONCE"{inner_join_attr}>
    {entries}
  </inputTables>
"""


def replace_tmap_node(item_text, input_tables_xml, output_entries, join_type=""):
    """Replace tMap nodeData with generated source, lookup, and output mapping."""
    mapper_xml = f"""
<nodeData xsi:type="TalendMapper:MapperData">
  <uiProperties shellMaximized="true"/>
  <varTables sizeState="INTERMEDIATE" name="Var"/>
  <outputTables sizeState="INTERMEDIATE" name="Out" reject="false" rejectInnerJoin="{catch_lookup_inner_join_reject(join_type)}">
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

    updated_text, count = re.subn(pattern, rf'\1{mapper_xml}', item_text, count=1, flags=re.DOTALL)
    if count == 0:
        print("INFO: No replaceable tMap nodeData found; skipping tMap update.")
    return updated_text


def get_main_source_cols(job_cols):
    """Columns used by the main/source flow."""
    if "delta_role" not in job_cols.columns:
        return job_cols
    return job_cols[
        ~job_cols["delta_role"].astype(str).str.upper().str.strip().isin({"LOOKUP", "AUDIT"})
    ]


def get_lookup_cols(job_cols):
    """Columns used by lookup flow."""
    if "lookup_flag" not in job_cols.columns:
        return job_cols.iloc[0:0]

    lookup_cols = job_cols[job_cols["lookup_flag"].apply(is_yes)]
    key_cols = job_cols[job_cols["key_flag"].apply(is_yes)]
    return pd.concat([key_cols, lookup_cols]).drop_duplicates(subset=["column_name"])


def get_target_cols(job_cols):
    """Columns used by the target/output flow."""
    if "delta_role" not in job_cols.columns:
        return job_cols
    return job_cols[job_cols["delta_role"].astype(str).str.upper().str.strip() != "LOOKUP"]

# ============================================================
# 7. Component Update Logic
# ============================================================

def apply_source_component(item_text, component_name, component_type, source_name, query_text, schema_xml):
    """Apply schema and source parameters to source/lookup components."""
    component_type = clean(component_type).upper()

    if component_type in {"DB_INPUT", "DB_LOOKUP"}:

        if query_text:
            item_text = replace_component_param(
                item_text,
                component_name,
                "QUERY",
                xml_sql(query_text)
            )

        if source_name:
            item_text = replace_component_param(
                item_text,
                component_name,
                "TABLE",
                f"&quot;{xml_escape(source_name)}&quot;"
            )

    elif component_type == "FILE_INPUT":

        if source_name:
            item_text = replace_component_param(
                item_text,
                component_name,
                "FILENAME",
                build_file_expr("context.inDir", source_name)
            )
        else:
            print(f"INFO: Keeping template input filename for {component_name}")

    elif component_type == "FILE_LOOKUP":

        if source_name:
            item_text = replace_component_param(
                item_text,
                component_name,
                "FILENAME",
                build_file_expr("context.outDir", source_name)
            )
        else:
            print(f"INFO: Keeping template lookup filename for {component_name}")

    item_text = replace_node_metadata(
        item_text,
        component_name,
        schema_xml
    )

    return item_text


def apply_target_component(item_text, component_name, component_type, target_name, schema_xml, output_file=""):
    """Apply schema and target details to output components."""
    component_type = clean(component_type).upper()

    if component_type == "DB_OUTPUT":
        if target_name:
            item_text = replace_component_param(item_text, component_name, "TABLE", f"&quot;{xml_escape(target_name)}&quot;")
        else:
            print(f"INFO: Keeping template DB table for {component_name}")

    elif component_type in {"FILE_OUTPUT", "FILE_REJECT"}:
        final_file_name = first_non_blank(output_file, target_name)
        if final_file_name and final_file_name.lower().endswith((".csv", ".txt", ".dat", ".json", ".xml")):
            item_text = replace_component_param(item_text, component_name, "FILENAME", build_file_expr("context.outDir", final_file_name))
        else:
            print(f"INFO: Keeping template output filename for {component_name}")

    item_text = replace_node_metadata(item_text, component_name, schema_xml)
    return item_text


# ============================================================
# 8. Validation and Diagnostics
# ============================================================

def validate_component_mapping_columns(component_df):
    """Check required columns in component_mapping.csv."""
    if component_df.empty:
        return
    required = {"job_name", "component_name", "component_type", "schema_role", "active_flag"}
    missing = required - set(component_df.columns)
    if missing:
        raise ValueError(f"component_mapping.csv missing required columns: {sorted(missing)}")


def warn_direct_flow_type_mismatch(job_name, item_text, job_cols):
    """Warn when source and target types differ but no tMap exists."""
    if component_exists(item_text, DEFAULT_TMAP_COMPONENT):
        return

    mismatches = []
    for _, row in job_cols.iterrows():
        src = get_source_talend_type(row)
        tgt = get_target_talend_type(row)
        if src != tgt:
            mismatches.append((clean(row["column_name"]), src, tgt))

    if mismatches:
        print(f"WARNING: {job_name} has no tMap, but source/target types differ.")
        print("         transform_expr will not run in direct source-to-target flows.")
        for col_name, src, tgt in mismatches[:10]:
            print(f"         {col_name}: {src} -> {tgt}")


# ============================================================
# 9. Load Metadata Files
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

    source_schema_xml = "\n".join(build_column_xml(row, use_target=False) for _, row in main_cols.iterrows())
    lookup_schema_xml = "\n".join(build_column_xml(row, use_target=False) for _, row in lookup_cols.iterrows())
    target_schema_xml = "\n".join(build_column_xml(row, use_target=True) for _, row in target_cols.iterrows())
    output_entries = "\n    ".join(build_output_entry(row) for _, row in target_cols.iterrows())

    if not component_df.empty:
        job_component_df = component_df[
            (component_df["job_name"].astype(str).str.strip() == job_name) &
            (component_df["active_flag"].astype(str).str.upper().str.strip() == "Y")
        ].copy()
    else:
        job_component_df = pd.DataFrame()

    print(f"Component rows : {len(job_component_df)}")
    input_tables_xml = ""
    main_flow_name = "row1"

    # Keep the lookup join type outside the component loop.
    # The last component row is often TARGET/OUTPUT with blank join_type; if we pass
    # that blank value to replace_tmap_node(), Talend will keep rejectInnerJoin=false.
    tmap_lookup_join_type = ""

    # --------------------------------------------------------
    # Controlled path using component_mapping.csv
    # --------------------------------------------------------
    if not job_component_df.empty:
        print("Mode           : component_mapping.csv controlled path")

        # First pass: find main source flow name. Lookup joins need this value.
        source_rows = job_component_df[job_component_df["schema_role"].astype(str).str.upper().str.strip() == "SOURCE"]
        if not source_rows.empty:
            main_flow_name = clean(source_rows.iloc[0].get("flow_name"), "row1") or "row1"

        for _, comp_row in job_component_df.iterrows():
            component_role = clean(comp_row.get("component_role")).upper()
            component_name = clean(comp_row.get("component_name"))
            component_type = clean(comp_row.get("component_type")).upper()
            schema_role = clean(comp_row.get("schema_role")).upper()
            flow_name = clean(comp_row.get("flow_name"))

            comp_source_name = first_non_blank(comp_row.get("source_name"), source_name)
            comp_target_name = first_non_blank(comp_row.get("target_name"), target_name)
            comp_query_mode = clean(comp_row.get("query_mode"), query_mode).upper()
            comp_query_text = clean(comp_row.get("query_text"))
            join_type = clean(comp_row.get("join_type"))
            main_key = clean(comp_row.get("main_key"))
            lookup_key = clean(comp_row.get("lookup_key"))

            if schema_role == "LOOKUP" and join_type:
                tmap_lookup_join_type = join_type

            print(
                f"Component      : {component_name} "
                f"role={component_role or '[blank]'} "
                f"type={component_type} "
                f"schema_role={schema_role} "
                f"flow={flow_name or '[blank]'}"
            )

            if schema_role == "SOURCE":
                cols_for_schema = main_cols
                schema_xml = source_schema_xml
                flow_name = flow_name or main_flow_name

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
                    if schema_role == "LOOKUP":
                        if not main_key or not lookup_key:
                            print(
                                f"WARNING: Lookup component {component_name} has no main_key/lookup_key. "
                                "Lookup Expr. key will be blank."
                            )
                        input_entries = build_lookup_input_entries(
                            lookup_cols,
                            main_cols,
                            main_flow_name,
                            main_key,
                            lookup_key,
                        )
                        effective_join_type = first_non_blank(join_type, tmap_lookup_join_type)

                        print(
                            f"tMap lookup    : flow={flow_name} "
                            f"join_type={effective_join_type or '[blank]'} "
                            f"talend_join={normalize_join_type(effective_join_type)} "
                            f"catch_inner_reject={catch_lookup_inner_join_reject(effective_join_type)}"
                        )

                        input_tables_xml += build_input_table_xml(
                            flow_name,
                            input_entries,
                            is_lookup=True,
                            join_type=effective_join_type,
                        )
                    else:
                        input_entries = "\n    ".join(build_main_input_entry(row) for _, row in cols_for_schema.iterrows())
                        input_tables_xml += build_input_table_xml(flow_name, input_entries, is_lookup=False)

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
                raise ValueError(f"Invalid component_type={component_type} for component={component_name}, job={job_name}")

    # --------------------------------------------------------
    # Fallback path for very simple templates
    # --------------------------------------------------------
    else:
        print("Mode           : auto-detect fallback path")
        print("WARNING        : Use component_mapping.csv for production templates.")

        source_components = []
        target_components = []
        for comp in find_template_components(item_text):
            cname = comp["componentName"].lower()
            uname = comp["uniqueName"]
            if source_type == "FILE" and "fileinput" in cname:
                source_components.append(uname)
            elif source_type == "DB" and "input" in cname and "fileinput" not in cname:
                source_components.append(uname)
            if target_type == "FILE" and "fileoutput" in cname:
                target_components.append(uname)
            elif target_type == "DB" and "output" in cname and "fileoutput" not in cname:
                target_components.append(uname)

        if not source_components:
            raise ValueError(f"No source components detected for job={job_name}")
        if not target_components:
            raise ValueError(f"No target components detected for job={job_name}")

        source_query = ""
        if source_type == "DB":
            source_query = clean(config_row.get("source_query")) if query_mode == "CUSTOM" else build_source_query(source_name, main_cols)

        for component_name in source_components:
            item_text = apply_source_component(
                item_text,
                component_name,
                "DB_INPUT" if source_type == "DB" else "FILE_INPUT",
                source_name,
                source_query,
                source_schema_xml,
            )

        for component_name in target_components:
            item_text = apply_target_component(
                item_text,
                component_name,
                "DB_OUTPUT" if target_type == "DB" else "FILE_OUTPUT",
                target_name,
                target_schema_xml,
                output_file,
            )

        if component_exists(item_text, DEFAULT_TMAP_COMPONENT):
            input_entries = "\n    ".join(build_main_input_entry(row) for _, row in main_cols.iterrows())
            input_tables_xml = build_input_table_xml("row1", input_entries)

    # --------------------------------------------------------
    # tMap update, if template has tMap_1
    # --------------------------------------------------------
    if component_exists(item_text, DEFAULT_TMAP_COMPONENT):
        item_text = replace_node_metadata(item_text, DEFAULT_TMAP_COMPONENT, target_schema_xml)
        item_text = replace_tmap_node(
            item_text,
            input_tables_xml,
            output_entries,
            tmap_lookup_join_type,
        )
    else:
        print("INFO: No tMap found in template. Skipping tMap updates.")

    # --------------------------------------------------------
    # Update job name and properties
    # --------------------------------------------------------
    item_text = item_text.replace(template_label, job_name)

    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S.000-0400")
    prop_text = prop_text.replace(f'label="{template_label}"', f'label="{job_name}"')
    prop_text = prop_text.replace(f'displayName="{template_label}"', f'displayName="{job_name}"')
    prop_text = prop_text.replace('version="0.1"', f'version="{version}"')
    prop_text = re.sub(r'href="[^"]+\.item#/"', f'href="{job_name}_{version}.item#/"', prop_text)
    prop_text = re.sub(r'key="modified_date" value="[^"]+"', f'key="modified_date" value="{now}"', prop_text)
    prop_text = re.sub(r'key="created_date" value="[^"]+"', f'key="created_date" value="{now}"', prop_text)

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
