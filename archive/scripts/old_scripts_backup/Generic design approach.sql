Master Job
   ↓
Read control table
   ↓
tFlowToIterate
   ↓
IF load_type = FULL  → call GenericFullLoadJob
IF load_type = DELTA → call GenericDeltaLoadJob
IF load_type = SCD2  → call GenericSCD2Job

Use tRunJob for this.

Recommended design
job_master_controller
        │
        ▼
tDBInput_control_table
        │
        ▼
tFlowToIterate
        │
        ├── Run If: load_type == "FULL"
        │       ▼
        │   tRunJob_Generic_Full_Load
        │
        ├── Run If: load_type == "DELTA"
        │       ▼
        │   tRunJob_Generic_Delta_Load
        │
        └── Run If: load_type == "SCD2"
                ▼
            tRunJob_Generic_SCD2_Load
Control table example
CREATE TABLE etl_job_control (
  job_id              INT,
  source_table        VARCHAR(100),
  target_table        VARCHAR(100),
  load_type           VARCHAR(20),
  source_query        VARCHAR(4000),
  primary_key_cols    VARCHAR(500),
  watermark_column    VARCHAR(100),
  last_watermark      TIMESTAMP,
  active_flag         VARCHAR(1)
);

Example:

1 | CUSTOMER | STG_CUSTOMER | FULL  | SELECT * FROM CUSTOMER | CUSTOMER_ID | NULL         | NULL
2 | ORDERS   | STG_ORDERS   | DELTA | NULL                   | ORDER_ID    | UPDATED_DATE | 2026-06-01
3 | EMPLOYEE | DIM_EMPLOYEE | SCD2  | NULL                   | EMP_ID      | UPDATED_DATE | 2026-06-01
Master job components
1. tDBInput

Query:

SELECT *
FROM etl_job_control
WHERE active_flag = 'Y'
ORDER BY job_id
2. tFlowToIterate

This converts each control table row into global variables:

globalMap.get("row1.source_table")
globalMap.get("row1.target_table")
globalMap.get("row1.load_type")
globalMap.get("row1.watermark_column")
3. tRunJob for Full Load

Use Run If condition:

((String)globalMap.get("row1.load_type")).equalsIgnoreCase("FULL")

Pass context params:

source_table      = (String)globalMap.get("row1.source_table")
target_table      = (String)globalMap.get("row1.target_table")
source_query      = (String)globalMap.get("row1.source_query")
primary_key_cols  = (String)globalMap.get("row1.primary_key_cols")
4. tRunJob for Delta Load

Run If:

((String)globalMap.get("row1.load_type")).equalsIgnoreCase("DELTA")

Pass:

source_table       = (String)globalMap.get("row1.source_table")
target_table       = (String)globalMap.get("row1.target_table")
watermark_column   = (String)globalMap.get("row1.watermark_column")
last_watermark     = String.valueOf(globalMap.get("row1.last_watermark"))
primary_key_cols   = (String)globalMap.get("row1.primary_key_cols")
Generic Full Load Job
tPreJob
   ↓
AuditStartJoblet
   ↓
tDBRow_truncate_target
   ↓
tDBInput_dynamic_source
   ↓
tDBOutput_dynamic_target
   ↓
AuditEndJoblet

Full query:

"SELECT * FROM " + context.source_table

or:

context.source_query
Generic Delta Load Job
tPreJob
   ↓
AuditStartJoblet
   ↓
tDBInput_delta_source
   ↓
tDBOutput_staging
   ↓
tDBRow_merge_target
   ↓
Update Watermark
   ↓
AuditEndJoblet

Delta query:

"SELECT * FROM " + context.source_table
+ " WHERE " + context.watermark_column
+ " > '" + context.last_watermark + "'"
My strong recommendation

Use separate generic child jobs:

GenericFullLoadJob
GenericDeltaLoadJob
GenericSCD2Job

Do not put full, delta, and SCD2 logic all inside one giant job.

Why?

Separate jobs = easy debugging
Separate jobs = easy deployment
Separate jobs = easy restart
Separate jobs = easy audit
Separate jobs = easy future enhancement

So final best design:

1 Master Controller
3 Generic Child Jobs
5 Joblets
1 Metadata Table
1 Audit DB

This is the cleanest enterprise approach for 1500 tables.

i mean how to build Generic framework to replicate .item and properties and map dynamiclly using metada
Thought for a couple of seconds

Yes — you need two-layer framework:

Layer 1: Metadata-driven runtime framework
        → Generic Full / Delta jobs run dynamically

Layer 2: Job generator framework
        → Generates .item and .properties from templates

Best enterprise approach:

Metadata tables
   ↓
Python/Java generator
   ↓
Talend .item + .properties template replacement
   ↓
Generated Talend jobs
   ↓
Import/commit to Git
   ↓
Run through Talend Cloud / Remote Engine
1. Metadata tables you need

Create these tables first.

A. Table-level config
CREATE TABLE etl_table_config (
  job_name          VARCHAR(200),
  source_system     VARCHAR(100),
  source_table      VARCHAR(200),
  target_table      VARCHAR(200),
  load_type         VARCHAR(20), -- FULL, DELTA, SCD2
  source_query      VARCHAR(4000),
  primary_key_cols  VARCHAR(500),
  watermark_column  VARCHAR(100),
  active_flag       VARCHAR(1)
);
B. Column mapping config
CREATE TABLE etl_column_mapping (
  job_name        VARCHAR(200),
  source_column   VARCHAR(200),
  target_column   VARCHAR(200),
  source_datatype VARCHAR(100),
  target_datatype VARCHAR(100),
  transform_expr  VARCHAR(1000),
  column_order    INT,
  active_flag     VARCHAR(1)
);

Example:

job_name: LOAD_CUSTOMER_FULL
source_column: CUST_ID
target_column: CUSTOMER_ID
transform_expr: row1.CUST_ID

job_name: LOAD_CUSTOMER_FULL
source_column: FIRST_NAME
target_column: CUSTOMER_NAME
transform_expr: StringHandling.UPCASE(row1.FIRST_NAME)
2. Build one Talend template manually

Create one job in Talend Studio:

TEMPLATE_FULL_LOAD

Design:

tPreJob
   ↓
AuditStartJoblet
   ↓
tDBInput_Source
   ↓
tMap
   ↓
tDBOutput_Target
   ↓
AuditEndJoblet

Then export the job. You will get:

TEMPLATE_FULL_LOAD_0.1.item
TEMPLATE_FULL_LOAD_0.1.properties

These become your base templates.

3. Replace values with placeholders

Inside .item, replace fixed values like this:

value="TEMPLATE_FULL_LOAD"

with:

value="${JOB_NAME}"

Replace source query:

value="SELECT * FROM CUSTOMER"

with:

value="${SOURCE_QUERY}"

Replace target table:

value="CUSTOMER_TGT"

with:

value="${TARGET_TABLE}"

Replace tMap expression area with:

${TMAP_MAPPING_XML}
4. Generate dynamic tMap XML from metadata

Your Python generator reads:

SELECT source_column, target_column, transform_expr
FROM etl_column_mapping
WHERE job_name = 'LOAD_CUSTOMER_FULL'
ORDER BY column_order;

Then creates tMap mapping XML like:

<outColumn name="CUSTOMER_ID" expression="row1.CUST_ID"/>
<outColumn name="CUSTOMER_NAME" expression="StringHandling.UPCASE(row1.FIRST_NAME)"/>
<outColumn name="UPDATED_DATE" expression="row1.LAST_UPDATE_DATE"/>

Then injects that into:

${TMAP_MAPPING_XML}
5. Python generator flow
read etl_table_config
        ↓
for each active table
        ↓
read etl_column_mapping
        ↓
select template based on load_type
        ↓
replace placeholders
        ↓
generate unique Talend IDs
        ↓
write .item and .properties

Simple structure:

talend-generator
│
├── templates
│   ├── full_load_template.item
│   ├── full_load_template.properties
│   ├── delta_load_template.item
│   └── delta_load_template.properties
│
├── generated
│   ├── LOAD_CUSTOMER_FULL_0.1.item
│   ├── LOAD_CUSTOMER_FULL_0.1.properties
│   └── LOAD_ORDER_DELTA_0.1.item
│
└── generate_jobs.py
6. Important: generate new IDs

In .properties and .item, Talend uses internal IDs. Do not duplicate them.

Generate new UUID-like IDs for every job:

import uuid

def talend_id():
    return "_" + uuid.uuid4().hex

Replace:

${PROPERTY_ID}
${ITEM_ID}
${PROCESS_ID}
${AUTHOR_ID}
7. Generic full-load template logic

Generated Full Load job should look like:

AuditStart
   ↓
TRUNCATE target table
   ↓
Source query
   ↓
tMap generated mapping
   ↓
Insert into target
   ↓
AuditEnd

SQL:

TRUNCATE TABLE ${TARGET_TABLE}

Source:

${SOURCE_QUERY}
8. Generic delta template logic

Generated Delta job:

AuditStart
   ↓
Read last watermark
   ↓
Extract changed records
   ↓
Load staging table
   ↓
MERGE into target
   ↓
Update watermark
   ↓
AuditEnd

Delta query generated from metadata:

SELECT *
FROM ${SOURCE_TABLE}
WHERE ${WATERMARK_COLUMN} > '${LAST_WATERMARK}'

Merge SQL generated from primary key metadata:

MERGE INTO TARGET t
USING STAGE s
ON t.ID = s.ID
WHEN MATCHED THEN UPDATE SET ...
WHEN NOT MATCHED THEN INSERT ...
9. Best practical recommendation

For your use case, do not make Talend dynamically map everything at runtime inside one job. Talend schemas are mostly design-time.

Better:

Use metadata to generate Talend jobs before runtime.

So final architecture:

Metadata DB
   ↓
Python Generator
   ↓
Creates .item + .properties
   ↓
Talend Studio / Git
   ↓
Build jobs
   ↓
Deploy to Talend Cloud

This is the correct way to “map dynamically using metadata” while still working with Talend’s design-time schema model.

Your script is looking for this file:

C:\TalendFramework\templates\full_template.item

But that template file does not exist yet.

Create these 2 template files first:

notepad C:\TalendFramework\templates\full_template.item
notepad C:\TalendFramework\templates\full_template.properties

Add simple test content.

full_template.item

<job>
  <name>${JOB_NAME}</name>
  <source>${SOURCE_TABLE}</source>
  <target>${TARGET_TABLE}</target>
  <query>${SOURCE_QUERY}</query>
  <itemId>${ITEM_ID}</itemId>
</job>

full_template.properties

jobName=${JOB_NAME}
itemId=${ITEM_ID}
propertyId=${PROPERTY_ID}
processId=${PROCESS_ID}

Then run again:

cd C:\TalendFramework
venv\Scripts\activate
python scripts\generate_jobs.py

Later, replace these dummy templates with the real exported Talend files:

FULL_LOAD_TEMPLATE_0.1.item
FULL_LOAD_TEMPLATE_0.1.properties

For now, this will confirm your generator works.

Traceback (most recent call last):
  File "C:\TalendFramework\scripts\generate_jobs.py", line 19, in <module>
    item_text = template_item.read_text()
  File "C:\Users\sbondalakumnta\AppData\Local\Python\pythoncore-3.14-64\Lib\pathlib\__init__.py", line 787, in read_text
    with self.open(mode='r', encoding=encoding, errors=errors, newline=newline) as f:
         ~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "C:\Users\sbondalakumnta\AppData\Local\Python\pythoncore-3.14-64\Lib\pathlib\__init__.py", line 771, in open
    return io.open(self, mode, buffering, encoding, errors, newline)
           ~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
FileNotFoundError: [Errno 2] No such file or directory: 'C:\\TalendFramework\\templates\\delta_template.item'

Good progress. Now the generator is working past the FULL template and is trying to process a row with:

load_type = DELTA

So it's looking for:

C:\TalendFramework\templates\delta_template.item

and

C:\TalendFramework\templates\delta_template.properties

but they don't exist.

Check your CSV

Open:

notepad C:\TalendFramework\metadata\table_config.csv

You'll likely have something like:

job_name,source_table,target_table,load_type
LOAD_CUSTOMER_FULL,CUSTOMER,CUSTOMER_TGT,FULL
LOAD_ORDER_DELTA,ORDERS,ORDERS_TGT,DELTA

For the DELTA row, your script executes:

template_item = BASE / f"templates/{load_type.lower()}_template.item"

which becomes:

templates/delta_template.item
Quick Fix #1

Create the missing files:

notepad C:\TalendFramework\templates\delta_template.item
notepad C:\TalendFramework\templates\delta_template.properties

Put temporary content:

delta_template.item

<job>
  <name>${JOB_NAME}</name>
  <type>DELTA</type>
  <source>${SOURCE_TABLE}</source>
  <target>${TARGET_TABLE}</target>
  <watermark>${WATERMARK_COLUMN}</watermark>
</job>

delta_template.properties

jobName=${JOB_NAME}
propertyId=${PROPERTY_ID}
processId=${PROCESS_ID}

Then rerun:

python scripts\generate_jobs.py
Quick Fix #2 (better debugging)

Add this before line 19:

print(f"Processing job: {job_name}")
print(f"Using template: {template_item}")

Then you'll see exactly which template it's searching for.

Verify templates folder

Run:

dir C:\TalendFramework\templates

You should eventually see:

full_template.item
full_template.properties
delta_template.item
delta_template.properties

Later, when we switch to real Talend generation, these will become copies of actual exported Talend jobs:

FULL_LOAD_TEMPLATE_0.1.item
FULL_LOAD_TEMPLATE_0.1.properties

DELTA_LOAD_TEMPLATE_0.1.item
DELTA_LOAD_TEMPLATE_0.1.properties

Right now we're only proving the generator framework works before plugging in real Talend XML.

got it.

Perfect. 👍

Now you've proven the framework can:

Metadata CSV
      ↓
Python Generator
      ↓
Reads Template
      ↓
Creates .item/.properties
      ↓
Writes to generated folder
Next step (real Talend)

Don't use the dummy templates anymore.

Create these in Talend Studio:

TEMPLATE_FULL_LOAD
TEMPLATE_DELTA_LOAD

Export them and copy the actual files into:

C:\TalendFramework\templates\

Example:

full_template.item
full_template.properties

delta_template.item
delta_template.properties

Then replace hardcoded values inside the XML with placeholders:

${JOB_NAME}
${SOURCE_TABLE}
${TARGET_TABLE}
${SOURCE_QUERY}
${WATERMARK_COLUMN}
${PRIMARY_KEY}
What I would build next

For your 1500-table framework:

metadata/
├── table_config.csv
├── column_mapping.csv

templates/
├── full_template.item
├── full_template.properties
├── delta_template.item
├── delta_template.properties

generated/

Then enhance the generator to:

Read table_config.csv
Read column_mapping.csv
Generate dynamic tMap XML
Inject mapping into .item
Generate unique Talend IDs
Create hundreds of jobs automatically
Reality check

For most enterprise Talend implementations:

1 Master Controller Job
1 Generic Full Load Job
1 Generic Delta Job
1 Generic SCD2 Job

is usually better than generating 1500 jobs.

But since you're learning framework automation and Talend internals, building the generator is a great exercise and useful when clients insist on one job per table.

The next interesting step would be generating dynamic tMap XML from metadata so the generator creates mappings automatically instead of hardcoding them in Talend. That's where the framework becomes powerful.