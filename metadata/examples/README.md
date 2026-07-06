# Example job configs

Copy any of these into `metadata/jobs/` and run the normal pipeline
(`generate_jobs_generic.py` + `deploy_jobs.py`). They demonstrate each mode:

- **Load_JDBC_Album.json** — generation, JDBC source (tacokit) -> file, full wrapper.
- **Customer_FromTemplate.json** — template mode + schema-swap (V_DBtoFileFullLoad -> Customer cols).
- **Album_FromV_Template.json** — template mode, query swap only (keeps template schema).
- **Load_FromTemplate.json** — template mode against the db_jdbc_to_file seed template.
