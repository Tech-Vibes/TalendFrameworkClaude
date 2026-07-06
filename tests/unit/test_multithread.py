"""Unit tests for the job-level multi-thread execution flag (Job > Extra)."""

import talend_job_builder as tjb

_PARAMS = (
    '<elementParameter field="CHECK" name="MULTI_THREAD_EXECATION" value="false"/>\n'
    '<elementParameter field="TEXT" name="PARALLELIZE_UNIT_SIZE" value="25000"/>'
)


def test_unset_leaves_defaults():
    # No multi_thread key -> harvested/golden default is untouched.
    assert tjb._set_job_multithread(_PARAMS, {}) == _PARAMS


def test_true_flips_flag():
    out = tjb._set_job_multithread(_PARAMS, {"multi_thread": True})
    assert 'name="MULTI_THREAD_EXECATION" value="true"' in out
    # Unit size unchanged when not asked for.
    assert 'name="PARALLELIZE_UNIT_SIZE" value="25000"' in out


def test_false_and_string_forms():
    assert 'value="false"' in tjb._set_job_multithread(_PARAMS, {"multi_thread": False})
    assert 'MULTI_THREAD_EXECATION" value="true"' in tjb._set_job_multithread(
        _PARAMS, {"multi_thread": "yes"}
    )
    assert 'MULTI_THREAD_EXECATION" value="false"' in tjb._set_job_multithread(
        _PARAMS, {"multi_thread": "off"}
    )


def test_parallelize_unit_size_override():
    out = tjb._set_job_multithread(_PARAMS, {"multi_thread": True, "parallelize_unit_size": 50000})
    assert 'name="PARALLELIZE_UNIT_SIZE" value="50000"' in out
