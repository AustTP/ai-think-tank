"""ELI-42 host-count tiebreak tests: the `hosts` stamp from the union
dialing catalog, the _host_preferred_order reorder (a single-host cheapest
qualifier yields to a multi-host qualifier within TIER_HOST_PREMIUM), the
shared _tier_walk_order composition with the BP-63 speed reorder, and the
fallback chain leading with a redundant leg. No network, no live db.

Run: python3 world/tests/core/test_tier_host_tiebreak.py
"""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='think-tank-host-tie-')
    _PATCHER = unittest.mock.patch.object(serve, 'DB_PATH', os.path.join(_TMP, 'test.db'))
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _cands(*specs):
    out = []
    for mid, price, hosts in specs:
        out.append({'id': mid, 'price': price, 'hosts': list(hosts)})
    return out


class UnionHostStamps(unittest.TestCase):
    def setUp(self):
        # conftest's _provider_catalogs_offline trims the registry to
        # openrouter-only; these tests need the providers they feed.
        self._saved = serve.PROVIDER_CATALOGS

    def tearDown(self):
        serve.PROVIDER_CATALOGS = self._saved

    def test_multi_provider_listing_stamps_hosts(self):
        serve.PROVIDER_CATALOGS = {'openrouter': None, 'straitly': None,
                                   'nous': None}
        per_provider = {
            'openrouter': [{'id': 'x/m', 'pricing': {'prompt': 1.0, 'completion': 2.0}}],
            'straitly': [{'id': 'x/m', 'pricing': {'prompt': 0.5, 'completion': 1.0}}],
            'nous': [{'id': 'y/m', 'pricing': {'prompt': 1.0, 'completion': 1.0}}],
        }
        out = serve._union_dialing_catalog(per_provider)
        by_id = {m['id']: m for m in out}
        self.assertEqual(by_id['x/m']['hosts'], ['openrouter', 'straitly'])
        self.assertEqual(by_id['x/m']['_dial_provider'], 'straitly')  # cheapest wins
        self.assertEqual(by_id['y/m']['hosts'], ['nous'])

    def test_unparseable_price_still_counts_as_a_host(self):
        serve.PROVIDER_CATALOGS = {'openrouter': None, 'straitly': None}
        per_provider = {
            'openrouter': [{'id': 'x/m', 'pricing': {'prompt': 1.0, 'completion': 1.0}}],
            'straitly': [{'id': 'x/m', 'pricing': {}}],
        }
        out = serve._union_dialing_catalog(per_provider)
        self.assertEqual(out[0]['hosts'], ['openrouter', 'straitly'])


class HostPreferredOrder(unittest.TestCase):
    def test_single_host_cheapest_yields_to_multi_host_within_premium(self):
        quals = _cands(('solo', 1.0, ['openrouter']),
                       ('redundant', 1.2, ['openrouter', 'straitly']))
        out = serve._host_preferred_order(quals)
        self.assertEqual([m['id'] for m in out], ['redundant', 'solo'])

    def test_multi_host_beyond_premium_does_not_lead(self):
        quals = _cands(('solo', 1.0, ['openrouter']),
                       ('redundant', 1.3, ['openrouter', 'straitly']))
        out = serve._host_preferred_order(quals)
        self.assertEqual([m['id'] for m in out], ['solo', 'redundant'])

    def test_multi_host_cheapest_never_moves(self):
        quals = _cands(('redundant', 1.0, ['openrouter', 'straitly']),
                       ('solo', 1.1, ['nous']))
        out = serve._host_preferred_order(quals)
        self.assertEqual([m['id'] for m in out], ['redundant', 'solo'])

    def test_all_single_host_keeps_price_order(self):
        quals = _cands(('a', 1.0, ['openrouter']), ('b', 1.2, ['nous']))
        self.assertEqual(serve._host_preferred_order(quals), quals)

    def test_legacy_candidates_without_hosts_pass_through(self):
        quals = [{'id': 'a', 'price': 1.0}, {'id': 'b', 'price': 1.1}]
        self.assertEqual(serve._host_preferred_order(quals), quals)


class TierWalkOrder(unittest.TestCase):
    def tearDown(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM model_latency_samples')

    def test_host_tiebreak_applies_on_top_of_speed_order(self):
        # coding is a speed band: with latency data the speed reorder leads
        # the walk, and the host tiebreak is inert while the leader is
        # multi-host -- beyond-parity qualifiers keep price order.
        quals = _cands(('cheap-slow', 1.0, ['openrouter']),
                       ('mid-multi', 1.2, ['openrouter', 'straitly']),
                       ('fast-multi', 1.1, ['straitly', 'nous']))
        with serve._db() as conn:
            for i in range(serve.MODEL_LATENCY_MIN_SAMPLES):
                conn.execute(
                    'INSERT INTO model_latency_samples (model, ts, duration_ms) '
                    'VALUES (?, ?, ?)', ('fast-multi', serve.time.time() - i, 100.0))
        out = serve._tier_walk_order(quals, 'coding')
        self.assertEqual([m['id'] for m in out],
                         ['fast-multi', 'cheap-slow', 'mid-multi'])

    def test_host_tiebreak_overrides_speed_when_leader_is_single_host(self):
        quals = _cands(('cheap', 1.0, ['openrouter']),
                       ('fast-solo', 1.05, ['nous']),
                       ('multi', 1.2, ['openrouter', 'straitly']))
        with serve._db() as conn:
            for i in range(serve.MODEL_LATENCY_MIN_SAMPLES):
                conn.execute(
                    'INSERT INTO model_latency_samples (model, ts, duration_ms) '
                    'VALUES (?, ?, ?)', ('fast-solo', serve.time.time() - i, 100.0))
        out = serve._tier_walk_order(quals, 'coding')
        # speed reorder leads with fast-solo, then the host tiebreak pulls
        # the multi-host qualifier (within 25% of the leader's price) ahead.
        self.assertEqual([m['id'] for m in out],
                         ['multi', 'fast-solo', 'cheap'])

    def test_non_speed_band_gets_price_then_host(self):
        quals = _cands(('solo', 1.0, ['openrouter']),
                       ('multi', 1.1, ['openrouter', 'straitly']))
        out = serve._tier_walk_order(quals, 'mid')
        self.assertEqual([m['id'] for m in out], ['multi', 'solo'])

    def test_same_members_never_added_or_dropped(self):
        quals = _cands(('solo', 1.0, ['openrouter']),
                       ('multi', 1.05, ['openrouter', 'straitly']),
                       ('other', 2.0, ['nous']))
        out = serve._tier_walk_order(quals, 'low')
        self.assertEqual(sorted(m['id'] for m in out), ['multi', 'other', 'solo'])


if __name__ == '__main__':
    unittest.main()
