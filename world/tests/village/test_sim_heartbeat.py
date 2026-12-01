"""External sim heartbeat: the sim writes it, the out-of-process checker reads it."""
import importlib.util
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim  # noqa: E402

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
_spec = importlib.util.spec_from_file_location(
    'sim_liveness', os.path.join(_ROOT, 'scripts', 'sim_liveness.py'))
sim_liveness = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sim_liveness)


def test_write_sim_heartbeat_writes_atomic_json(tmp_path, monkeypatch):
    path = tmp_path / 'hb.json'
    monkeypatch.setenv('THINK_TANK_SIM_HEARTBEAT', str(path))
    sim._write_sim_heartbeat({'sim': {'tick': 42}, '_tickPhase': {'phase': 'old'}},
                             'completion_recovery')
    data = json.loads(path.read_text(encoding='utf-8'))
    assert data['tick'] == 42
    assert data['phase'] == 'completion_recovery'
    assert isinstance(data['heartbeat'], (int, float))
    assert data['pid'] == os.getpid()
    assert list(tmp_path.glob('.sim-heartbeat-*')) == []


def test_heartbeat_is_fresh(tmp_path):
    path = tmp_path / 'hb.json'
    now = time.time()
    path.write_text(json.dumps({'heartbeat': now - 10, 'tick': 7}), encoding='utf-8')
    fresh, detail = sim_liveness.heartbeat_is_fresh(str(path), 300, now=now)
    assert fresh is True
    assert 'fresh' in detail


def test_heartbeat_stale_missing_and_malformed(tmp_path):
    now = time.time()
    path = tmp_path / 'hb.json'
    path.write_text(json.dumps({'heartbeat': now - 900, 'tick': 7}), encoding='utf-8')
    assert sim_liveness.heartbeat_is_fresh(str(path), 300, now=now)[0] is False
    assert sim_liveness.heartbeat_is_fresh(str(tmp_path / 'absent.json'), 300, now=now)[0] is False
    path.write_text('{not json', encoding='utf-8')
    assert sim_liveness.heartbeat_is_fresh(str(path), 300, now=now)[0] is False
    path.write_text(json.dumps({'heartbeat': now + 60}), encoding='utf-8')
    assert sim_liveness.heartbeat_is_fresh(str(path), 300, now=now)[0] is False
