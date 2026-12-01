"""External sim heartbeat: the sim writes it, the out-of-process checker reads it."""
import importlib.util
import json
import os
import subprocess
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
_prompt_spec = importlib.util.spec_from_file_location(
    'prompt_change_report', os.path.join(_ROOT, 'scripts', 'prompt_change_report.py'))
prompt_change_report = importlib.util.module_from_spec(_prompt_spec)
_prompt_spec.loader.exec_module(prompt_change_report)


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


def test_liveness_cli_fresh_stale_and_paused(tmp_path, capsys):
    path = tmp_path / 'hb.json'
    path.write_text(json.dumps({'heartbeat': time.time(), 'tick': 1}), encoding='utf-8')
    assert sim_liveness.main(['--heartbeat', str(path)]) == 0
    assert 'fresh' in capsys.readouterr().out
    path.write_text(json.dumps({'heartbeat': time.time() - 900}), encoding='utf-8')
    assert sim_liveness.main(['--heartbeat', str(path)]) == 2
    assert 'stale' in capsys.readouterr().err
    pause = tmp_path / 'pause'
    pause.touch()
    assert sim_liveness.main(['--heartbeat', str(path), '--pause-file', str(pause)]) == 0
    assert 'paused' in capsys.readouterr().out


def test_liveness_cli_restart_path(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'hb.json'
    path.write_text(json.dumps({'heartbeat': time.time() - 900}), encoding='utf-8')
    calls = []
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda *a, **k: calls.append((a, k)))
    assert sim_liveness.main(['--heartbeat', str(path), '--restart',
                              '--service', 'fake.service',
                              '--pause-file', str(tmp_path / 'absent')]) == 0
    assert calls[0][0][0] == ['systemctl', 'restart', 'fake.service']
    assert 'restarted' in capsys.readouterr().out
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda *a, **k: (_ for _ in ()).throw(OSError('no systemctl')))
    assert sim_liveness.main(['--heartbeat', str(path), '--restart',
                              '--pause-file', str(tmp_path / 'absent')]) == 1
    assert 'restart failed' in capsys.readouterr().err


def test_prompt_change_report_cli(monkeypatch, capsys):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, 'diff --git a/x b/x\n+prompt\n', '')

    monkeypatch.setattr(prompt_change_report.subprocess, 'run', fake_run)
    assert prompt_change_report.main(['--base', 'HEAD~1', '--head', 'HEAD',
                                      '--path', 'extra.py']) == 0
    assert '--unified=2' in calls[0]
    assert 'extra.py' in calls[0]
    assert 'eval' in capsys.readouterr().out
    monkeypatch.setattr(prompt_change_report.subprocess, 'run',
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, '', ''))
    assert prompt_change_report.main(['--base', 'HEAD~1']) == 0
    assert 'No model-facing text changed' in capsys.readouterr().out
