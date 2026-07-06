"""
Talend Component Catalog Extractor
==================================

Purpose
-------
Read the *actual* Talend Studio installation and build a machine-readable
catalog of every component it ships, including each component's:

  - connectors  (FLOW / ITERATE / SUBJOB_OK ... with max input/output)
  - parameters  (NAME, FIELD type, DEFAULT value, SHOW_IF, REQUIRED ...)
  - whether it is startable (can begin a sub-job)
  - family, status, code-generation version
  - return variables (NB_LINE, etc.)

This is the foundation that lets the job generator emit a valid <node> for
*any* component (any source, any target) instead of relying on hand-built
template jobs. Talend stores every component definition as
"<ComponentName>/<ComponentName>_java.xml" inside the component-provider
plugins of the install.

Output
------
  metadata/component_catalog.json   full catalog, keyed by component name
  metadata/component_index.csv      one row per component (quick overview)

Usage
-----
  python scripts/extract_components.py
  python scripts/extract_components.py --studio "C:/path/to/Talend-Studio"

No third-party dependencies are required (uses lxml if present for resilient
parsing, otherwise falls back to the standard library).
"""

import argparse
import csv
import json
from pathlib import Path

try:
    from lxml import etree as ET

    _USING_LXML = True
except Exception:  # pragma: no cover - fallback when lxml is unavailable
    import xml.etree.ElementTree as ET

    _USING_LXML = False


# ============================================================
# Default locations
# ============================================================

# Paths from the central config; override via metadata/framework.json or --studio.
import framework_paths as fp

DEFAULT_STUDIO = fp.STUDIO_INSTALL

BASE = fp.BASE
METADATA_DIR = fp.METADATA_DIR
CATALOG_JSON = METADATA_DIR / "component_catalog.json"
INDEX_CSV = METADATA_DIR / "component_index.csv"


# ============================================================
# Parsing helpers
# ============================================================


def parse_xml(path):
    """Parse a component _java.xml, tolerating minor malformations."""
    data = path.read_bytes()
    if _USING_LXML:
        parser = ET.XMLParser(recover=True, resolve_entities=False)
        return ET.fromstring(data, parser=parser)
    # stdlib path: decode and strip a leading BOM if present
    text = data.decode("utf-8", errors="ignore").lstrip("﻿")
    return ET.fromstring(text)


def attr(node, name, default=""):
    return node.get(name, default) if node is not None else default


def text_of(node, default=""):
    if node is None:
        return default
    return (node.text or default).strip()


def parse_parameter(param_el):
    """Turn one <PARAMETER> element into a plain dict."""
    record = {
        "name": attr(param_el, "NAME"),
        "field": attr(param_el, "FIELD"),
        "required": attr(param_el, "REQUIRED", "false").lower() == "true",
        "show": attr(param_el, "SHOW", "true").lower() != "false",
        "show_if": attr(param_el, "SHOW_IF"),
        "not_show_if": attr(param_el, "NOT_SHOW_IF"),
        "repository_value": attr(param_el, "REPOSITORY_VALUE"),
        "num_row": attr(param_el, "NUM_ROW"),
        "default": "",
        "items": [],
        "items_default": "",
    }

    default_el = param_el.find("DEFAULT")
    if default_el is not None:
        record["default"] = text_of(default_el)

    items_el = param_el.find("ITEMS")
    if items_el is not None:
        record["items_default"] = attr(items_el, "DEFAULT")
        for item_el in items_el.findall("ITEM"):
            record["items"].append({"name": attr(item_el, "NAME"), "value": attr(item_el, "VALUE")})

    return record


def parse_connector(conn_el):
    return {
        "ctype": attr(conn_el, "CTYPE"),
        "name": attr(conn_el, "NAME"),
        "max_input": attr(conn_el, "MAX_INPUT"),
        "max_output": attr(conn_el, "MAX_OUTPUT"),
        "base_schema": attr(conn_el, "BASE_SCHEMA"),
        "not_show_if": attr(conn_el, "NOT_SHOW_IF"),
    }


def parse_component(path, plugin_name):
    """Parse one component definition into a catalog record."""
    root = parse_xml(path)
    if root is None or root.tag != "COMPONENT":
        return None

    name = path.stem.replace("_java", "")

    header = root.find("HEADER")
    families = [text_of(f) for f in root.findall("FAMILIES/FAMILY")]

    connectors = [parse_connector(c) for c in root.findall("CONNECTORS/CONNECTOR")]

    parameters = []
    for section in ("PARAMETERS", "ADVANCED_PARAMETERS"):
        section_el = root.find(section)
        if section_el is None:
            continue
        for param_el in section_el.findall("PARAMETER"):
            entry = parse_parameter(param_el)
            entry["advanced"] = section == "ADVANCED_PARAMETERS"
            parameters.append(entry)

    returns = [
        {"name": attr(r, "NAME"), "type": attr(r, "TYPE"), "availability": attr(r, "AVAILABILITY")}
        for r in root.findall("RETURNS/RETURN")
    ]

    # Connector summary: can this component start a sub-job, accept/emit a row?
    flow = next((c for c in connectors if c["ctype"] == "FLOW" and not c["name"]), None)
    max_in = _to_int(flow["max_input"]) if flow else 0
    max_out = _to_int(flow["max_output"]) if flow else 0

    role = classify_role(name, max_in, max_out)

    return {
        "name": name,
        "plugin": plugin_name,
        "families": families,
        "status": attr(header, "STATUS"),
        "version": attr(header, "VERSION"),
        "startable": attr(header, "STARTABLE", "false").lower() == "true",
        "has_conditional_outputs": attr(header, "HAS_CONDITIONAL_OUTPUTS", "false").lower() == "true",
        "flow_max_input": max_in,
        "flow_max_output": max_out,
        "role": role,
        "connectors": connectors,
        "parameters": parameters,
        "returns": returns,
    }


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def classify_role(name, max_in, max_out):
    """Best-effort role hint so configs can pick source/target components."""
    lname = name.lower()
    is_input = max_in == 0 and max_out >= 1
    is_output = max_in >= 1 and max_out == 0
    is_transform = max_in >= 1 and max_out >= 1

    if "input" in lname or is_input:
        if is_output and not is_input:
            return "TARGET"
        return "SOURCE"
    if "output" in lname or is_output:
        return "TARGET"
    if is_transform:
        return "TRANSFORM"
    if is_input:
        return "SOURCE"
    if is_output:
        return "TARGET"
    return "OTHER"


# ============================================================
# Discovery
# ============================================================


def plugin_priority(plugin_name):
    """Lower number = preferred. Standard DI jobs need the core localprovider
    definition of a component, NOT the Spark/BigData/streaming variant (those
    carry different parameter sets that a Standard job cannot use)."""
    p = plugin_name.lower()
    if "localprovider" in p and "camel" not in p:
        return 0
    if "studio.components.di" in p or "tck" in p or "tcompv0" in p:
        return 1
    if "esb" in p or "router" in p:
        return 2
    if any(k in p for k in ("spark", "bigdata", "streaming", "structuredstream", "cluster")):
        return 9
    return 5


def find_component_dirs(studio_dir):
    """Yield (component_xml_path, plugin_name) for every component definition."""
    plugins_dir = studio_dir / "plugins"
    if not plugins_dir.exists():
        raise FileNotFoundError(f"Talend plugins folder not found: {plugins_dir}")

    seen = 0
    for components_dir in plugins_dir.glob("*/components"):
        plugin_name = components_dir.parent.name
        for comp_dir in components_dir.iterdir():
            if not comp_dir.is_dir():
                continue
            xml_path = comp_dir / f"{comp_dir.name}_java.xml"
            if xml_path.exists():
                seen += 1
                yield xml_path, plugin_name
    if seen == 0:
        raise RuntimeError(
            f"No component definitions (*_java.xml) found under {plugins_dir}. "
            "Is this a valid Talend Studio install?"
        )


# ============================================================
# Main
# ============================================================


def main():
    parser = argparse.ArgumentParser(description="Extract Talend component catalog.")
    parser.add_argument(
        "--studio",
        type=Path,
        default=DEFAULT_STUDIO,
        help="Path to the Talend Studio install directory.",
    )
    args = parser.parse_args()

    METADATA_DIR.mkdir(exist_ok=True)

    print(f"Scanning Talend install : {args.studio}")
    print(f"XML parser              : {'lxml (recover)' if _USING_LXML else 'stdlib'}")

    catalog = {}
    errors = []

    for xml_path, plugin_name in find_component_dirs(args.studio):
        try:
            record = parse_component(xml_path, plugin_name)
            if record is None:
                continue
            # Prefer the first definition seen; localprovider wins because it is
            # the core DI provider and is scanned first by glob ordering only if
            # earlier - so keep existing unless this one has more parameters.
            existing = catalog.get(record["name"])
            if existing is None:
                catalog[record["name"]] = record
            else:
                new_prio = plugin_priority(record["plugin"])
                old_prio = plugin_priority(existing["plugin"])
                # Prefer higher-priority provider; tie-break on richer param set.
                if new_prio < old_prio or (
                    new_prio == old_prio and len(record["parameters"]) > len(existing["parameters"])
                ):
                    catalog[record["name"]] = record
        except Exception as error:  # noqa: BLE001 - keep scanning on bad files
            errors.append((str(xml_path), str(error)))

    # Write JSON catalog (sorted for stable diffs).
    catalog_sorted = {name: catalog[name] for name in sorted(catalog)}
    CATALOG_JSON.write_text(json.dumps(catalog_sorted, indent=2, ensure_ascii=False), encoding="utf-8")

    # Write a flat index CSV for quick browsing.
    with INDEX_CSV.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "component",
                "role",
                "family",
                "startable",
                "flow_in",
                "flow_out",
                "param_count",
                "status",
                "version",
                "plugin",
            ]
        )
        for name in sorted(catalog):
            c = catalog[name]
            writer.writerow(
                [
                    c["name"],
                    c["role"],
                    "|".join(c["families"]),
                    c["startable"],
                    c["flow_max_input"],
                    c["flow_max_output"],
                    len(c["parameters"]),
                    c["status"],
                    c["version"],
                    c["plugin"],
                ]
            )

    # Summary
    by_role = {}
    for c in catalog.values():
        by_role[c["role"]] = by_role.get(c["role"], 0) + 1

    print("-" * 70)
    print(f"Components catalogued   : {len(catalog)}")
    for role in sorted(by_role):
        print(f"  {role:10s}: {by_role[role]}")
    if errors:
        print(f"Parse errors (skipped)  : {len(errors)}")
        for path, err in errors[:5]:
            print(f"  {path}: {err}")
    print(f"Catalog JSON            : {CATALOG_JSON}")
    print(f"Index CSV               : {INDEX_CSV}")


if __name__ == "__main__":
    main()
