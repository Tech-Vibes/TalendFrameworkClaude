"""Unit tests for environment/secret resolution and config validation."""

import pytest

import framework_paths as fp
import validate_config

# --- ${ENV} secret interpolation ------------------------------------------


def test_expand_env_uses_environment(monkeypatch):
    monkeypatch.setenv("DB_PASS", "s3cret")
    assert fp.expand_env("pre-${DB_PASS}-post") == "pre-s3cret-post"


def test_expand_env_default_when_unset(monkeypatch):
    monkeypatch.delenv("MISSING_HOST", raising=False)
    assert fp.expand_env("${MISSING_HOST:-localhost}") == "localhost"


def test_expand_env_missing_required_raises(monkeypatch):
    monkeypatch.delenv("NO_SUCH_VAR", raising=False)
    with pytest.raises(fp.ConfigError):
        fp.expand_env("${NO_SUCH_VAR}")


def test_expand_env_passes_non_strings():
    assert fp.expand_env(123) == 123
    assert fp.expand_env(None) is None


# --- config validation -----------------------------------------------------


def test_validate_preset_missing_required_field():
    cfg = {"job": "X", "preset": "db_to_file", "from": {"connection": "sqlite"}}  # no table
    errors = validate_config.validate(cfg)
    assert errors and any("table" in e for e in errors)


def test_validate_unknown_preset():
    errors = validate_config.validate({"job": "X", "preset": "nope", "from": {}, "to": {}})
    assert errors


def test_validate_ok_for_minimal_db_to_file():
    cfg = {"job": "X", "preset": "db_to_file", "from": {"connection": "sqlite", "table": "Album"}, "to": {}}
    assert validate_config.validate(cfg) == []
