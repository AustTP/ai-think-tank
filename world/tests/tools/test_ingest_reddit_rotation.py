"""Tests for the rotation-retired Reddit ingest tool."""

import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from ingest_reddit import load_config, run  # noqa: E402

WORLD_DIR = Path(__file__).resolve().parents[2]


def _write(tmp_path, payload):
    config_path = tmp_path / "ingest_reddit.daily.json"
    config_path.write_text(payload, encoding="utf-8")
    return str(config_path)


def test_shipped_rotation_config_is_retired():
    config = load_config(str(WORLD_DIR / "tools" / "ingest_reddit.daily.json"))
    assert config["subs"] == []
    assert config["mode"] == "daily"


def test_retired_config_runs_as_noop(tmp_path):
    config_path = _write(tmp_path, '{"subs": [], "mode": "daily"}')

    def fail_fetch(sub):
        raise AssertionError("no fetch expected for retired rotation")

    assert run(config_path, fetch=fail_fetch) == {}


def test_run_counts_submissions_per_sub(tmp_path):
    config_path = _write(tmp_path, '{"subs": ["python"], "mode": "daily"}')

    def fake_fetch(sub):
        assert sub == "python"
        return {"data": {"children": [1, 2, 3]}}

    assert run(config_path, fetch=fake_fetch) == {"python": 3}


def test_load_config_defaults(tmp_path):
    config_path = _write(tmp_path, '{"subs": ["news"]}')
    config = load_config(config_path)
    assert config == {"subs": ["news"], "mode": "daily"}


def test_load_config_rejects_bad_mode(tmp_path):
    config_path = _write(tmp_path, '{"subs": [], "mode": "hourly"}')
    with pytest.raises(ValueError):
        load_config(config_path)


def test_load_config_rejects_non_list_subs(tmp_path):
    config_path = _write(tmp_path, '{"subs": "python"}')
    with pytest.raises(ValueError):
        load_config(config_path)


def test_load_config_rejects_non_object(tmp_path):
    config_path = _write(tmp_path, "[]")
    with pytest.raises(ValueError):
        load_config(config_path)
