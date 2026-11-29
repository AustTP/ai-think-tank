"""Weekly forecast tests (425): the awake/asleep world clock, the DST-correct
Friday 20:00 ET scheduler, exchange sessions, and the digest body (spend
forecast from the real ledger shape, dormant revenue section). The Telegram
push and the live think_tank DB are patched or redirected into a temp dir.

Run:
  cd /Users/poole86/ai-village-template/world
  python3 -m pytest tests/core/test_weekly_forecast.py
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import serve  # noqa: E402
import integrations.bank as bank  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='think-tank-weekly-forecast-')
    _PATCHER = unittest.mock.patch.object(serve, 'DB_PATH', os.path.join(_TMP, 'test.db'))
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _fri_evening():
    # 2026-11-13 was a Friday; 20:00 ET = 2026-11-14 01:00 UTC (EST).
    return datetime(2026, 11, 14, 1, 0, tzinfo=timezone.utc)


class AwakeView(unittest.TestCase):
    def setUp(self):
        self.view = serve._awake_view(_fri_evening())

    def test_rows_cover_all_continents(self):
        continents = {r['continent'] for r in self.view['rows']}
        self.assertEqual(continents,
                         {'Asia', 'Europe', 'Africa', 'Americas', 'Oceania'})

    def test_specific_classification(self):
        rows = {r['country']: r for r in self.view['rows']}
        # 8pm ET Friday: Europe is in its small hours, Shanghai is 9am
        # Saturday (awake, weekend), Sydney is noon Saturday, LA 5pm Friday.
        self.assertFalse(rows['Germany']['awake'])
        self.assertTrue(rows['China']['awake'])
        self.assertTrue(rows['China']['weekend'])
        self.assertTrue(rows['Australia']['awake'])
        self.assertTrue(rows['Australia']['weekend'])
        self.assertTrue(rows['US East']['awake'])
        self.assertFalse(rows['US East']['weekend'])

    def test_weighted_share_is_sane(self):
        self.assertIsNotNone(self.view['awakeShare'])
        self.assertGreater(self.view['awakeShare'], 0.0)
        self.assertLess(self.view['awakeShare'], 1.0)
        self.assertEqual(self.view['trackedPopM'],
                         sum(r['popM'] for r in self.view['rows']))


class NextWeeklyRun(unittest.TestCase):
    def test_wednesday_afternoon_targets_same_friday(self):
        now = datetime(2026, 11, 11, 17, 0, tzinfo=timezone.utc)  # Wed 12pm ET
        target = serve._next_weekly_run(now).astimezone(ZoneInfo(serve.FORECAST_TZ))
        self.assertEqual((target.weekday(), target.hour), (4, 20))
        self.assertEqual(target.strftime('%Y-%m-%d'), '2026-11-13')

    def test_friday_after_the_hour_targets_next_week(self):
        now = datetime(2026, 11, 14, 1, 30, tzinfo=timezone.utc)  # Fri 8:30pm ET
        target = serve._next_weekly_run(now).astimezone(ZoneInfo(serve.FORECAST_TZ))
        self.assertEqual(target.strftime('%Y-%m-%d'), '2026-11-20')
        self.assertEqual((target.weekday(), target.hour), (4, 20))

    def test_friday_before_the_hour_targets_same_day(self):
        now = datetime(2026, 11, 14, 0, 30, tzinfo=timezone.utc)  # Fri 7:30pm ET
        target = serve._next_weekly_run(now).astimezone(ZoneInfo(serve.FORECAST_TZ))
        self.assertEqual(target.strftime('%Y-%m-%d'), '2026-11-13')

    def test_dst_keeps_local_20(self):
        # July: EDT (UTC-4); December: EST (UTC-5). The LOCAL fire hour must
        # be 20:00 in both, which means the UTC instant shifts by an hour.
        july = serve._next_weekly_run(datetime(2026, 7, 15, 12, 0,
                                               tzinfo=timezone.utc))
        december = serve._next_weekly_run(datetime(2026, 12, 15, 12, 0,
                                                   tzinfo=timezone.utc))
        for target in (july, december):
            local = target.astimezone(ZoneInfo(serve.FORECAST_TZ))
            self.assertEqual((local.weekday(), local.hour), (4, 20))
        self.assertNotEqual(july.astimezone(timezone.utc).hour,
                            december.astimezone(timezone.utc).hour)


class SessionsView(unittest.TestCase):
    def test_friday_evening_sessions(self):
        view = serve._sessions_view(_fri_evening())
        by_name = {v['name']: v for v in view['venues']}
        # 8pm ET Friday: NYSE closed (after 4pm), London/XETRA/Tokyo/Shanghai
        # in their weekend. Crypto never closes.
        self.assertFalse(by_name['NYSE']['open'])
        self.assertFalse(by_name['LSE']['open'])
        self.assertTrue(view['crypto'])

    def test_midweek_session_opens(self):
        # Wednesday 14:30 UTC: NYSE (9:30 ET) and LSE (14:30 London) open.
        now = datetime(2026, 11, 11, 14, 30, tzinfo=timezone.utc)
        by_name = {v['name']: v for v in serve._sessions_view(now)['venues']}
        self.assertTrue(by_name['NYSE']['open'])
        self.assertTrue(by_name['LSE']['open'])


class StraitlyCredits(unittest.TestCase):
    """The prepaid balance probe: the operator funds Straitly once (~$99)
    and the digest must SHOW that number, fail-closed (omit on failure,
    never stale). Mirrors the OpenRouter credits probe contract."""

    def setUp(self):
        serve._STRAITLY_CREDITS_CACHE['at'] = 0.0
        serve._STRAITLY_CREDITS_CACHE['data'] = None

    def tearDown(self):
        serve._STRAITLY_CREDITS_CACHE['at'] = 0.0
        serve._STRAITLY_CREDITS_CACHE['data'] = None

    def test_parses_purchased_minus_spent(self):
        body = json.dumps({'data': {'total_credits': 98.87,
                                    'total_usage': 0.0}}).encode()

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'STRAITLY_API_KEY': 'k'}), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        return_value=Resp(body)):
            view = serve._straitly_account_credits()
        self.assertAlmostEqual(view['remaining'], 98.87)
        self.assertEqual(view['totalUsage'], 0.0)

    def test_no_key_fails_closed(self):
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={}):
            self.assertIsNone(serve._straitly_account_credits())

    def test_network_failure_fails_closed(self):
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'STRAITLY_API_KEY': 'k'}), \
             unittest.mock.patch.object(serve.urllib.request, 'urlopen',
                                        side_effect=OSError('down')):
            self.assertIsNone(serve._straitly_account_credits())

    def test_digest_shows_prepaid_line(self):
        with unittest.mock.patch.object(serve, '_straitly_account_credits',
                                        return_value={'remaining': 98.87,
                                                      'totalUsage': 0.0}), \
             unittest.mock.patch.object(serve, '_openrouter_account_credits',
                                        return_value=None), \
             unittest.mock.patch.object(serve, '_telegram_send_text_sync',
                                        return_value=1), \
             unittest.mock.patch.object(serve, 'log_action'):
            text = serve._send_weekly_forecast(_fri_evening())
        self.assertIn('straitly credits: $98.87 prepaid left', text)
        self.assertNotIn('openrouter credits:', text)


class DigestBody(unittest.TestCase):
    def test_digest_contains_spend_clock_revenue(self):
        with unittest.mock.patch.object(serve, '_telegram_send_text_sync',
                                        return_value=1) as push, \
             unittest.mock.patch.object(serve, 'log_action'):
            text = serve._send_weekly_forecast(_fri_evening())
        push.assert_called_once()
        self.assertIn('WEEKLY FORECAST', text)
        self.assertIn('SPEND', text)
        self.assertIn('WORLD CLOCK', text)
        self.assertIn('awake', text)
        self.assertIn('crypto open 24/7', text)
        self.assertIn('REVENUE', text)
        self.assertIn('No inbound ledger yet', text)
        # Persisted for a UI surface to read later.
        self.assertEqual(serve._get_setting('last_weekly_forecast'), text)

    def test_digest_numbers_come_from_the_ledger(self):
        serve._accrue_spend('example_service', 1.25)
        text = serve._weekly_forecast_text(_fri_evening())
        self.assertIn('example_service: $1.25 this month', text)


def _ledger(**buckets):
    return buckets


def _bucket(used, by_month=None, by_day=None, calls=1):
    out = {'used': used, 'calls': calls}
    if by_month:
        out['byMonth'] = by_month
    if by_day:
        out['byDay'] = by_day
    return out


class FundingForecastView(unittest.TestCase):
    """_funding_forecast_view: trailing-month projections per provider, the
    default transport's subtraction history, allocation shares, and the
    top-up column (prepaid/promo subtracted where probeable)."""

    def _view(self, ledger, **patches):
        merged = {'_spend_ledger_read': (lambda: ledger),
                  '_openrouter_account_credits': (lambda: None),
                  '_straitly_account_credits': (lambda: None)}
        merged.update(patches)
        # The default provider rides a fixed "now" so mtd-scaling is
        # deterministic: Nov 29 2026 -> 2 days left of 30.
        with unittest.mock.patch.multiple(serve, create=True, **merged):
            return serve._funding_forecast_view(
                datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc))

    def test_rollup_history_projects_full_month(self):
        ledger = _ledger(**{
            serve._provider_spend_key('straitly'):
                _bucket(35.0, by_month={'2026-09': 10.0, '2026-10': 20.0,
                                        '2026-11': 5.0}),
        })
        view = self._view(ledger)
        by_name = {r['name']: r for r in view['providers']}
        self.assertEqual(by_name['straitly']['mtd'], 5.0)
        # Projection = mean of the two complete months.
        self.assertEqual(by_name['straitly']['projection'], 15.0)
        self.assertEqual(by_name['straitly']['basis'], '2-month avg')

    def test_new_provider_projects_from_scaled_mtd(self):
        ledger = _ledger(**{
            serve._provider_spend_key('deeprelay'):
                _bucket(3.0, by_month={'2026-11': 3.0}),
        })
        view = self._view(ledger)
        by_name = {r['name']: r for r in view['providers']}
        self.assertIsNone(by_name['deeprelay']['history'])
        # No complete month yet: mtd $3.0 scaled 30/29.
        self.assertAlmostEqual(by_name['deeprelay']['projection'], 3.1, places=1)

    def test_default_provider_history_uses_the_subtraction_chain(self):
        # Service lane $30 this month and $12 last month; the JEV lane took
        # $2 and straitly's rollup $5 (this month); $0 (last month).
        ledger = _ledger(**{
            'scout': _bucket(42.0, by_day={'2026-11-05': 30.0,
                                           '2026-10-08': 12.0}),
            bank._JEV_LEDGER_KEY: _bucket(2.0, by_month={'2026-11': 2.0}),
            serve._provider_spend_key('straitly'):
                _bucket(5.0, by_month={'2026-11': 5.0}),
        })
        view = self._view(ledger)
        by_name = {r['name']: r for r in view['providers']}
        self.assertEqual(by_name['openrouter']['history'],
                         {'2026-10': 12.0})
        # MTD stays the cap-audited number: tracked lanes $30 scout + $2 JEV,
        # minus the JEV lane and straitly's rollup ($2 + $5) -> $25.
        self.assertEqual(by_name['openrouter']['mtd'], 25.0)
        self.assertEqual(by_name['openrouter']['projection'], 12.0)

    def test_shares_sum_to_one_and_topup_subtracts_prepaid(self):
        ledger = _ledger(**{
            serve._provider_spend_key('straitly'):
                _bucket(30.0, by_month={'2026-10': 10.0}),
            serve._provider_spend_key('cheaperinference'):
                _bucket(10.0, by_month={'2026-10': 10.0}),
        })
        view = self._view(
            ledger,
            _straitly_account_credits=lambda: {'remaining': 4.0,
                                               'totalUsage': 0.0})
        rows = {r['name']: r for r in view['providers']}
        self.assertAlmostEqual(
            sum(r['share'] for r in view['providers']), 1.0, places=6)
        # straitly: $10/mo projected, $4 prepaid -> $6 top-up.
        self.assertEqual(rows['straitly']['topup'], 6.0)
        # cheaperinference: no probeable balance -> unknown, never fabricated.
        self.assertIsNone(rows['cheaperinference']['topup'])
        self.assertEqual(rows['straitly']['share'], 0.5)
        self.assertEqual(rows['cheaperinference']['share'], 0.5)

    def test_nous_promo_counts_as_prepaid_until_tripped(self):
        ledger = _ledger(**{
            serve._provider_spend_key('nous'):
                _bucket(5.0, by_month={'2026-10': 5.0}),
        })
        view = self._view(ledger)
        by_name = {r['name']: r for r in view['providers']}
        self.assertEqual(by_name['nous']['prepaid'], by_name['nous']['cap'])
        self.assertEqual(by_name['nous']['topup'], 0.0)

    def test_digest_renders_funding_section(self):
        ledger = _ledger(**{
            serve._provider_spend_key('straitly'):
                _bucket(10.0, by_month={'2026-10': 10.0}),
        })
        with serve._db() as conn:
            conn.execute(
                "INSERT INTO model_tiers (band, slug, name, price_per_m, provider, chosen_at) "
                "VALUES ('low', 'cheap/m', 'Cheap M', 0.1, 'straitly', 1)")
            conn.execute(
                "INSERT INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) "
                "VALUES ('cheap/m', 'intelligence_index', 30.0, 'u', 'aa', 1)")
        try:
            with unittest.mock.patch.object(
                    serve, '_spend_ledger_read', return_value=ledger), \
                 unittest.mock.patch.object(
                     serve, '_openrouter_account_credits', return_value=None), \
                 unittest.mock.patch.object(
                     serve, '_straitly_account_credits', return_value=None):
                text = serve._weekly_forecast_text(_fri_evening())
        finally:
            with serve._db() as conn:
                conn.execute("DELETE FROM model_tiers")
                conn.execute("DELETE FROM model_benchmark_scores")
        self.assertIn('FUNDING (next-month allocation: % of the month\'s '
                      'funding to add to each account)', text)
        self.assertIn('straitly: 100% of funding', text)
        self.assertIn('value readout', text)
        self.assertIn('cheap/m', text)


class FundingValueView(unittest.TestCase):
    """_funding_value_view: each band's pick expressed as points per $/M,
    sorted best-value first, tiers without a score skipped."""

    def test_scores_price_and_sort(self):
        with serve._db() as conn:
            conn.execute(
                "INSERT INTO model_tiers (band, slug, name, price_per_m, provider, chosen_at) "
                "VALUES ('low', 'cheap/m', 'Cheap M', 0.1, 'straitly', 1), "
                "('high', 'rich/m', 'Rich M', 5.0, 'straitly', 1)")
            conn.execute(
                "INSERT INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) "
                "VALUES ('cheap/m', 'intelligence_index', 30.0, 'u', 'aa', 1), "
                "('rich/m', 'intelligence_index', 60.0, 'u', 'aa', 1), "
                "('rich/m', 'coding_index', 40.0, 'u', 'aa', 1)")
        try:
            value = serve._funding_value_view()
            self.assertEqual([r['band'] for r in value], ['low', 'high'])
            # 30 pts at $0.1/M = 300 pts/$ beats 60 at $5 = 12 pts/$.
            self.assertEqual(value[0]['ptsPerDollar'], 300.0)
            self.assertEqual(value[0]['benchmark'], 'intelligence_index')
            self.assertEqual(value[1]['ptsPerDollar'], 12.0)
        finally:
            with serve._db() as conn:
                conn.execute("DELETE FROM model_tiers")
                conn.execute("DELETE FROM model_benchmark_scores")


if __name__ == '__main__':
    unittest.main()
