"""Secrets never enter the transcript (OpenBot discipline, 2026-12-01).

The durable trails -- action_log details, decision_tape prompt/raw,
confirmation proposals' stored args -- record that a secret was present and
how long it was, never what it said. Covers the shared pattern set, the three
trail chokepoints, and the memory-write filter's compatibility.
"""
import json
import os
import sys
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402
import agents.memory as memory  # noqa: E402
from core.secret_redact import redact, redact_deep  # noqa: E402
import core.confirmations as confirmations  # noqa: E402

MARTLLM_KEY = 'ull_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4'      # ull_ + 28 chars
OPENROUTER_KEY = 'sk-or-v1-' + 'a' * 24


class PatternTests(unittest.TestCase):
    def test_marketplace_key_prefixes_redact(self):
        for secret in (MARTLLM_KEY,
                       'deeprelay_live_' + 'Z' * 24,
                       'sk-nous-' + 'N' * 20):
            out = redact(f'curl -H "Authorization: Bearer {secret}"')
            self.assertNotIn(secret, out)
            self.assertIn('[REDACTED:', out)
            self.assertIn(f'len{len(secret)}', out)

    def test_provider_and_token_shapes_redact(self):
        cases = [
            (OPENROUTER_KEY, 'SK_KEY'),
            ('ghp_' + 'g' * 30, 'GIT_TOKEN'),
            ('AKIAIOSFODNN7EXAMPLE', 'AWS_KEY'),
            ('eyJhbG.eyJhbG.sig', 'JWT'),
            ('password is hunter2!', 'PASSWORD_STATEMENT'),
            ('postgres://u:pwd=p4ss@host/db', 'CONN_STRING'),
            ('my api_key: abcd1234efgh5678', 'API_KEY'),
            ('-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----',
             'PRIVATE_KEY_BLOCK'),
        ]
        for text, kind in cases:
            out = redact(text)
            self.assertNotIn('hunter2', out)
            self.assertIn(f'[REDACTED:{kind}:', out)

    def test_length_marker_records_original_size_not_content(self):
        out = redact(f'key={MARTLLM_KEY} tail')
        self.assertIn(f'len{len(MARTLLK := MARTLLM_KEY)}', out)
        # The marker is exactly [REDACTED:<TYPE>:len<N>].
        self.assertIn(f'[REDACTED:MARTLLM_KEY:len{len(MARTLLM_KEY)}]', out)

    def test_plain_text_is_untouched(self):
        benign = 'reset the password reset flow; the API key rotation failed'
        self.assertEqual(redact(benign), benign)

    def test_redact_deep_walks_every_leaf_and_keeps_keys(self):
        obj = {'command': f'curl -H "Authorization: Bearer {MARTLLM_KEY}"',
               'nested': ['plain', {'deep': f'token sk-or-v1-{"z" * 24}'}],
               'count': 3, 'none': None}
        out = redact_deep(obj)
        self.assertNotIn(MARTLLM_KEY, json.dumps(out))
        # The marketplace prefix pattern (first in the tuple) wins over the
        # generic BEARER_TOKEN label.
        self.assertIn('[REDACTED:MARTLLM_KEY:', out['command'])
        self.assertIn('[REDACTED:SK_KEY:', out['nested'][1]['deep'])
        self.assertEqual(out['count'], 3)
        self.assertEqual(sorted(out), ['command', 'count', 'nested', 'none'])

    def test_non_string_input_passes_through(self):
        self.assertEqual(redact(None), None)
        self.assertEqual(redact(42), 42)


class LogActionTrailTests(unittest.TestCase):
    def test_execute_command_stores_redacted_not_raw(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log WHERE action=?',
                         ('execute',))
        serve.log_action('theo', 'execute',
                         {'command': f'curl -H "Bearer {MARTLLM_KEY}" '
                                     'https://api.martllm.com/v1/models',
                          'decision': 'allowed'}, authorized=True)
        with serve._db() as conn:
            row = conn.execute(
                "SELECT details FROM action_log WHERE action='execute' "
                'ORDER BY id DESC LIMIT 1').fetchone()
        details = json.loads(row[0])
        self.assertNotIn(MARTLLM_KEY, row[0])
        self.assertIn('[REDACTED:MARTLLM_KEY:len', details['command'])
        self.assertEqual(details['decision'], 'allowed')

    def test_redaction_error_drops_details_but_keeps_the_row(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM action_log WHERE action=?',
                         ('redact_probe',))
        with unittest.mock.patch(
                'core.secret_redact.redact', side_effect=RuntimeError('boom')):
            serve.log_action('theo', 'redact_probe',
                             {'command': 'echo hi'}, authorized=True)
        with serve._db() as conn:
            row = conn.execute(
                "SELECT agent_id, details FROM action_log WHERE action='redact_probe' "
                'ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(row[0], 'theo')
        self.assertEqual(json.loads(row[1]), {'redactionError': True})


class DecisionTapeTrailTests(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM decision_tape')

    def test_prompt_and_raw_store_redacted_with_intact_chain(self):
        serve._append_decision_tape(
            'grade', 'test-model',
            prompt=f'Review note quoting sk-or-v1-{"a" * 24}',
            criteria={'kind': 'tape-test'}, choice='approve', confidence=0.9,
            cost=0.01, raw=f'raw quoting {MARTLLM_KEY}', ok=True)
        with serve._db() as conn:
            row = conn.execute(
                'SELECT prompt, raw, hash FROM decision_tape '
                'ORDER BY id DESC LIMIT 1').fetchone()
        self.assertNotIn('sk-or-v1-', row[0])
        self.assertIn('[REDACTED:SK_KEY:len', row[0])
        self.assertNotIn(MARTLLM_KEY, row[1])
        # The chain verifies over the redacted bytes: the hash covered exactly
        # what was stored.
        ok, problems = serve._verify_decision_tape(limit=5)
        self.assertTrue(ok, problems)


class ConfirmationTrailTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        fd, path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        self._old_env = os.environ.get('CONFIRMATIONS_DB')
        os.environ['CONFIRMATIONS_DB'] = path
        self._path = path

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop('CONFIRMATIONS_DB', None)
        else:
            os.environ['CONFIRMATIONS_DB'] = self._old_env
        os.unlink(self._path)

    def test_proposed_args_store_redacted_command(self):
        item = confirmations.propose(
            'execute', {'sandboxId': 'sb-x'},
            {'command': f'curl -H "Bearer {MARTLLM_KEY}"', 'purpose': 'p'},
            actor='theo')
        stored = json.dumps(item['args'])
        self.assertNotIn(MARTLLM_KEY, stored)
        self.assertIn('[REDACTED:MARTLLM_KEY:len', stored)

    def test_gate_round_trip_hash_covers_redacted_args(self):
        from fastapi.responses import JSONResponse
        raw_args = {'command': f'echo {OPENROUTER_KEY}'}
        fake_serve = unittest.mock.MagicMock()
        fake_serve._load_env.return_value = {}
        fake_serve.JSONResponse = JSONResponse
        fake_serve.log_action = lambda *a, **k: None
        with unittest.mock.patch.object(confirmations, 'required',
                                        return_value=True), \
             unittest.mock.patch.object(confirmations, '_serve',
                                        return_value=fake_serve):
            resp, cid = confirmations.gate({}, 'theo', 'execute', {}, raw_args)
            # First call proposed (no confirmationId): 428 with a phrase.
            self.assertIsNone(cid)
            self.assertEqual(resp.status_code, 428)
            proposal_id = json.loads(resp.body)['confirmationId']
            confirmations.confirm(proposal_id, json.loads(resp.body)['phrase'],
                                  actor='player')
            # Second call carries the same RAW args; the stored hash was
            # computed over REDACTED args, so gate() must redact again before
            # assert_ready compares.
            resp2, cid2 = confirmations.gate(
                {'confirmationId': proposal_id}, 'theo', 'execute', {},
                dict(raw_args))
            self.assertIsNone(resp2)
            self.assertEqual(cid2, proposal_id)


class MemoryFilterCompatTests(unittest.TestCase):
    def test_memory_redaction_keeps_compact_marker(self):
        out = memory._redact_secrets(f'key is {MARTLLM_KEY} in the note')
        self.assertNotIn(MARTLLM_KEY, out)
        self.assertIn('[REDACTED:MARTLLM_KEY]', out)
        self.assertNotIn(':len', out)

    def test_memory_shares_the_pattern_set(self):
        self.assertIs(memory._CREDENTIAL_PATTERNS,
                      __import__('core.secret_redact',
                                 fromlist=['SECRET_PATTERNS']).SECRET_PATTERNS)


if __name__ == '__main__':
    unittest.main()
