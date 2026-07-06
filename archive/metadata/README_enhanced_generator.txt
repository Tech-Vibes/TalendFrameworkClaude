Talend Metadata Generator - Enhanced Package
===========================================

Files in this package
---------------------
1. generate_jobs_enhanced.py
   Enhanced Python generator script.

2. table_config_enhanced.csv
   Job-level metadata examples:
   - Load_Employee_Dynamic: file-to-file full load using template dynamic filenames.
   - Load_Product_File: file-to-file full load using fixed source/target filenames.
   - Load_Album_Table: DB-to-file full load using CUSTOM SQL.
   - Load_Employee_Delta: file-to-file delta load with tMap lookup.

3. component_mapping_enhanced.csv
   Component-level mapping. Use this for production jobs.

4. column_mapping_enhanced.csv
   Column-level schema mapping.

How to install
--------------
Copy files as follows:

C:/TalendFramework/scripts/generate_jobs.py
C:/TalendFramework/metadata/table_config.csv
C:/TalendFramework/metadata/component_mapping.csv
C:/TalendFramework/metadata/column_mapping.csv

Then run:

python scripts/generate_jobs.py

Important tMap flow names
-------------------------
For V_FileDeltaLoad:

row3 = main source flow
row2 = lookup flow
Out  = output flow from tMap

The component mapping contains:

Load_Employee_Delta,MAIN_SOURCE,tFileInputDelimited_2,FILE_INPUT,SOURCE,row3,EMPLOYEE_DELTA.csv,,AUTO,,,,Y
Load_Employee_Delta,TARGET_LOOKUP,tFileInputDelimited_4,FILE_LOOKUP,LOOKUP,row2,EMPLOYEE_TGT.csv,,AUTO,,LEFT_OUTER,EmployeeId,EmployeeId,Y
Load_Employee_Delta,INSERT_OUTPUT,tFileOutputDelimited_1,FILE_OUTPUT,TARGET,Out,,EMPLOYEE_INSERT.csv,AUTO,,,,Y

How lookup join is generated
----------------------------
For the lookup row:

join_type = LEFT_OUTER
main_key = EmployeeId
lookup_key = EmployeeId

The script generates lookup expression key:

row3.EmployeeId -> row2.EmployeeId

Multiple join columns
---------------------
Use pipe separator:

main_key = EmployeeId|Country
lookup_key = EmployeeId|Country

Date patterns
-------------
Use either of these in CSV:

yyyy-MM-dd HH:mm:ss
"yyyy-MM-dd HH:mm:ss"

The script generates the correct Talend XML pattern with quotes.

Best practice
-------------
- Use component_mapping.csv for every production job.
- Keep SQL in table_config.csv unless one template has multiple DB sources.
- Keep source/target blank in component_mapping.csv unless a component needs an override.
- If source directly connects to target without tMap, source_talend_type and target_talend_type should be the same.
- If using tMap, transform_expr controls output expressions.
