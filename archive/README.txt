Archived legacy CSV-driven framework (table_config/component_mapping/column_mapping + generate_jobs_v1..v8).
Superseded by the catalog-driven generator (scripts/generate_jobs_generic.py) + presets + CSV registry (jobs_registry.py).
Kept for reference only.

templates/  — reference golden jobs (V_DBtoFileFullLoad, V_FileDeltaLoad, V_FileFullLoad)
  that the generator does NOT read. The only template the generator uses is
  templates/scaffold_house.wrapper.item (the house scaffolding wrapper, kept in place).
  These V_* jobs still live in the Studio workspace's process/Template folder if needed.
