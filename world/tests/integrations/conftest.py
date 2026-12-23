"""Shared fixtures for the integrations test suite.

The disk-pressure guard (`_sandbox_dir_for` -> `_disk_pressure_ok`) stats
THINK_TANK_DIR, and these tests relocate it to a /tmp directory. /tmp is
a small volume on the test host (11.5 GiB observed 2026-12-23), so the
guard refuses sandbox provisioning that production (114.8 GiB on the
repo volume) would allow. The guard's own behavior is tested in
tests/server/test_attention_and_compaction.py; here it is pinned to a
healthy reading so the integration tests test the flows, not the host's
/tmp size.
"""
import pytest

import serve


@pytest.fixture(autouse=True)
def _no_disk_pressure(monkeypatch):
    monkeypatch.setattr(serve, '_disk_free_gib', lambda: 500.0, raising=False)
