"""Unit tests for observability (manifest) and schema inference helpers."""

from datetime import datetime

import generate_jobs_generic as g
import obs

# --- run id + manifest tallies --------------------------------------------


def test_new_run_id_is_deterministic_for_fixed_time():
    t = datetime(2026, 1, 2, 3, 4, 5)
    rid = obs.new_run_id(t)
    assert rid.startswith("20260102_030405_")


def test_manifest_counts_by_status():
    t = datetime(2026, 1, 1, 0, 0, 0)
    m = obs.RunManifest("generate", run_id="rid1", env="dev", now=t)
    m.add_job("a", status="ok")
    m.add_job("b", status="failed", extra={"error": "boom"})
    m.add_job("c", status="skipped")
    d = m.to_dict(end=t)
    assert (d["total"], d["ok"], d["failed"], d["skipped"]) == (3, 1, 1, 1)
    assert d["environment"] == "dev"
    assert d["run_id"] == "rid1"


# --- type guessing from sample file values --------------------------------


def test_guess_type_integer_and_long():
    assert g.guess_type(["1", "2", "3"]) == "id_Integer"
    assert g.guess_type(["9999999999"]) == "id_Long"


def test_guess_type_boolean_decimal_string():
    assert g.guess_type(["true", "false"]) == "id_Boolean"
    assert g.guess_type(["1.5", "2.0"]) == "id_BigDecimal"
    assert g.guess_type(["x", "y"]) == "id_String"


def test_guess_type_empty_defaults_string():
    assert g.guess_type(["", None]) == "id_String"
