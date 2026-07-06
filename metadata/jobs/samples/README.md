# Job config samples

Copy one of these into `metadata/jobs/` (top level), rename it, and edit. They are
**valid, runnable** starting points — one per config form. This `samples/` subfolder
is **not** auto-generated (`talend-gen` only globs `metadata/jobs/*.json`, non-recursive),
so nothing here builds until you copy it up a level or pass it explicitly.

| File | Form | Shows |
|------|------|-------|
| `01_preset_db_to_file.json` | Preset | The common case — a few fields + a pattern. |
| `02_preset_db_to_db_full_options.json` | Preset | Every `options` block: reconcile + runtime knobs, table_action=CREATE. |
| `03_template_jdbc_to_file.json` | Template | Reuse a certified golden job (JDBC/TCK), swap connection + table + output. |
| `04_full_components.json` | Full | Declare each component + settings by hand. |

Try one without touching your real jobs:

```
python scripts/validate_config.py metadata/jobs/samples/01_preset_db_to_file.json
talend-gen metadata/jobs/samples/01_preset_db_to_file.json
```

Full field reference: [`docs/CONFIG_REFERENCE.md`](../../../docs/CONFIG_REFERENCE.md).
The annotated kitchen-sink (every possible key): [`docs/ONBOARDING.md`](../../../docs/ONBOARDING.md) §4.
