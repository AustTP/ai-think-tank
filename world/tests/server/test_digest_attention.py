"""Digest attention ledger (425, 2026-12-17): concentration flags surface
not only in the per-scan digest file but as digest_attention action rows, so
the trend is queryable without reopening every digest file."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402


def _run_digest(pod_lines, participation_lines):
    """Run one digest write with the two line-producers stubbed to the given
    outputs and one internal-signal row so the quiet-window gate does not
    short-circuit before the attention hook runs. Returns the list of
    log_action call argument tuples."""
    calls = []

    def execute(sql, *params):
        m = mock.MagicMock()
        if 'SELECT ts, action, details' in sql:
            m.fetchall.return_value = [(1799999400.0, 'zz_internal_kind', '{}')]
        else:
            m.fetchall.return_value = []
        return m

    conn = mock.MagicMock()
    conn.execute.side_effect = execute
    fake_db = mock.MagicMock()
    fake_db.return_value.__enter__ = lambda s: conn
    fake_db.return_value.__exit__ = lambda s, *a: False
    with mock.patch.object(serve, '_db', fake_db), \
            mock.patch.object(serve, '_safe_library_path',
                              return_value='/tmp/digest-attention.md'), \
            mock.patch.object(serve, 'log_action',
                              side_effect=lambda *a, **k: calls.append(a)), \
            mock.patch.object(serve, '_pod_shop_lines',
                              return_value=pod_lines), \
            mock.patch.object(serve, '_participation_lines',
                              return_value=participation_lines), \
            mock.patch.object(serve.os.path, 'dirname',
                              return_value='/tmp'), \
            mock.patch('builtins.open', mock.mock_open()):
        serve.write_telegram_alert_digest(now=1800000000.0)
    return calls


class DigestAttentionTests(unittest.TestCase):
    def test_concentration_lines_become_attention_rows(self):
        pod = ['- CONCENTRATION: ada is 71% of the window\'s chat spend '
               '($0.5000 of $0.7000) -- worth a look before the budget latch '
               'fires']
        part = ['- CONCENTRATION: contribution is heavily unequal (Gini 0.62) '
                '-- an incentive-design signal, not an incident.']
        calls = _run_digest(pod, part)
        attention = [c for c in calls if c[1] == 'digest_attention']
        self.assertEqual(len(attention), 2)
        for _agent, action, details in attention:
            self.assertIn('CONCENTRATION', details['line'])
            self.assertLessEqual(len(details['line']), 300)

    def test_quiet_lines_log_no_attention_rows(self):
        calls = _run_digest(
            ['- ada: 3 done, $0.0100 chat spend ($0.0033/closed card)'],
            ['- 24h contributions: 41 actions across 9 agents',
             '- Gini: 0.31 (0 = everyone shares equally; top 20% of agents '
             'carried 41% of the work)'])
        self.assertEqual(
            [c for c in calls if c[1] == 'digest_attention'], [])


if __name__ == '__main__':
    unittest.main()
