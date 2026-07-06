"""tjbuild — leaf modules extracted from talend_job_builder.

These are the independent, unit-testable pieces of the builder (datatypes, ids,
schema XML, run scripts, structural validation). The heavily-coupled XML
assembly core stays in talend_job_builder, which imports from here. Public names
are re-exported so `from tjbuild import norm_type` works too.
"""

from tjbuild.datatypes import (
    TYPE_ALIASES,
    is_expression,
    java_string,
    norm_type,
    xml_escape,
)
from tjbuild.ids import IdFactory, scan_existing_ids
from tjbuild.runscripts import RUNTIME_KNOBS, build_run_scripts, runtime_context_params
from tjbuild.schema import column_xml, metadata_block, normalize_schema
from tjbuild.validate import validate_item_structure

__all__ = [
    "TYPE_ALIASES",
    "norm_type",
    "xml_escape",
    "java_string",
    "is_expression",
    "IdFactory",
    "scan_existing_ids",
    "column_xml",
    "metadata_block",
    "normalize_schema",
    "RUNTIME_KNOBS",
    "runtime_context_params",
    "build_run_scripts",
    "validate_item_structure",
]
