"""Coverage for the widened free-model discovery watch (2026-12-14).

Discovery now reads the union provider catalog (every dialing provider's
zero-priced rows from model_provider_catalog, provider-tagged) instead of
only the OpenRouter catalog. Baselines migrate silently: the pre-union file
held plain OpenRouter ids, which are re-keyed under 'openrouter:' and merged
with the other providers' current free offerings WITHOUT announcing them --
only appearances after the baseline are news.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve


class DiscoveryIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='tt-freemodelD-')
        self._cm = unittest.mock.patch.multiple(
            serve,
            DB_PATH=os.path.join(self.tmp, 'test.db'),
            THINK_TANK_DIR=self.tmp,
            WATCH_FREE_MODELS_PATH=os.path.join(self.tmp, 'watches_free_models.json'),
        )
        self._cm.start()
        serve.init_db()
        self._announced = []
        self._log = unittest.mock.patch.object(
            serve, 'log_action',
            side_effect=lambda _actor, action, details, **kw:
                self._announced.append((action, details)))
        self._log.start()

    def tearDown(self):
        self._log.stop()
        self._cm.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _catalog_rows(self, rows):
        ctx = unittest.mock.MagicMock()
        ctx.__enter__.return_value.execute.return_value.fetchall.return_value = rows
        return ctx

    def _run(self, rows):
        # conftest's _provider_catalogs_offline trims PROVIDER_CATALOGS to
        # openrouter-only for every test (keeps catalog sync network-free).
        # The baseline-tagging check reads that registry's keys, so re-add
        # the providers these rows name (conftest's documented escape
        # hatch); the autouse fixture restores the full registry after.
        serve.PROVIDER_CATALOGS = {
            **serve.PROVIDER_CATALOGS, **{p: None for p, _ in rows}}
        with unittest.mock.patch.object(serve, '_db', return_value=self._catalog_rows(rows)):
            return serve._free_model_discovery_once()


class UnionDiscovery(DiscoveryIsolation):
    def test_first_run_baselines_silently(self):
        rows = [('openrouter', 'z-ai/glm-5.3:free'), ('nous', 'meituan/longcat-2.5:free')]
        self.assertEqual(self._run(rows), [])
        saved = json.load(open(serve.WATCH_FREE_MODELS_PATH))
        self.assertEqual(saved['seen'], [
            'nous:meituan/longcat-2.5:free', 'openrouter:z-ai/glm-5.3:free'])
        self.assertEqual(saved['new'], [])
        self.assertEqual(self._announced, [])

    def test_new_free_model_on_a_second_provider_is_announced(self):
        self._run([('nous', 'meituan/longcat-2.5:free')])
        fresh = self._run([('nous', 'meituan/longcat-2.5:free'),
                           ('cheaperinference', 'some/new-flash')])
        self.assertEqual(fresh, ['cheaperinference:some/new-flash'])
        actions = [a for a, _ in self._announced]
        self.assertIn('free_model_discovered', actions)

    def test_same_model_free_on_two_vendors_tracks_independently(self):
        self._run([('openrouter', 'x/flash:free')])
        fresh = self._run([('openrouter', 'x/flash:free'),
                           ('martllm', 'x/flash')])
        self.assertEqual(fresh, ['martllm:x/flash'])

    def test_removed_then_returning_free_model_reannounces(self):
        self._run([('nous', 'gone/1'), ('nous', 'stay/2')])
        # Vendor dropped gone/1 while stay/2 remains: a real removal, not a
        # failed fetch -- the baseline shrinks and the drop is surfaced.
        self._run([('nous', 'stay/2')])
        saved = json.load(open(serve.WATCH_FREE_MODELS_PATH))
        self.assertEqual(saved['gone'], ['nous:gone/1'])
        self.assertNotIn('nous:gone/1', saved['seen'])
        # ...and its return IS announced again.
        fresh = self._run([('nous', 'gone/1'), ('nous', 'stay/2')])
        self.assertEqual(fresh, ['nous:gone/1'])


class BaselineMigration(DiscoveryIsolation):
    def _write_legacy_baseline(self, plain_ids):
        with open(serve.WATCH_FREE_MODELS_PATH, 'w') as fh:
            json.dump({'updatedAt': 1.0, 'seen': plain_ids, 'new': []}, fh)

    def test_legacy_openrouter_baseline_migrates_silently(self):
        self._write_legacy_baseline(['z-ai/glm-5.3:free', 'meta/llama-4:free'])
        rows = [('openrouter', 'z-ai/glm-5.3:free'),
                ('straitly', 'freebie/flash'),
                ('nous', 'meituan/longcat-2.5:free')]
        # The migration pass announces NOTHING, even though straitly/nous
        # free models were never seen before.
        self.assertEqual(self._run(rows), [])
        saved = json.load(open(serve.WATCH_FREE_MODELS_PATH))
        self.assertIn('openrouter:z-ai/glm-5.3:free', saved['seen'])
        self.assertIn('straitly:freebie/flash', saved['seen'])
        self.assertEqual(saved['new'], [])
        # ...and a genuinely new appearance after the migration IS announced.
        fresh = self._run(rows + [('martllm', 'brand/new:free')])
        self.assertEqual(fresh, ['martllm:brand/new:free'])

    def test_empty_db_is_not_a_baseline_reset(self):
        # A failed/empty catalog read must not become the baseline.
        self._run([('nous', 'keep/1')])
        self.assertEqual(self._run([]), [])
        saved = json.load(open(serve.WATCH_FREE_MODELS_PATH))
        self.assertIn('nous:keep/1', saved['seen'])


if __name__ == '__main__':
    unittest.main()
