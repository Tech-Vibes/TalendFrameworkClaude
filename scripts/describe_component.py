"""
Describe a component's settable options
=======================================
Lists every parameter a component exposes (the `settings` you can put in a job
config), with its field type, default, and — for list fields — the valid option
names. Use it to discover what to control per component.

  python scripts/describe_component.py tFileInputDelimited
  python scripts/describe_component.py tFileOutputParquet --all   # include advanced/hidden
"""

import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CATALOG = BASE / "metadata" / "component_catalog.json"


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show_all = "--all" in sys.argv
    if not args:
        sys.exit("usage: python scripts/describe_component.py <ComponentName> [--all]")
    name = args[0]

    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    comp = cat.get(name)
    if not comp:
        hits = [n for n in cat if name.lower() in n.lower()][:20]
        sys.exit(f"'{name}' not found. Did you mean: {hits}")

    print(f"# {name}  (v{comp['version']}, kind hint: {comp['role']}, family: {'|'.join(comp['families'])})")
    print(f'# {len(comp["parameters"])} parameters — put any of these in the component\'s "settings"\n')
    print(f"{'PARAM (settings key)':28} {'FIELD':14} DEFAULT / OPTIONS")
    print("-" * 90)
    for p in comp["parameters"]:
        if not show_all and (not p.get("show", True) or p.get("advanced")):
            continue
        field = p["field"]
        if p.get("items"):
            opts = "|".join(i["name"] for i in p["items"])
            extra = f"options: {opts}" + (
                f"  (default {p['items_default']})" if p.get("items_default") else ""
            )
        else:
            extra = repr(p["default"]) if p["default"] != "" else ""
        if p.get("show_if"):
            extra += f"   [shown if {p['show_if']}]"
        print(f"{p['name']:28} {field:14} {extra}")

    if comp.get("returns"):
        print("\nReturns (globalMap):", ", ".join(r["name"] for r in comp["returns"]))


if __name__ == "__main__":
    main()
