"""Regression: --once must end the connector run even when the poll fails.

Live 2026-12-18, first mock smoke against the real tank: the middleware
was still eating /api/device/*, every poll raised URLError, and the
`continue` in the failure branch skipped the --once break -- the one-shot
smoke run looped forever instead of reporting and exiting.
"""
import argparse
import importlib.util
import os
import sys
import urllib.error

_SPEC = importlib.util.spec_from_file_location(
    'freefall_connector',
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), 'tools', 'freefall_connector.py'))
freefall_connector = importlib.util.module_from_spec(_SPEC)
sys.modules['freefall_connector'] = freefall_connector
_SPEC.loader.exec_module(freefall_connector)


def _args(**kw):
    base = {'tank': 'http://tank.invalid:8936', 'token': 't',
            'interval': 0.01, 'mock': True, 'freefall_cmd': 'true',
            'once': True}
    base.update(kw)
    return argparse.Namespace(**base)


def test_once_exits_when_poll_fails(monkeypatch, capsys):
    def boom(url, token, timeout=30):
        raise urllib.error.URLError('middleware says no')
    monkeypatch.setattr(freefall_connector, '_get', boom)
    freefall_connector.run(_args())
    out = capsys.readouterr().out
    assert 'poll failed' in out


def test_once_processes_pending_command(monkeypatch, capsys):
    def fake_get(url, token, timeout=30):
        assert '/api/device/poll' in url
        return {'commands': [{'id': 'cmd-1', 'kind': 'observe', 'payload': {}}]}

    posted = {}

    def fake_post(url, token, body, timeout=30):
        posted['url'], posted['body'] = url, body
        return {'ok': True, 'stored': 1}

    monkeypatch.setattr(freefall_connector, '_get', fake_get)
    monkeypatch.setattr(freefall_connector, '_post', fake_post)
    freefall_connector.run(_args())
    assert posted['url'].endswith('/api/device/results')
    result = posted['body']['results'][0]
    assert result['commandId'] == 'cmd-1' and result['ok'] is True
    assert result['payload']['text'].startswith('MOCK OBSERVATION')
    assert result['payload']['frame']['sha256']
