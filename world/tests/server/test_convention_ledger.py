"""Convention ledger tests (2026-12-20): rejection notes distill to durable
rules, dedupe by fingerprint, bump on repeat, filter infra-shaped notes,
and render into a bounded coding-prompt block."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve


class ConventionLedger(unittest.TestCase):
    def setUp(self):
        serve._ensure_convention_ledger_table()
        with serve._db() as conn:
            conn.execute('DELETE FROM convention_ledger')

    def _record(self, note, author=None):
        return serve.convention_ledger_record(note, author)

    def test_canned_signature_rules(self):
        note = ('the model did not return an executable shell command after '
                '2 correction(s); existing workspace preserved. task-42197')
        fp = self._record(note, 'clara')
        self.assertTrue(fp)
        with serve._db() as conn:
            rule = conn.execute('SELECT rule FROM convention_ledger '
                                'WHERE fingerprint = ?', (fp,)).fetchone()[0]
        self.assertIn('exactly ONE shell command', rule)

    def test_tool_code_rules(self):
        note = ('red pipeline: bandit B404 world/tools/x.py:12: '
                'import subprocess; bandit fails without it')
        fp = self._record(note, 'julian')
        with serve._db() as conn:
            rule = conn.execute('SELECT rule FROM convention_ledger '
                                'WHERE fingerprint = ?', (fp,)).fetchone()[0]
        self.assertIn('B404', rule)
        self.assertIn('subprocess', rule)

    def test_repeat_bumps_count_and_dedupes(self):
        note = 'red pipeline: bandit B404 tools/a.py import subprocess'
        fp1 = self._record(note, 'julian')
        fp2 = self._record(note.replace('a.py', 'b.py'), 'louis')
        self.assertEqual(fp1, fp2)
        with serve._db() as conn:
            count, authors = conn.execute(
                'SELECT count, authors FROM convention_ledger '
                'WHERE fingerprint = ?', (fp1,)).fetchone()
        self.assertEqual(count, 2)
        self.assertIn('julian', authors)
        self.assertIn('louis', authors)

    def test_infra_notes_never_recorded(self):
        self.assertIsNone(self._record(
            'the model call failed or returned nothing '
            '(infrastructure error, retried once)', 'maya'))
        with serve._db() as conn:
            n = conn.execute('SELECT COUNT(*) FROM '
                             'convention_ledger').fetchone()[0]
        self.assertEqual(n, 0)

    def test_context_renders_and_caps(self):
        for i in range(14):
            self._record(f'red pipeline: bandit B40{i:02d} tools/f{i}.py '
                         'import subprocess')
        ctx = serve.convention_ledger_context()
        self.assertTrue(ctx.startswith('CONVENTIONS LEDGER'))
        lines = [l for l in ctx.splitlines() if l.startswith('- ')]
        self.assertLessEqual(len(lines), 10)
        self.assertLessEqual(len(ctx), 1000)

    def test_backfill_mines_action_log(self):
        # Seed a fake reject row, then run the backfill.
        with serve._db() as conn:
            conn.execute(
                "INSERT INTO action_log (ts, agent_id, action, details) "
                "VALUES (?, 'system', 'quality_gate_reject', ?)",
                (serve.time.time(),
                 '{"taskId": "task-9", "author": "ruth", '
                 '"note": "red pipeline: flake8 E501 tools/x.py line too long",'
                 ' "redPipelineEscaped": false}'))
        written = serve.convention_ledger_backfill(days=7)
        self.assertGreaterEqual(written, 1)
        with serve._db() as conn:
            n = conn.execute(
                "SELECT COUNT(*) FROM convention_ledger WHERE rule LIKE "
                "'%length limit%'").fetchone()[0]
        self.assertEqual(n, 1)


if __name__ == '__main__':
    unittest.main()
