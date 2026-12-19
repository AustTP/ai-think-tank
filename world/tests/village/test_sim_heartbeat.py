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
    # The boot-grace probe (systemctl show) runs first and fails open under
    # the stub; the restart call still lands.
    restarts = [c[0] for (c, _k) in calls if 'restart' in c[0]]
    assert restarts == [['systemctl', 'restart', 'fake.service']]
    assert 'restarted' in capsys.readouterr().out
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda *a, **k: (_ for _ in ()).throw(OSError('no systemctl')))
    assert sim_liveness.main(['--heartbeat', str(path), '--restart',
                              '--pause-file', str(tmp_path / 'absent')]) == 1
    assert 'restart failed' in capsys.readouterr().err


def test_service_age_s_reads_monotonic_clock(monkeypatch):
    def fake_run(cmd, **kwargs):
        assert 'ActiveEnterTimestampMonotonic' in cmd
        return subprocess.CompletedProcess(cmd, 0, '1500000500000\n', '')
    monkeypatch.setattr(sim_liveness.subprocess, 'run', fake_run)
    monkeypatch.setattr(sim_liveness.time, 'clock_gettime',
                        lambda clk: 1500900.5)
    assert sim_liveness.service_age_s('fake.service') == 900.0


def test_service_age_s_fails_open(monkeypatch):
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda *a, **k: (_ for _ in ()).throw(OSError('no systemd')))
    assert sim_liveness.service_age_s('fake.service') is None
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, '', ''))
    assert sim_liveness.service_age_s('fake.service') is None
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, '0\n', ''))
    assert sim_liveness.service_age_s('fake.service') is None
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, 'garbage\n', ''))
    assert sim_liveness.service_age_s('fake.service') is None


def test_boot_grace_skips_restart_for_a_recent_boot(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'hb.json'
    path.write_text(json.dumps({'heartbeat': time.time() - 900, 'tick': 7}),
                    encoding='utf-8')
    monkeypatch.setattr(sim_liveness, 'service_age_s', lambda svc: 120.0)
    restarts = []
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda cmd, **k: restarts.append(cmd)
                        or subprocess.CompletedProcess(cmd, 0))
    assert sim_liveness.main(['--heartbeat', str(path), '--restart',
                              '--pause-file', str(tmp_path / 'absent')]) == 0
    assert 'boot grace' in capsys.readouterr().out
    assert restarts == []


def test_boot_grace_disabled_restarts(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'hb.json'
    path.write_text(json.dumps({'heartbeat': time.time() - 900, 'tick': 7}),
                    encoding='utf-8')
    monkeypatch.setattr(sim_liveness, 'service_age_s', lambda svc: 120.0)
    restarts = []
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda cmd, **k: restarts.append(cmd)
                        or subprocess.CompletedProcess(cmd, 0))
    assert sim_liveness.main(['--heartbeat', str(path), '--restart',
                              '--boot-grace-s', '0',
                              '--pause-file', str(tmp_path / 'absent')]) == 0
    assert 'restarted' in capsys.readouterr().out
    assert restarts == [['systemctl', 'restart', 'think-tank.service']]


def test_boot_grace_expires_into_a_restart(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'hb.json'
    path.write_text(json.dumps({'heartbeat': time.time() - 900, 'tick': 7}),
                    encoding='utf-8')
    monkeypatch.setattr(sim_liveness, 'service_age_s', lambda svc: 1000.0)
    restarts = []
    monkeypatch.setattr(sim_liveness.subprocess, 'run',
                        lambda cmd, **k: restarts.append(cmd)
                        or subprocess.CompletedProcess(cmd, 0))
    assert sim_liveness.main(['--heartbeat', str(path), '--restart',
                              '--boot-grace-s', '900',
                              '--pause-file', str(tmp_path / 'absent')]) == 0
    assert restarts == [['systemctl', 'restart', 'think-tank.service']]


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
