"""Unit tests for the CSV registry mapping and the enabled flag semantics."""

import generate_jobs_generic as g
import jobs_registry as reg

# --- enabled flag tri-state + gate ----------------------------------------


def test_enabled_value_tristate():
    assert g._enabled_value({"enabled": True}) is True
    assert g._enabled_value({"enabled": "y"}) is True
    assert g._enabled_value({"enabled": "no"}) is False
    assert g._enabled_value({}) is None


def test_should_generate_default_mode():
    # default: build unless explicitly disabled
    assert g._should_generate({}, enabled_only=False) is True
    assert g._should_generate({"enabled": False}, enabled_only=False) is False


def test_should_generate_enabled_only_master_switch():
    # --enabled-only: build ONLY explicitly-enabled
    assert g._should_generate({"enabled": True}, enabled_only=True) is True
    assert g._should_generate({}, enabled_only=True) is False
    assert g._should_generate({"enabled": False}, enabled_only=True) is False


# --- CSV row -> config -----------------------------------------------------


def test_row_to_cfg_maps_from_to_and_enabled():
    row = {
        "job": "J",
        "preset": "db_to_db",
        "enabled": "n",
        "from_connection": "sqlite",
        "from_table": "Genre",
        "to_connection": "sqlite",
        "to_table": "Genre_copy",
        "to_table_action": "CREATE",
        "commit_every": "5000",
    }
    cfg = reg.row_to_cfg(row)
    assert cfg["job"] == "J"
    assert cfg["enabled"] is False
    assert cfg["from"] == {"connection": "sqlite", "table": "Genre"}
    assert cfg["to"]["table_action"] == "CREATE"
    assert cfg["options"]["runtime"]["commitEvery"] == 5000


def test_row_to_cfg_blank_cells_omitted():
    row = {
        "job": "J",
        "preset": "db_to_file",
        "from_connection": "sqlite",
        "from_table": "Album",
        "to_path": "",
        "reconcile": "",
    }
    cfg = reg.row_to_cfg(row)
    assert "path" not in cfg["to"]
    assert "options" not in cfg
