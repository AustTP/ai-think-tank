"""PR merge-window manager (2026-12-25, updated 2027-01-01).

The operator is not a required approver: the tank's approval chain
(chief of staff) approves, and the tank merges itself -- after CI is
green, at least one hour after approval (the operator's minimum
notice), and outside the operator's blackout window: 08:00-17:00
Eastern, Monday-Friday, except on days the NYSE is closed (holidays
and weekends have no blackout).
"""
import datetime
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

import serve  # noqa: E402


def _et_ts(y, mo, d, h, mi=0):
    """POSIX timestamp whose Eastern wall clock is y-mo-d h:mi (DST is
    handled by zoneinfo, so any season works)."""
    from zoneinfo import ZoneInfo
    wall = datetime.datetime(y, mo, d, h, mi,
                             tzinfo=ZoneInfo('America/New_York'))
    return wall.timestamp()


def _pr(number, rollup=None):
    return {'number': number, 'title': f'PR {number}',
            'statusCheckRollup': rollup or [{'conclusion': 'SUCCESS'}]}


def _green(n):
    # Real gh CheckRun entries carry `conclusion`; check contexts carry
    # `state`. Both must count as green.
    return _pr(n, [{'conclusion': 'SUCCESS'}])


def _red(n):
    return _pr(n, [{'conclusion': 'FAILURE'}])


class BlackoutWindow(unittest.TestCase):
    def test_weekday_midday_et_is_blackout(self):
        # Tue 2027-01-05 10:30 ET is inside the default 08:00-17:00
        # blackout; 03:00 ET the same day is not.
        self.assertTrue(serve._pr_in_blackout(_et_ts(2027, 1, 5, 10, 30)))
        self.assertFalse(serve._pr_in_blackout(_et_ts(2027, 1, 5, 3, 0)))

    def test_blackout_bounds_are_08_to_17(self):
        # 16:59 ET is still inside; 17:05 ET is past the end.
        self.assertTrue(serve._pr_in_blackout(_et_ts(2027, 1, 5, 16, 59)))
        self.assertFalse(serve._pr_in_blackout(_et_ts(2027, 1, 5, 17, 5)))

    def test_weekends_have_no_blackout(self):
        # Sat 2027-01-02 10:00 ET.
        self.assertFalse(serve._pr_in_blackout(_et_ts(2027, 1, 2, 10, 0)))

    def test_market_holidays_have_no_blackout(self):
        # Fri 2027-01-01 (New Year's Day, NYSE closed) 10:30 ET.
        self.assertFalse(serve._pr_in_blackout(_et_ts(2027, 1, 1, 10, 30)))
        # A non-holiday Friday the week after IS in blackout midday.
        self.assertTrue(serve._pr_in_blackout(_et_ts(2027, 1, 8, 10, 30)))

    def test_saturday_new_years_is_not_observed(self):
        # 2027-12-31 is a plain Friday ahead of Sat 2028-01-01: the NYSE
        # keeps year-end open for accounting (2021-12-31 precedent), so
        # it is a normal blackout day.
        self.assertTrue(serve._pr_in_blackout(_et_ts(2027, 12, 31, 10, 30)))

    def test_dst_dates_stay_eastern(self):
        # Tue 2027-07-06 10:30 ET is EDT (UTC-4): midday blackout holds
        # across the zone shift, and the holiday-observed Mon 2027-07-05
        # has none.
        self.assertTrue(serve._pr_in_blackout(_et_ts(2027, 7, 6, 10, 30)))
        self.assertFalse(serve._pr_in_blackout(_et_ts(2027, 7, 5, 10, 30)))

    def test_env_overrides_the_window(self):
        ts = _et_ts(2027, 1, 5, 10, 30)
        with mock.patch.dict(os.environ, {
                'OPERATOR_BLACKOUT_START': '9',
                'OPERATOR_BLACKOUT_END': '10'}):
            self.assertFalse(serve._pr_in_blackout(ts),
                             '10:30 is past a 09:00-10:00 blackout')
        with mock.patch.dict(os.environ, {
                'OPERATOR_BLACKOUT_START': '10',
                'OPERATOR_BLACKOUT_END': '11'}):
            self.assertTrue(serve._pr_in_blackout(ts))

    def test_degenerate_window_never_merges(self):
        ts = _et_ts(2027, 1, 5, 3, 0)
        with mock.patch.dict(os.environ, {
                'OPERATOR_BLACKOUT_START': '9',
                'OPERATOR_BLACKOUT_END': '9'}):
            self.assertTrue(serve._pr_in_blackout(ts),
                            'end <= start reads as never-merge, not '
                            'merge-anytime')

    def test_zoneinfo_failure_falls_back_to_fixed_offset(self):
        ts = _et_ts(2027, 1, 5, 10, 30)
        with mock.patch.dict('sys.modules', {'zoneinfo': None}):
            self.assertTrue(serve._pr_in_blackout(ts),
                            'fallback -05:00 still sees 15:30 UTC as '
                            '10:30 ET midweek')


class HolidayCalendar(unittest.TestCase):
    """The computed NYSE calendar must reproduce the exchange's
    published closures for past years -- the generator, not a hardcoded
    table, is what keeps next year's dates correct automatically."""

    def _closed(self, y, m, d):
        self.assertIn(datetime.date(y, m, d),
                      serve._pr_market_holidays(y),
                      'NYSE closed %04d-%02d-%02d' % (y, m, d))

    def _open(self, y, m, d):
        self.assertNotIn(datetime.date(y, m, d),
                         serve._pr_market_holidays(y),
                         'NYSE open %04d-%02d-%02d' % (y, m, d))

    def test_2027_matches_the_published_calendar(self):
        for d in ((1, 1), (1, 18), (2, 15), (3, 26), (5, 31), (6, 18),
                  (7, 5), (9, 6), (11, 25), (12, 24)):
            self._closed(2027, *d)
        self._open(2027, 12, 31)  # Sat Jan 1 2028: NOT observed

    def test_2021_weekend_rolls_and_year_end_open(self):
        self._closed(2021, 7, 5)    # Sun Jul 4 -> observed Mon
        self._closed(2021, 12, 24)  # Sat Dec 25 -> observed Fri
        self._open(2021, 12, 31)    # Sat Jan 1 2022: NOT observed

    def test_2022_holiday_rolls(self):
        self._closed(2022, 6, 20)   # Sun Juneteenth -> observed Mon
        self._closed(2022, 12, 26)  # Sun Christmas -> observed Mon
        self._closed(2022, 4, 15)   # Good Friday

    def test_2025_and_2026_good_friday(self):
        self._closed(2025, 4, 18)
        self._closed(2026, 4, 3)
        self._closed(2026, 7, 3)    # Sat Jul 4 -> observed Fri

    def test_recent_years_match(self):
        self._closed(2025, 1, 1)
        self._closed(2025, 6, 19)
        self._closed(2025, 12, 25)
        self._open(2025, 12, 26)

    def test_future_years_are_covered_automatically(self):
        # No table to refresh: any year computes.
        self.assertTrue(serve._pr_market_holidays(2031))
        self.assertTrue(serve._pr_market_holidays(2042))


class DecisionMatrix(unittest.TestCase):
    def _book(self, approved=None):
        return {'approved': ({str(k): v for k, v in approved.items()}
                             if approved else {})}

    def test_green_unapproved_announces_for_review(self):
        self.assertEqual(serve._pr_merge_decision(_green(7), self._book()),
                         'announce')

    def test_red_unapproved_is_skipped(self):
        self.assertEqual(serve._pr_merge_decision(_red(7), self._book()),
                         'skip')

    def test_approved_too_recent_waits_for_the_notice(self):
        book = self._book({7: time.time() - 60})
        decision = serve._pr_merge_decision(_green(7), book)
        self.assertTrue(decision.startswith('wait:notice'),
                        'fresh approval: the hour has not elapsed')

    def test_approved_during_blackout_defers(self):
        ts = _et_ts(2027, 1, 5, 10, 30)  # Tue 10:30 ET
        book = self._book({7: ts - 7200})
        decision = serve._pr_merge_decision(_green(7), book, now=ts)
        self.assertEqual(decision, 'wait:blackout-hours')

    def test_approved_outside_blackout_after_notice_merges(self):
        ts = _et_ts(2027, 1, 5, 3, 0)  # Tue 03:00 ET
        book = self._book({7: ts - 7200})
        self.assertEqual(serve._pr_merge_decision(_green(7), book, now=ts),
                         'merge')

    def test_approved_on_market_holiday_merges(self):
        # Fri 2027-01-01 (NYSE closed): the blackout does not apply, so
        # a mid-morning approval past the notice merges immediately.
        ts = _et_ts(2027, 1, 1, 10, 30)
        book = self._book({7: ts - 7200})
        self.assertEqual(serve._pr_merge_decision(_green(7), book, now=ts),
                         'merge')

    def test_ci_red_after_approval_blocks_the_merge(self):
        ts = _et_ts(2027, 1, 5, 3, 0)
        book = self._book({7: ts - 7200})
        self.assertEqual(
            serve._pr_merge_decision(_red(7), book, now=ts),
            'wait:ci-red-since-approval',
            'a red head is never merged just because the clock passed')

    def test_check_context_state_counts_too(self):
        pr = _pr(8, [{'state': 'SUCCESS'}])
        self.assertEqual(serve._pr_merge_decision(pr, self._book()),
                         'announce')

    def test_no_checks_recorded_is_not_green(self):
        pr = {'number': 7, 'title': 'x', 'statusCheckRollup': []}
        self.assertEqual(serve._pr_merge_decision(pr, self._book()),
                         'skip')


class SweepBehavior(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix='pr-window-')
        self._cm = mock.patch.object(serve, 'DB_PATH',
                                     os.path.join(self.tmp, 't.db'))
        self._cm.start()
        self.addCleanup(self._cm.stop)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        serve.init_db()

    def _ts(self, hour):
        return time.mktime((2026, 12, 25, hour, 0, 0, 0, 0, -1))

    def test_mint_review_card_releases_the_state_lock_on_success(self):
        # 2026-12-26 overnight postmortem: the success path never called
        # _state_abort. Three mints in one sweep re-entered the RLock on
        # the loop thread and the sweep left it held forever -- the tank
        # froze 3h45m (02:59-06:43) with every writer timing out on the
        # bounded acquire. The mint must release on EVERY exit path.
        released = []
        with mock.patch.object(serve, '_state_begin',
                               return_value={'agents': {}, 'workQueue': []}), \
                mock.patch.object(serve, '_state_abort',
                                  side_effect=lambda: released.append(True)), \
                mock.patch.object(serve, 'save_state_to_db'):
            ok = serve._pr_mint_review_card(999, 'PR 999', {})
        self.assertTrue(ok)
        self.assertTrue(released, 'success path must release _STATE_LOCK')

    def test_mint_review_card_releases_the_state_lock_on_failure(self):
        released = []
        with mock.patch.object(serve, '_state_begin',
                               return_value={'agents': {}, 'workQueue': []}), \
                mock.patch.object(serve, '_state_abort',
                                  side_effect=lambda: released.append(True)), \
                mock.patch.object(serve, 'save_state_to_db',
                                  side_effect=RuntimeError('save boom')):
            ok = serve._pr_mint_review_card(998, 'PR 998', {})
        self.assertFalse(ok)
        self.assertTrue(released, 'failure path must release _STATE_LOCK')

    def test_sweep_announces_once_then_merges_after_the_gates(self):
        pr = _green(7)
        minted = []
        with mock.patch.object(serve, '_gh',
                               side_effect=lambda argv, timeout=30:
                               _fake_gh(argv, rows=[pr])), \
                mock.patch.object(serve, '_pr_mint_review_card',
                                  side_effect=lambda n, t, b:
                                  minted.append(n) or True), \
                mock.patch.object(serve, 'log_action', create=True):
            serve._pr_book.__globals__  # noqa: B018 -- namespace check
            import asyncio
            asyncio.run(serve._pr_merge_sweep())
        self.assertEqual(minted, [7], 'first sweep mints the review card')
        # Second sweep: the book remembers the announcement; no re-mint.
        minted.clear()
        import asyncio
        asyncio.run(serve._pr_merge_sweep())
        self.assertEqual(minted, [])

    def test_sweep_merges_only_when_all_gates_pass(self):
        ts = self._ts(3)
        merged = []

        def _fake_merge(argv, timeout=30):
            if argv[:2] == ['pr', 'merge']:
                merged.append(argv[2])
                return _FakeProc(0)
            return _FakeProc(0, json.dumps([_green(9)]).encode())

        with mock.patch.object(serve, 'time', mock.Mock(wraps=serve.time)), \
                mock.patch.object(serve, '_pr_in_blackout',
                                  return_value=False), \
                mock.patch.object(serve, '_gh', side_effect=_fake_merge), \
                mock.patch.object(serve, '_get_setting',
                                  return_value=json.dumps(
                                      {'approved': {'9': ts - 7200}})), \
                mock.patch.object(serve.time, 'time', return_value=ts), \
                mock.patch.object(serve, 'log_action', create=True):
            import asyncio
            asyncio.run(serve._pr_merge_sweep())
        self.assertEqual(merged, ['9'])

    def test_sweep_defers_during_blackout(self):
        ts = self._ts(10)
        merged = []

        def _fake_merge(argv, timeout=30):
            if argv[:2] == ['pr', 'merge']:
                merged.append(argv[2])
                return _FakeProc(0)
            return _FakeProc(0, json.dumps([_green(9)]).encode())

        with mock.patch.object(serve, '_pr_in_blackout',
                               return_value=True), \
                mock.patch.object(serve, '_gh', side_effect=_fake_merge), \
                mock.patch.object(serve, '_get_setting',
                                  return_value=json.dumps(
                                      {'approved': {'9': ts - 7200}})), \
                mock.patch.object(serve.time, 'time',
                                  return_value=ts), \
                mock.patch.object(serve, 'log_action', create=True):
            import asyncio
            asyncio.run(serve._pr_merge_sweep())
        self.assertEqual(merged, [], 'blackout: deferred, not merged')


class _FakeProc:
    def __init__(self, returncode, stdout=b'', stderr=b''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _fake_gh(argv, rows=None):
    if argv[:2] == ['pr', 'list']:
        return _FakeProc(0, json.dumps(rows or []).encode())
    return _FakeProc(0)


class ApproveEndpoint(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix='pr-approve-')
        self._cm = mock.patch.object(serve, 'DB_PATH',
                                     os.path.join(self.tmp, 't.db'))
        self._cm.start()
        self.addCleanup(self._cm.stop)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        serve.init_db()

    def _req(self, cookies=None, headers=None):
        return mock.Mock(cookies=cookies or {}, headers=headers or {})

    def test_operator_session_can_approve(self):
        with mock.patch.object(serve, 'SESSION_COOKIE_NAME',
                               'ai_think_tank_session'), \
                mock.patch.object(serve, 'verify_session',
                                  create=True, return_value=True), \
                mock.patch.object(serve, 'log_action', create=True):
            import asyncio
            resp = asyncio.run(serve.pr_merge_approve(
                9, self._req({'ai_think_tank_session': 'x'})))
        self.assertEqual(resp.status_code, 200)
        book = json.loads(serve._get_setting('pr_merge_book', '{}'))
        self.assertIn('9', book.get('approved') or {})

    def test_admin_agent_can_approve(self):
        # 2027-01-01 fix: the key's OWNER is resolved via _agent_id_for_key
        # and admin is checked on the RESOLVED id (the endpoint used to
        # treat the key itself as the id, so agent approval never worked).
        with mock.patch.object(serve, '_agent_id_for_key',
                               side_effect=lambda k: 'theo' if k else None), \
                mock.patch.object(serve, '_state_begin',
                                  return_value={'agentRoster': [
                                      {'id': 'theo', 'isAdmin': True}]}), \
                mock.patch.object(serve, '_state_abort'), \
                mock.patch.object(serve, 'log_action', create=True):
            import asyncio
            resp = asyncio.run(serve.pr_merge_approve(
                9, self._req(headers={'X-Agent-Key': 'theo'})))
        self.assertEqual(resp.status_code, 200)

    def test_unauthenticated_refused(self):
        with mock.patch.object(serve, 'SESSION_COOKIE_NAME',
                               'ai_think_tank_session'), \
                mock.patch.object(serve, 'verify_session',
                                  create=True, return_value=False), \
                mock.patch.object(serve, '_state_begin',
                                  return_value=None):
            import asyncio
            resp = asyncio.run(serve.pr_merge_approve(
                9, self._req()))
        self.assertEqual(resp.status_code, 401)


class ReviewRemint(unittest.TestCase):
    """DEV-561: a review card that died without a verdict must not park the
    PR forever behind the announced-dedup (live 2026-12-31, PR #139: the
    reviewer's model call died, the card was recovery-routed into a fix
    chain, and no replacement review card was ever minted)."""

    def _state(self, statuses):
        tasks = {}
        for seq, status in enumerate(statuses, start=1):
            tasks['task-%d' % (50000 + seq)] = {
                'id': 'task-%d' % (50000 + seq),
                'title': 'Review PR #77: PR 77',
                'status': status,
            }
        return {'agents': {}, 'workQueue': [], 'tasks': tasks}

    def _mint(self, book, state):
        with mock.patch.object(serve, '_state_begin',
                               return_value=state), \
                mock.patch.object(serve, '_state_abort'), \
                mock.patch.object(serve, 'save_state_to_db'), \
                mock.patch('sim.queue_work') as queue:
            ok = serve._pr_mint_review_card(77, 'PR 77', book)
        return ok, queue

    def test_running_card_keeps_the_dedup(self):
        book = {'announced': {'77': 1.0}}
        ok, queue = self._mint(book, self._state(['in_progress']))
        self.assertFalse(ok)
        self.assertEqual(queue.call_count, 0)

    def test_dead_card_without_verdict_is_reminted_once(self):
        book = {'announced': {'77': 1.0}}
        ok, queue = self._mint(book, self._state(['done']))
        self.assertTrue(ok)
        self.assertEqual(queue.call_count, 1)
        self.assertEqual(book['reviewRemints']['77'], 1)

    def test_remint_cap_holds_after_repeat_deaths(self):
        book = {'announced': {'77': 1.0}, 'reviewRemints': {'77': 2}}
        ok, queue = self._mint(book, self._state(['done']))
        self.assertFalse(ok)
        self.assertEqual(queue.call_count, 0)
        self.assertTrue(book['remintCapped']['77'])

    def test_missing_card_after_announcement_is_reminted(self):
        # 2027-01-01 (live, PR #166): announced but ZERO cards ever existed
        # (the minted card was eaten downstream, e.g. by the CI-premise
        # gate) -- the old None->False reading here parked the PR forever
        # behind the announced dedup. A missing card after announcement
        # counts as died-without-a-trace and remints (cap still bounds).
        book = {'announced': {'77': 1.0}}
        ok, queue = self._mint(book, {'agents': {}, 'workQueue': []})
        self.assertTrue(ok)
        self.assertEqual(queue.call_count, 1)
        self.assertEqual(book['reviewRemints']['77'], 1)

    def test_first_mint_is_unaffected(self):
        book = {}
        ok, queue = self._mint(book, self._state(['done']))
        self.assertTrue(ok)
        self.assertEqual(queue.call_count, 1)
        self.assertNotIn('77', book.get('reviewRemints', {}))


if __name__ == '__main__':
    unittest.main()


class ApproveEndpointAuth(unittest.TestCase):
    """The approve endpoint must resolve the agent from the presented
    X-Agent-Key (key -> owner, like every other agent-authenticated
    endpoint), then check admin on the RESOLVED id. Live 2027-01-01: it
    treated the key itself as the id, so the roster match never fired and
    every sandbox review verdict died as 401 -- the chief of staff could
    not approve her own merge queue."""

    def _post(self, key=None):
        # require_login (190) gates first: a presented agent key must look
        # valid before the route handler runs; the endpoint then resolves
        # the key's OWNER and checks admin on the resolved id.
        from starlette.testclient import TestClient
        headers = {'X-Agent-Key': key} if key else {}
        return TestClient(serve.app).post(
            '/api/ops/pr/999/approve', headers=headers)

    def _middleware_passes(self):
        return mock.patch.object(serve, '_valid_agent_key_presented',
                                 return_value=True)

    def test_admin_key_approves(self):
        roster = [{'id': 'theo', 'isAdmin': True}]
        with self._middleware_passes(), \
             mock.patch.object(serve, '_agent_id_for_key',
                               side_effect=lambda k: 'theo' if k == 'K' else None), \
             mock.patch.object(serve, '_state_begin',
                               return_value={'agentRoster': roster}), \
             mock.patch.object(serve, '_state_abort'), \
             mock.patch.object(serve, 'log_action'):
            r = self._post('K')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json().get('ok'))

    def test_non_admin_key_is_unauthorized(self):
        roster = [{'id': 'spike', 'isAdmin': False}]
        with self._middleware_passes(), \
             mock.patch.object(serve, '_agent_id_for_key',
                               side_effect=lambda k: 'spike' if k == 'K' else None), \
             mock.patch.object(serve, '_state_begin',
                               return_value={'agentRoster': roster}), \
             mock.patch.object(serve, '_state_abort'), \
             mock.patch.object(serve, 'log_action'):
            r = self._post('K')
        self.assertEqual(r.status_code, 401)

    def test_unknown_key_is_unauthorized(self):
        with self._middleware_passes(), \
             mock.patch.object(serve, '_agent_id_for_key',
                               return_value=None), \
             mock.patch.object(serve, 'log_action'):
            r = self._post('K')
        self.assertEqual(r.status_code, 401)
