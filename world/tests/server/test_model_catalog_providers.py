"""Multi-provider catalog sync tests (provider-agnostic model registry).

The catalog layer must not know OpenRouter's name outside the call
transport: each provider's raw slice lands in model_provider_catalog, the
canonical model_catalog row carries the CHEAPEST listing's price plus a
`providers` provenance list, purge only hits a model gone from EVERY
provider (its scores go with it), and a provider's own router product
(jev-router) never lands anywhere. The network, the real fetches and the
live think_tank.db are patched or redirected into a temp dir.

Run:
  cd /Users/poole86/ai-village-template/world
  python3 tests/server/test_model_catalog_providers.py
"""
import asyncio
import json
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
    _TMP = tempfile.mkdtemp(prefix='think-tank-provider-catalog-')
    _PATCHER = unittest.mock.patch.object(serve, 'DB_PATH', os.path.join(_TMP, 'test.db'))
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _clear():
    with serve._db() as conn:
        for table in ('model_provider_catalog', 'model_catalog',
                      'model_benchmark_scores', 'catalog_price_daily'):
            conn.execute(f'DELETE FROM {table}')


def _model(mid, prompt, completion, image=False, ctx=None, name=None):
    arch = {'input_modalities': ['image', 'text'] if image else ['text'],
            'output_modalities': ['text']}
    m = {'id': mid, 'name': name or mid,
         'pricing': {'prompt': str(prompt), 'completion': str(completion)},
         'architecture': arch}
    if ctx:
        m['context_length'] = ctx
    return m


def _stale():
    return serve.time.time() - serve.MODEL_TIER_REFRESH_INTERVAL_S - 10


class ProviderSliceRows(unittest.TestCase):
    """model_provider_catalog: one row per (provider, model_id), with each
    provider's grace purge scoped strictly to its own slice."""

    def setUp(self):
        _clear()

    def test_upsert_and_provider_scoped_grace_purge(self):
        stale = _stale()
        with serve._db() as conn:
            for provider in ('straitly', 'openrouter'):
                conn.execute(
                    'INSERT INTO model_provider_catalog (provider, model_id, name, context_length, prompt_price, completion_price, price_per_m, image_capable, last_seen) '
                    "VALUES (?, 'gone/old', 'Old', NULL, 1, 1, 2, 0, ?)",
                    (provider, stale))
        purged = serve._sync_provider_catalog_rows(
            'straitly', [_model('fresh/a', 1, 1, ctx=4096)])
        self.assertEqual(purged, 1)
        with serve._db() as conn:
            rows = conn.execute(
                'SELECT provider, model_id FROM model_provider_catalog '
                'ORDER BY provider, model_id').fetchall()
        # Only straitly's stale row died; openrouter's slice is untouched,
        # and the fresh model landed with its context length.
        self.assertEqual(rows, [('openrouter', 'gone/old'), ('straitly', 'fresh/a')])
        with serve._db() as conn:
            ctx = conn.execute(
                'SELECT context_length FROM model_provider_catalog '
                "WHERE provider = 'straitly' AND model_id = 'fresh/a'").fetchone()[0]
        self.assertEqual(ctx, 4096)

    def test_router_model_never_lands(self):
        purged = serve._sync_provider_catalog_rows(
            'straitly', [_model('jev-router', 1, 1)])
        with serve._db() as conn:
            rows = conn.execute('SELECT model_id FROM model_provider_catalog').fetchall()
        self.assertEqual(rows, [])
        self.assertEqual(purged, 0)

    def test_negative_price_never_lands_and_purges_a_stored_row(self):
        # ELI-41: typesafe/jev-router listed at -$2,000,000/M and the raw
        # slice landed in model_provider_catalog anyway. A negative listing
        # is never servable: it must not persist, and a previously stored
        # negative row (pre-clamp) is purged by this provider's grace sweep.
        stale = _stale()
        sane = _model('fresh/a', 1, 1)
        negative = _model('jev-router', -2000000, -2000000)
        purged = serve._sync_provider_catalog_rows(
            'straitly', [sane, negative])
        with serve._db() as conn:
            rows = conn.execute('SELECT model_id FROM model_provider_catalog').fetchall()
        self.assertEqual(rows, [('fresh/a',)])
        # the negative listing never entered `keep`, so a stale negative row
        # would be swept; here there was none to sweep, so nothing purged.
        self.assertEqual(purged, 0)
        # ...and a pre-clamp stored negative row is dropped on this cycle.
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO model_provider_catalog (provider, model_id, name, '
                'context_length, prompt_price, completion_price, price_per_m, '
                'image_capable, last_seen) '
                "VALUES (?, 'openrouter/auto', 'auto', NULL, -2, -2, -4000000, 0, ?)",
                ('openrouter', stale))
        serve._sync_provider_catalog_rows('openrouter', [sane])
        with serve._db() as conn:
            neg = conn.execute(
                'SELECT price_per_m FROM model_provider_catalog '
                "WHERE model_id = 'openrouter/auto'").fetchall()
        self.assertEqual(neg, [])


class MergeCatalogs(unittest.TestCase):
    """_merge_provider_catalogs: union by id, cheapest price wins, providers
    provenance, router models filtered, unparseable pricing excluded."""

    def setUp(self):
        _clear()

    def test_shared_id_takes_cheapest_price_and_records_providers(self):
        per = {
            'openrouter': [_model('z-ai/glm-5.3', 2, 2)],
            'straitly': [_model('z-ai/glm-5.3', 1, 1)],
        }
        union, keep = serve._merge_provider_catalogs(per)
        self.assertEqual(keep, {'z-ai/glm-5.3'})
        self.assertEqual(len(union), 1)
        entry = union[0]
        self.assertEqual(entry['providers'], ['openrouter', 'straitly'])
        self.assertEqual(float(entry['pricing']['prompt']), 1)

    def test_more_expensive_challenger_does_not_touch_pricing(self):
        per = {
            'openrouter': [_model('or/cheap', 1, 1)],
            'straitly': [_model('or/cheap', 9, 9)],
        }
        union, _keep = serve._merge_provider_catalogs(per)
        self.assertEqual(float(union[0]['pricing']['prompt']), 1)
        self.assertEqual(union[0]['providers'], ['openrouter', 'straitly'])

    def test_router_model_filtered_from_union(self):
        union, keep = serve._merge_provider_catalogs(
            {'straitly': [_model('jev-router', 1, 1)]})
        self.assertEqual((union, keep), ([], set()))

    def test_unparseable_pricing_excluded_from_keep(self):
        union, keep = serve._merge_provider_catalogs(
            {'straitly': [{'id': 'x/y', 'pricing': {}}]})
        self.assertEqual((union, keep), ([], set()))

    def test_negative_priced_listing_never_shadows_a_sane_one(self):
        # Vendor router/meta products list NEGATIVE prices (openrouter/auto
        # at -$2M/M). Cheapest-wins must never let one price the union: the
        # bucket filter's <= 0 check would then hide the model even though a
        # sane listing exists elsewhere (2026-11-29).
        per = {'openrouter': [_model('router/x', 1, 1)],
               'straitly': [_model('router/x', -2000000, -2000000)]}
        union, keep = serve._merge_provider_catalogs(per)
        self.assertEqual(len(union), 1)
        self.assertEqual(float(union[0]['pricing']['prompt']), 1)
        self.assertEqual(union[0]['providers'], ['openrouter', 'straitly'])

    def test_negative_only_listing_is_excluded(self):
        union, keep = serve._merge_provider_catalogs(
            {'openrouter': [_model('openrouter/auto', -2000000, -2000000)]})
        self.assertEqual((union, keep), ([], set()))

    def test_provider_outside_the_registry_is_not_dropped(self):
        # A registry trim must never silently drop a provider's slice.
        union, keep = serve._merge_provider_catalogs(
            {'newvendor': [_model('nv/m', 1, 1)]})
        self.assertEqual(keep, {'nv/m'})
        self.assertEqual(union[0]['providers'], ['newvendor'])


class CanonicalSync(unittest.TestCase):
    """model_catalog: cheapest canonical price + providers column, purge
    scoped to models gone from EVERY provider."""

    def setUp(self):
        _clear()

    def test_providers_column_and_cheapest_canonical_price(self):
        union = [_model('shared/m', 1, 1, name='Shared M')]
        union[0]['providers'] = ['openrouter', 'straitly']
        purged = serve._sync_model_catalog(union, keep_ids={'shared/m'})
        self.assertEqual(purged, 0)
        with serve._db() as conn:
            row = conn.execute(
                'SELECT prompt_price, price_per_m, providers FROM model_catalog '
                'WHERE model_id = ?', ('shared/m',)).fetchone()
        self.assertEqual(row[0], 1.0)
        self.assertEqual(row[1], 2_000_000.0)
        self.assertEqual(row[2], 'openrouter,straitly')

    def test_legacy_call_without_providers_keeps_row_provenance(self):
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO model_catalog (model_id, name, prompt_price, completion_price, price_per_m, image_capable, providers, first_seen, last_seen) '
                "VALUES ('or/kept', 'Kept', 5, 5, 10, 0, 'openrouter', 1, 1)")
        # Single-catalog legacy shape: no providers metadata on the entry.
        serve._sync_model_catalog([_model('or/kept', 6, 6)])
        with serve._db() as conn:
            row = conn.execute(
                'SELECT prompt_price, providers FROM model_catalog '
                "WHERE model_id = 'or/kept'").fetchone()
        self.assertEqual(row, (6.0, 'openrouter'))

    def test_purge_only_when_gone_from_every_provider(self):
        stale = _stale()
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO model_catalog (model_id, name, prompt_price, completion_price, price_per_m, image_capable, providers, first_seen, last_seen) '
                "VALUES ('or/only', 'OR Only', 1, 1, 2, 0, 'openrouter', ?, ?)",
                (stale, stale))
            conn.execute(
                'INSERT INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) '
                "VALUES ('or/only', 'intelligence_index', 50.0, 'u', 'aa', ?)",
                (stale,))
        # Only straitly still answers: or/only is gone from every provider.
        union, keep = serve._merge_provider_catalogs(
            {'straitly': [_model('straitly/only', 1, 1)]})
        purged = serve._sync_model_catalog(union, keep_ids=keep)
        with serve._db() as conn:
            left = {r[0] for r in conn.execute('SELECT model_id FROM model_catalog')}
            scores = conn.execute(
                'SELECT COUNT(*) FROM model_benchmark_scores').fetchone()[0]
        self.assertEqual(purged, 1)
        self.assertEqual(left, {'straitly/only'})
        self.assertEqual(scores, 0)

    def test_straitly_only_survivor_keeps_scores_and_provenance(self):
        union, keep = serve._merge_provider_catalogs(
            {'straitly': [_model('st/only', 1, 1)]})
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) '
                "VALUES ('st/only', 'intelligence_index', 61.3, 'u', 'aa', ?)",
                (_stale(),))
        serve._sync_model_catalog(union, keep_ids=keep)
        with serve._db() as conn:
            row = conn.execute(
                'SELECT score FROM model_benchmark_scores WHERE model_id = ?',
                ('st/only',)).fetchone()
            cat = conn.execute(
                'SELECT providers FROM model_catalog WHERE model_id = ?',
                ('st/only',)).fetchone()
        self.assertEqual(row[0], 61.3)
        self.assertEqual(cat[0], 'straitly')


class StraitlyFetcher(unittest.TestCase):
    """_fetch_straitly_catalog_sync: no key -> empty (fail-open per
    provider), key -> Bearer GET of the OpenRouter-shaped catalog, transport
    errors propagate (refresh catches them per provider)."""

    def test_missing_key_is_empty_not_error(self):
        with unittest.mock.patch.object(serve, '_load_env', return_value={}):
            self.assertEqual(serve._fetch_straitly_catalog_sync(), [])

    def test_keyed_fetch_reads_the_catalog(self):
        payload = json.dumps({'data': [_model('claude-opus-5-5', 5, 25)]}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return payload

        captured = {}

        def fake_urlopen(req, timeout=None):
            captured['url'] = req.full_url
            captured['auth'] = req.headers.get('Authorization')
            return Resp()

        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'STRAITLY_API_KEY': 'k'}), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        fake_urlopen):
            data = serve._fetch_straitly_catalog_sync()
        self.assertEqual([m['id'] for m in data], ['claude-opus-5-5'])
        self.assertEqual(captured['url'], 'https://api.straitly.ai/v1/models')
        self.assertEqual(captured['auth'], 'Bearer k')

    def test_fetch_failure_propagates_and_refresh_catches_it(self):
        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'STRAITLY_API_KEY': 'k'}), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        side_effect=OSError('boom')):
            with self.assertRaises(OSError):
                serve._fetch_straitly_catalog_sync()


class PurchaseFeeInflation(unittest.TestCase):
    """The credit-purchase fee (operator, 2026-12-14): openrouter and
    martllm charge a purchase fee on credit top-ups (both 5.5% published),
    so their catalog offerings carry the effective per-token price and the
    tier picks compare true cost. Free rows stay free; the env override
    retunes or disables (0) the fee without a restart."""

    def _fetch(self, wrapper, env, rows):
        payload = json.dumps({'data': rows}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return payload

        with unittest.mock.patch.object(
                serve, '_load_env', return_value=env), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        return_value=Resp()):
            return wrapper()

    def test_openrouter_rows_carry_the_card_fee(self):
        rows = [
            {'id': 'vendor/paid', 'context_length': 128000,
             'pricing': {'prompt': '0.000002', 'completion': '0.000004'}},
            {'id': 'vendor/free:free', 'context_length': 128000,
             'pricing': {'prompt': '0', 'completion': '0'}},
        ]
        data = self._fetch(serve._fetch_openrouter_catalog_sync,
                           {'OPENROUTER_API_KEY': ''}, rows)
        paid = data[0]
        # $2/M listed * 1.055 == $2.11/M effective (per-token 2.11e-6)
        self.assertAlmostEqual(float(paid['pricing']['prompt']),
                               2.11e-6, places=12)
        self.assertAlmostEqual(float(paid['pricing']['completion']),
                               4.22e-6, places=12)
        free = data[1]
        self.assertEqual(float(free['pricing']['prompt']), 0.0)
        self.assertEqual(float(free['pricing']['completion']), 0.0)

    def test_env_override_retunes_the_fee(self):
        rows = [{'id': 'vendor/paid',
                 'pricing': {'prompt': '0.000002', 'completion': '0.000004'}}]
        # 0 disables: the catalog returns to pure listed prices.
        data = self._fetch(serve._fetch_openrouter_catalog_sync,
                           {'OPENROUTER_PURCHASE_FEE_PCT': '0'}, rows)
        self.assertAlmostEqual(float(data[0]['pricing']['prompt']),
                               2e-6, places=12)
        # 10 overrides the published default.
        data = self._fetch(serve._fetch_openrouter_catalog_sync,
                           {'OPENROUTER_PURCHASE_FEE_PCT': '10'}, rows)
        self.assertAlmostEqual(float(data[0]['pricing']['prompt']),
                               2.2e-6, places=12)

    def test_martllm_rows_carry_the_purchase_fee(self):
        rows = [{'id': 'z-ai/glm-5.3-flash', 'type': 'chat',
                 'display_name': 'GLM', 'context_length': 128000,
                 'pricing': {'prompt': '0.0000001', 'completion': '0.0000004',
                             'unit': '1M tokens'},
                 'architecture': {'input_modalities': ['text'],
                                  'output_modalities': ['text']}}]
        data = self._fetch(serve._fetch_martllm_catalog_sync,
                           {'MARTLLM_API_KEY': 'k'}, rows)
        self.assertAlmostEqual(float(data[0]['pricing']['prompt']),
                               1.055e-7, places=14)
        self.assertAlmostEqual(float(data[0]['pricing']['completion']),
                               4.22e-7, places=14)

    def test_feeless_provider_wins_when_the_fee_erases_the_gap(self):
        # The point of the fee, seen through the real pipeline: the openrouter
        # FETCHER already multiplied its listed $0.90/M by 1.055 ($0.9495/M
        # effective) before the merge, so straitly's fee-free $0.93/M listing
        # -- 3% HIGHER listed than OpenRouter -- is the genuinely cheaper leg.
        listed = {
            'openrouter': [{'id': 'x/m', 'pricing': {'prompt': '0.0000009',
                                                     'completion': '0'}}],
            'straitly': [{'id': 'x/m', 'pricing': {'prompt': '0.00000093',
                                                   'completion': '0'}}],
        }
        union, _keep = serve._merge_provider_catalogs(listed)
        self.assertEqual(float(union[0]['pricing']['prompt']), 9e-7)
        # ...with the fee applied upstream, the winner flips to straitly.
        effective = {
            'openrouter': [{'id': 'x/m', 'pricing': {'prompt': '0.0000009495',
                                                     'completion': '0'}}],
            'straitly': [{'id': 'x/m', 'pricing': {'prompt': '0.00000093',
                                                   'completion': '0'}}],
        }
        union, _keep = serve._merge_provider_catalogs(effective)
        self.assertEqual(float(union[0]['pricing']['prompt']), 9.3e-7)
        self.assertEqual(union[0]['providers'], ['openrouter', 'straitly'])


def _dr_row(mid, cat='chat', prompt=132, completion=396, ctx=1048576,
            name=None):
    """A deeprelay-shaped catalog row: flat, chat tag on category,
    USD-cents-per-1M-token pricing."""
    row = {'id': f'deeprelay/{mid}', 'object': 'model',
           'owned_by': 'DeepSeek', 'name': name or mid.title(),
           'author': 'DeepSeek', 'category': cat, 'modality': cat,
           'tier': 'serverless',
           'pricing': {'currency': 'usd',
                       'input_per_1m_tokens_cents': prompt,
                       'output_per_1m_tokens_cents': completion}}
    if ctx:
        row['context_length'] = ctx
    return row


class DeeprelayFetcher(unittest.TestCase):
    """_fetch_deeprelay_catalog_sync: no key -> empty (fail-open), chat rows
    are found through the spec's type_path (rows carry no `type` field),
    non-chat and tagless rows are dropped, cents-per-million pricing scales
    to per-token, and name/context ride the spec paths."""

    def test_missing_key_is_empty_not_error(self):
        with unittest.mock.patch.object(serve, '_load_env', return_value={}):
            self.assertEqual(serve._fetch_deeprelay_catalog_sync(), [])

    def _fetch(self, rows):
        payload = json.dumps({'data': rows}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return payload

        captured = {}

        def fake_urlopen(req, timeout=None):
            captured['url'] = req.full_url
            captured['auth'] = req.headers.get('Authorization')
            return Resp()

        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'DEEPRELAY_API_KEY': 'k'}), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        fake_urlopen):
            data = serve._fetch_deeprelay_catalog_sync()
        return data, captured

    def test_chat_rows_translate_through_type_path(self):
        rows = [
            _dr_row('deepseek-v4-pro', name='DeepSeek V4 Pro 0813'),
            _dr_row('flux-image', cat='image', prompt=900, completion=900),
            _dr_row('veo-video', cat='video'),
        ]
        data, captured = self._fetch(rows)
        self.assertEqual(captured['url'], 'https://api.deeprelay.ai/v1/models')
        self.assertEqual(captured['auth'], 'Bearer k')
        self.assertEqual([m['id'] for m in data], ['deeprelay/deepseek-v4-pro'])
        entry = data[0]
        self.assertEqual(entry['name'], 'DeepSeek V4 Pro 0813')
        # 132 cents per 1M tokens -> 1.32e-6 per token.
        self.assertAlmostEqual(
            float(entry['pricing']['prompt']), 1.32e-6, places=12)
        self.assertAlmostEqual(
            float(entry['pricing']['completion']), 3.96e-6, places=12)
        self.assertEqual(entry['architecture']['input_modalities'], ['text'])
        self.assertEqual(entry['context_length'], 1048576)

    def test_rows_without_the_type_tag_are_dropped(self):
        row = _dr_row('tagless')
        del row['category']
        data, _captured = self._fetch([row])
        self.assertEqual(data, [])

    def test_non_dict_and_idless_rows_are_skipped(self):
        data, _captured = self._fetch(['nope', {'id': ''}, None])
        self.assertEqual(data, [])


class ProviderRegistries(unittest.TestCase):
    """The dialing side of the deeprelay integration: a transport entry, a
    cap constant, and a refresh-level check that the catalog registry can
    resolve the deeprelay fetcher by name. PROVIDER_CATALOGS is trimmed to
    openrouter by the offline conftest fixture, so registry membership for
    deeprelay is proven through the refresh path, not a dict read."""

    def test_deeprelay_transport_and_cap_registered(self):
        self.assertIn('deeprelay', serve.DIALING_PROVIDERS)
        entry = serve._PROVIDER_DIALING['deeprelay']
        self.assertEqual(entry['base_url'],
                         'https://api.deeprelay.ai/v1/chat/completions')
        self.assertEqual(entry['api_key_env'], 'DEEPRELAY_API_KEY')
        # The cap resolves through serve at call time (env_name_of
        # convention), so the module constant must exist.
        self.assertTrue(hasattr(serve, 'DEEPRELAY_SPEND_CAP_USD'))

    def test_every_cataloged_provider_is_dialable(self):
        # conftest trims PROVIDER_CATALOGS to openrouter offline; the
        # invariant that holds under the trim is subset, and the dialing
        # side is complete (never trimmed).
        self.assertLessEqual(set(serve.PROVIDER_CATALOGS),
                             set(serve.DIALING_PROVIDERS))
        self.assertLessEqual(set(serve._PROVIDER_DIALING),
                             set(serve.DIALING_PROVIDERS))

    def test_refresh_syncs_deeprelay_rows_through_the_registry(self):
        # Full chain, no fetcher mock: registry name -> _fetch_deeprelay_
        # catalog_sync -> spec (type_path filter, cents/1M scaling) ->
        # deeprelay's model_provider_catalog slice.
        rows = [
            _dr_row('deepseek-v4-pro', name='DeepSeek V4 Pro 0813'),
            _dr_row('flux-image', cat='image', prompt=900, completion=900),
            _dr_row('veo-video', cat='video'),
        ]
        payload = json.dumps({'data': rows}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return payload

        with unittest.mock.patch.object(
                serve, 'PROVIDER_CATALOGS',
                {'deeprelay': '_fetch_deeprelay_catalog_sync'}), \
             unittest.mock.patch.object(
                 serve, '_load_env',
                 return_value={'DEEPRELAY_API_KEY': 'k'}), \
             unittest.mock.patch.object(
                 serve.urllib.request, 'urlopen', return_value=Resp()), \
             unittest.mock.patch.object(serve, 'MODEL_BAND_PURPOSE', {}), \
             unittest.mock.patch.object(
                 serve, '_sync_model_catalog', return_value=0), \
             unittest.mock.patch.object(
                 serve, '_ingest_catalog_benchmarks', return_value=0), \
             unittest.mock.patch.object(
                 serve, '_ingest_aa_leaderboard', return_value=0), \
             unittest.mock.patch.object(
                 serve, '_ingest_mmmu_leaderboard', return_value=0), \
             unittest.mock.patch.object(
                 serve, '_ingest_hf_open_llm_fallback', return_value=0), \
             unittest.mock.patch.object(
                 serve, '_verify_model_works_sync', return_value=True), \
             unittest.mock.patch.object(serve, 'log_action'):
            asyncio.run(serve.refresh_model_tiers())
        with serve._db() as conn:
            rows_db = conn.execute(
                'SELECT model_id, name, price_per_m, prompt_price '
                'FROM model_provider_catalog WHERE provider = ?',
                ('deeprelay',)).fetchall()
        self.assertEqual(rows_db, [('deeprelay/deepseek-v4-pro',
                                    'DeepSeek V4 Pro 0813', 5.28, 1.32e-6)])


class RefreshIntegratesProviders(unittest.TestCase):
    """refresh_model_tiers: every registered provider is fetched, the union
    drives the canonical sync and the score backfills, and the band pools
    draw from the cross-provider union catalog at each model's cheapest
    servable listing."""

    def setUp(self):
        _clear()

    def test_union_sync_backfill_scope_and_provider_slices(self):
        or_models = [_model('or/m', 2, 2), _model('shared/x', 2, 2)]
        st_models = [_model('shared/x', 1, 1), _model('st/vision', 1, 2, image=True)]
        catalogs = {'openrouter': '_fetch_openrouter_catalog_sync',
                    'straitly': '_fetch_straitly_catalog_sync'}
        backfilled = {}

        def fake_ingest(models):
            # _score_ingest_loop feeds _ingest_benchmark_scores the catalog
            # union it reads from model_provider_catalog; the per-source
            # ingestors hang inside that entry point.
            backfilled['union'] = sorted(m['id'] for m in models)
            return 0

        with unittest.mock.patch.object(serve, 'PROVIDER_CATALOGS', catalogs), \
             unittest.mock.patch.object(serve, '_fetch_openrouter_catalog_sync',
                                        return_value=or_models), \
             unittest.mock.patch.object(serve, '_fetch_straitly_catalog_sync',
                                        return_value=st_models), \
             unittest.mock.patch.object(serve, 'MODEL_BAND_PURPOSE', {}), \
             unittest.mock.patch.object(serve, 'log_action'):
            asyncio.run(serve.refresh_model_tiers())
            # The UNION (not the OpenRouter list) is what the score backfills
            # see: the midnight loop reads model_provider_catalog -- inside the
            # patched registry, exactly as production's loop runs -- and hands
            # the union to _ingest_benchmark_scores.
            union_scope = serve._catalog_union_models_for_scores()
        self.assertEqual(sorted(m['id'] for m in union_scope),
                         ['or/m', 'shared/x', 'st/vision'])
        with unittest.mock.patch.object(serve, '_ingest_benchmark_scores',
                                        fake_ingest):
            serve._ingest_benchmark_scores(union_scope)
        self.assertEqual(backfilled['union'],
                         ['or/m', 'shared/x', 'st/vision'])
        with serve._db() as conn:
            canon = {r[0]: (r[1], r[2]) for r in conn.execute(
                'SELECT model_id, price_per_m, providers FROM model_catalog')}
            prov = {(r[0], r[1]) for r in conn.execute(
                'SELECT provider, model_id FROM model_provider_catalog')}
        self.assertEqual(set(canon), {'or/m', 'shared/x', 'st/vision'})
        # shared id: canonical price is the CHEAPEST listing's, provenance
        # names both providers; st/vision is straitly-only.
        self.assertEqual(canon['shared/x'], (2_000_000.0, 'openrouter,straitly'))
        self.assertEqual(canon['st/vision'], (3_000_000.0, 'straitly'))
        self.assertEqual(prov, {('openrouter', 'or/m'), ('openrouter', 'shared/x'),
                                ('straitly', 'shared/x'), ('straitly', 'st/vision')})


class TierProviderPin(unittest.TestCase):
    """Operator pin (2026-11-17, item E): a `tier_provider` settings row
    forces the band picks onto that provider's listing. Without it the pick
    only understands monthly spend CAPS, so the default provider kept
    winning while its balance sat under the pivot floor and every band call
    remapped at dial time. An unknown pin is ignored; the registry-order
    pick resumes."""

    def setUp(self):
        _clear()
        # The pick fixtures assert on refreshed band rows; the operator's
        # real model_providers.json pins (five @provider bands since the
        # 2027-01-02 Z.AI leg) must not leak in -- refresh_model_tiers
        # skips pinned bands, so seeded-band assertions would lose their
        # subjects.
        self._pins_patcher = unittest.mock.patch.object(
            serve, 'MODEL_PROVIDER_OVERRIDES',
            {'default': None, 'tiers': {}})
        self._pins_patcher.start()
        self.addCleanup(self._pins_patcher.stop)

    def _run_refresh(self, catalogs):
        # Bands pick only scored models (BAND_MIN_SCORE on intelligence_index),
        # so both fixtures need a score to be eligible at all.
        serve.set_model_benchmark_score('or/cheap', 'intelligence_index', 70.0, 'u')
        serve.set_model_benchmark_score('st/best', 'intelligence_index', 70.0, 'u')
        # Pricing is per-token; the bucket math converts to per-million.
        # $2.4/M lands both fixtures in the SAME 'mid' bucket (0.5-3 $/M
        # since the 2026-11-25 retune), so the ONLY thing deciding the pick
        # is the provider pin.
        # Coding picks FIRST and these fixtures only carry intelligence
        # scores; drop its intelligence fallback so it cannot claim the one
        # model this provider-pin scenario is asserting mid picks.
        coding_only = {**serve.BAND_BENCHMARK, 'coding': ('coding_index',)}
        with unittest.mock.patch.object(serve, 'PROVIDER_CATALOGS', catalogs), \
             unittest.mock.patch.object(serve, 'BAND_BENCHMARK', coding_only), \
             unittest.mock.patch.object(
                 serve, '_fetch_openrouter_catalog_sync',
                 return_value=[_model('or/cheap', 0.0000012, 0.0000012)]), \
             unittest.mock.patch.object(
                 serve, '_fetch_straitly_catalog_sync',
                 return_value=[_model('st/best', 0.0000012, 0.0000012)]), \
             unittest.mock.patch.object(serve, '_sync_model_catalog',
                                        return_value=0), \
             unittest.mock.patch.object(serve, '_ingest_catalog_benchmarks',
                                        return_value=0), \
             unittest.mock.patch.object(serve, '_ingest_aa_leaderboard',
                                        return_value=0), \
             unittest.mock.patch.object(serve, '_ingest_mmmu_leaderboard',
                                        return_value=0), \
             unittest.mock.patch.object(serve, '_ingest_hf_open_llm_fallback',
                                        return_value=0), \
             unittest.mock.patch.object(serve, '_verify_model_works_sync',
                                        return_value=True), \
             unittest.mock.patch.object(serve, 'log_action'):
            return asyncio.run(serve.refresh_model_tiers())

    def test_pin_forces_pick_from_pinned_provider(self):
        serve._set_setting('tier_provider', 'straitly')
        chosen = self._run_refresh(
            {'openrouter': '_fetch_openrouter_catalog_sync',
             'straitly': '_fetch_straitly_catalog_sync'})
        self.assertEqual(chosen['mid']['id'], 'st/best')
        # The pin rides the tier row, so dialing resolves through straitly.
        with serve._db() as conn:
            row = conn.execute(
                "SELECT provider FROM model_tiers WHERE band='mid'").fetchone()
        self.assertEqual(row[0], 'straitly')

    def test_unknown_pin_is_ignored(self):
        serve._set_setting('tier_provider', 'nosuchprovider')
        chosen = self._run_refresh(
            {'openrouter': '_fetch_openrouter_catalog_sync'})
        self.assertEqual(chosen['mid']['id'], 'or/cheap')

    def test_releasing_the_pin_restores_registry_order(self):
        serve._set_setting('tier_provider', '')
        chosen = self._run_refresh(
            {'openrouter': '_fetch_openrouter_catalog_sync',
             'straitly': '_fetch_straitly_catalog_sync'})
        self.assertEqual(chosen['mid']['id'], 'or/cheap')


class MartllmFetcher(unittest.TestCase):
    """_fetch_martllm_catalog_sync: fail-open without the key, OpenRouter-
    shaped per-token prices, chat-only rows, display_name and context."""

    def test_missing_key_is_empty_not_error(self):
        with unittest.mock.patch.object(serve, '_load_env', return_value={}):
            self.assertEqual(serve._fetch_martllm_catalog_sync(), [])

    def _fetch(self, rows):
        payload = json.dumps({'data': rows}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return payload

        captured = {}

        def fake_urlopen(req, timeout=None):
            captured['url'] = req.full_url
            captured['auth'] = req.headers.get('Authorization')
            return Resp()

        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'MARTLLM_API_KEY': 'k'}), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        fake_urlopen):
            data = serve._fetch_martllm_catalog_sync()
        return data, captured

    def test_openrouter_shaped_rows_translate(self):
        rows = [
            {'id': 'z-ai/glm-5.3-flash', 'type': 'chat',
             'display_name': 'DeepSeek V4 Flash', 'context_length': 128000,
             'pricing': {'prompt': '0.0000001', 'completion': '0.0000004',
                         'unit': '1M tokens'},
             'architecture': {'input_modalities': ['text'],
                              'output_modalities': ['text']}},
            {'id': 'some/image-model', 'type': 'image',
             'pricing': {'prompt': '0.1', 'completion': '0.2'}},
        ]
        data, captured = self._fetch(rows)
        self.assertEqual(captured['url'], 'https://api.martllm.com/v1/models')
        self.assertEqual(captured['auth'], 'Bearer k')
        self.assertEqual([m['id'] for m in data], ['z-ai/glm-5.3-flash'])
        entry = data[0]
        self.assertEqual(entry['name'], 'DeepSeek V4 Flash')
        # MartLLM's published 5.5% credit-purchase fee rides the catalog:
        # $0.1/M listed -> $0.1055/M effective (per-token 1.055e-7).
        self.assertAlmostEqual(float(entry['pricing']['prompt']),
                               1.055e-7, places=14)
        self.assertAlmostEqual(float(entry['pricing']['completion']),
                               4.22e-7, places=14)
        self.assertEqual(entry['architecture']['input_modalities'], ['text'])
        self.assertEqual(entry['context_length'], 128000)

    def test_rows_without_chat_tag_are_dropped(self):
        rows = [{'id': 'untagged', 'display_name': 'Untagged',
                 'pricing': {'prompt': '0.1', 'completion': '0.2'}}]
        data, _captured = self._fetch(rows)
        self.assertEqual(data, [])


class MartllmTransport(unittest.TestCase):
    """The dialing side: registry, key env, cap constant and the data-
    collection preference host (verified live against MartLLM)."""

    def test_transport_and_cap_registered(self):
        self.assertIn('martllm', serve.DIALING_PROVIDERS)
        entry = serve._PROVIDER_DIALING['martllm']
        self.assertEqual(entry['base_url'],
                         'https://api.martllm.com/v1/chat/completions')
        self.assertEqual(entry['api_key_env'], 'MARTLLM_API_KEY')
        self.assertTrue(hasattr(serve, 'MARTLLM_SPEND_CAP_USD'))
        self.assertIn('api.martllm.com', serve._MODEL_DATA_DENY_HOSTS)

    def test_spec_and_catalog_fetcher_registered(self):
        self.assertEqual(
            serve._PROVIDER_CATALOG_SPECS['martllm']['url'],
            'https://api.martllm.com/v1/models')
        self.assertEqual(
            serve._PROVIDER_CATALOG_SPECS['martllm']['key_env'],
            'MARTLLM_API_KEY')
        self.assertEqual(serve._fetch_martllm_catalog_sync.__name__,
                         '_fetch_martllm_catalog_sync')


class ExplabsFetcher(unittest.TestCase):
    """_fetch_explabs_catalog_sync: fail-open without the key, USD-per-M
    top-level pricing translated to per-token, and the require_flag filter
    that drops the vendor's non-chat endpoints (decisions/transcribe/tts/
    embed/image) even when they carry prices."""

    def test_missing_key_is_empty_not_error(self):
        with unittest.mock.patch.object(serve, '_load_env', return_value={}):
            self.assertEqual(serve._fetch_explabs_catalog_sync(), [])

    def _fetch(self, rows):
        payload = json.dumps({'data': rows}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return payload

        captured = {}

        def fake_urlopen(req, timeout=None):
            captured['url'] = req.full_url
            captured['auth'] = req.headers.get('Authorization')
            return Resp()

        with unittest.mock.patch.object(
                serve, '_load_env',
                return_value={'EXPLABS_API_KEY': 'k'}), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        fake_urlopen):
            data = serve._fetch_explabs_catalog_sync()
        return data, captured

    def test_rows_translate_and_non_chat_rows_drop(self):
        rows = [
            {'id': 'gpt-6-luna:free', 'supports_completions': True,
             'context_window_tokens': 1050000,
             'input_cost_per_million_tokens_usd': 0,
             'output_cost_per_million_tokens_usd': 0,
             'input_modalities': ['text', 'image']},
            {'id': 'claude-haiku-5.5', 'supports_completions': True,
             'input_cost_per_million_tokens_usd': 0.1,
             'output_cost_per_million_tokens_usd': 0.5,
             'input_modalities': ['text']},
            # priced but not chat-dialable (verified live: 400 "answers
            # through the Decisions API, not chat")
            {'id': 'gpt-6-luna-decisions:free', 'supports_completions': False,
             'input_cost_per_million_tokens_usd': 0,
             'output_cost_per_million_tokens_usd': 0,
             'input_modalities': ['text']},
            # chat-capable but unpriced (vendor nulls) -> unpriceable, skipped
            {'id': 'beam-1p0-501b-a23b', 'supports_completions': True,
             'input_cost_per_million_tokens_usd': None,
             'output_cost_per_million_tokens_usd': None,
             'input_modalities': ['text']},
        ]
        data, captured = self._fetch(rows)
        self.assertEqual(captured['url'], 'https://api.experientiallabs.ai/v1/models')
        self.assertEqual(captured['auth'], 'Bearer k')
        self.assertEqual([m['id'] for m in data],
                         ['gpt-6-luna:free', 'claude-haiku-5.5'])
        free = data[0]
        self.assertEqual(float(free['pricing']['prompt']), 0.0)
        self.assertEqual(float(free['pricing']['completion']), 0.0)
        self.assertEqual(free['context_length'], 1050000)
        self.assertEqual(free['architecture']['input_modalities'],
                         ['text', 'image'])
        haiku = data[1]
        # $0.10 per M tokens == 1e-7 per token (price_unit 1e-6 on USD-per-M)
        self.assertAlmostEqual(float(haiku['pricing']['prompt']), 1e-7, places=12)
        self.assertAlmostEqual(float(haiku['pricing']['completion']), 5e-7, places=12)


class ExplabsTransport(unittest.TestCase):
    """The dialing side: registry, key env and the cap constant."""

    def test_transport_and_cap_registered(self):
        self.assertIn('explabs', serve.DIALING_PROVIDERS)
        # (the conftest autouse fixture trims PROVIDER_CATALOGS to
        # openrouter-only in tests; the registry entry is asserted through
        # the spec + wrapper contract below)
        entry = serve._PROVIDER_DIALING['explabs']
        self.assertEqual(entry['base_url'],
                         'https://api.experientiallabs.ai/v1/chat/completions')
        self.assertEqual(entry['api_key_env'], 'EXPLABS_API_KEY')
        self.assertTrue(hasattr(serve, 'EXPLABS_SPEND_CAP_USD'))

    def test_spec_and_catalog_fetcher_registered(self):
        self.assertEqual(
            serve._PROVIDER_CATALOG_SPECS['explabs']['url'],
            'https://api.experientiallabs.ai/v1/models')
        self.assertEqual(
            serve._PROVIDER_CATALOG_SPECS['explabs']['key_env'],
            'EXPLABS_API_KEY')
        self.assertEqual(serve._fetch_explabs_catalog_sync.__name__,
                         '_fetch_explabs_catalog_sync')


class NoOpRewriteSkip(unittest.TestCase):
    """Content-conditional catalog upserts (2026-12-26): a sweep that finds
    nothing new must not rewrite every keep row. Before the WHERE clauses,
    each ~4-min sweep rewrote all 2171 model_provider_catalog + 1254
    model_catalog rows (2.27M + 2.0M updates / 3 days, autovacuum every
    ~3.5 min) -- and the one-cycle purge grace only survived because
    last_seen was bumped along with the churn. The presence floor (half the
    grace interval) keeps last_seen fresh enough that a model whose prices
    never move still gets its full grace window when its provider blips."""

    def setUp(self):
        _clear()
        self._counts = {'model_provider_catalog': 0, 'model_catalog': 0}
        self._triggers = []
        with serve._db() as conn:
            for table in self._counts:
                log = f'{table}_upd_log'
                conn.execute(f'DROP TABLE IF EXISTS {log}')  # nosec B608 -- test-only name
                conn.execute(f'CREATE TABLE {log} (n INTEGER)')  # nosec B608 -- test-only name
                trig = f'{table}_upd_watcher'
                conn.execute(
                    f'CREATE TRIGGER {trig} AFTER UPDATE ON {table} '  # nosec B608 -- test-only name
                    f'BEGIN INSERT INTO {log} VALUES (1); END')  # nosec B608 -- test-only name
                self._triggers.append((trig, log))

    def tearDown(self):
        with serve._db() as conn:
            for trig, log in self._triggers:
                conn.execute(f'DROP TRIGGER IF EXISTS {trig}')  # nosec B608 -- test-only name
                conn.execute(f'DROP TABLE IF EXISTS {log}')  # nosec B608 -- test-only name

    def _updates(self, table):
        with serve._db() as conn:
            return conn.execute(
                f'SELECT COUNT(*) FROM {table}_upd_log').fetchone()[0]  # nosec B608 -- test-only name

    def test_identical_provider_resweep_writes_nothing(self):
        serve._sync_provider_catalog_rows(
            'straitly', [_model('fresh/a', 1, 1, ctx=4096)])
        self.assertEqual(self._updates('model_provider_catalog'), 0)
        serve._sync_provider_catalog_rows(
            'straitly', [_model('fresh/a', 1, 1, ctx=4096)])
        self.assertEqual(self._updates('model_provider_catalog'), 0)

    def test_price_change_writes_and_refreshes_last_seen(self):
        serve._sync_provider_catalog_rows(
            'straitly', [_model('fresh/a', 1, 1)])
        serve._sync_provider_catalog_rows(
            'straitly', [_model('fresh/a', 2, 3)])
        self.assertEqual(self._updates('model_provider_catalog'), 1)
        with serve._db() as conn:
            row = conn.execute(
                'SELECT prompt_price, completion_price, last_seen FROM '
                "model_provider_catalog WHERE provider = 'straitly' "
                "AND model_id = 'fresh/a'").fetchone()
        self.assertEqual((row[0], row[1]), (2.0, 3.0))
        self.assertAlmostEqual(row[2], serve.time.time(), delta=60)

    def test_presence_refresh_rewrites_a_aged_identical_row(self):
        serve._sync_provider_catalog_rows(
            'straitly', [_model('fresh/a', 1, 1)])
        aged = serve.time.time() - serve.MODEL_TIER_REFRESH_INTERVAL_S / 2 - 60
        with serve._db() as conn:
            conn.execute(
                'UPDATE model_provider_catalog SET last_seen = ? '
                "WHERE provider = 'straitly' AND model_id = 'fresh/a'",
                (aged,))
        base = self._updates('model_provider_catalog')  # the aging step itself fires the watcher
        # Same slice, same content: the row is rewritten once so last_seen
        # stays within the grace window (a purge never sees a kept row look
        # older than the grace).
        serve._sync_provider_catalog_rows(
            'straitly', [_model('fresh/a', 1, 1)])
        self.assertEqual(self._updates('model_provider_catalog'), base + 1)
        with serve._db() as conn:
            row = conn.execute(
                'SELECT prompt_price, last_seen FROM model_provider_catalog '
                "WHERE provider = 'straitly' AND model_id = 'fresh/a'").fetchone()
        self.assertEqual(row[0], 1.0)
        self.assertAlmostEqual(row[1], serve.time.time(), delta=60)

    def test_identical_canonical_resweep_writes_nothing(self):
        union = [_model('shared/m', 1, 1, name='Shared M')]
        union[0]['providers'] = ['openrouter', 'straitly']
        serve._sync_model_catalog(union, keep_ids={'shared/m'})
        self.assertEqual(self._updates('model_catalog'), 0)
        serve._sync_model_catalog(union, keep_ids={'shared/m'})
        self.assertEqual(self._updates('model_catalog'), 0)

    def test_legacy_null_providers_resweep_writes_nothing(self):
        # COALESCE(excluded.providers, model_catalog.providers) keeps the
        # stored provenance for a legacy-shaped entry; the WHERE must agree
        # with that assignment or every legacy sweep would rewrite anyway.
        serve._sync_model_catalog([_model('or/kept', 6, 6)])
        serve._sync_model_catalog([_model('or/kept', 6, 6)])
        self.assertEqual(self._updates('model_catalog'), 0)
        with serve._db() as conn:
            providers = conn.execute(
                'SELECT providers FROM model_catalog '
                "WHERE model_id = 'or/kept'").fetchone()[0]
        self.assertIsNone(providers)

    def test_canonical_price_and_score_changes_each_write_once(self):
        union = [_model('shared/m', 1, 1)]
        serve._sync_model_catalog(union, keep_ids={'shared/m'})
        with serve._db() as conn:
            conn.execute(
                'INSERT INTO model_benchmark_scores (model_id, benchmark, score, evaluator, checked_at) '
                "VALUES ('shared/m', 'intelligence_index', 50.0, 'aa', ?)",
                (serve.time.time(),))
        serve._sync_model_catalog(union, keep_ids={'shared/m'})
        # scores carry-over: one write (scores went NULL -> 50.0)
        self.assertEqual(self._updates('model_catalog'), 1)
        union = [_model('shared/m', 2, 2)]
        serve._sync_model_catalog(union, keep_ids={'shared/m'})
        # price change: one more write
        self.assertEqual(self._updates('model_catalog'), 2)
        # and a fully identical pass after that writes nothing
        serve._sync_model_catalog(union, keep_ids={'shared/m'})
        self.assertEqual(self._updates('model_catalog'), 2)


if __name__ == '__main__':
    unittest.main()
