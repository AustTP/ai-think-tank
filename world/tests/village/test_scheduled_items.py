"""Scheduled items: owner-role recurring cards (2026-11-07 operator
direction). The engine resolves an owner role to live agents and mints a
directed card each cadence; the digest lands the last 24h of Telegram
alerts in the Library first."""
import datetime
import json
import os
import unittest
from unittest import mock

import serve
import sim


def _state():
    return {
        'agentRoster': [
            {'id': 'theo', 'isAdmin': True},
            {'id': 'nora', 'villageChief': True, 'chiefOfVillage': 'main'},
            {'id': 'ben', 'director': 'nora'},
            {'id': 'zoe', 'director': 'ben'},
        ],
        'teams': [{'id': 'ben', 'directorId': 'ben'}],
        'workQueue': [],
    }


class ResolveOwnerTests(unittest.TestCase):
    def test_chief_of_staff_resolves_to_admin(self):
        self.assertEqual(sim._resolve_scheduled_owners(
            _state(), {'ownerRole': 'chief-of-staff'}), ['theo'])

    def test_regional_vp_resolves_per_village_and_all(self):
        st = _state()
        self.assertEqual(sim._resolve_scheduled_owners(
            st, {'ownerRole': 'regional-vp', 'villageId': 'main'}), ['nora'])
        self.assertEqual(sim._resolve_scheduled_owners(
            st, {'ownerRole': 'regional-vp'}), ['nora'])
        self.assertEqual(sim._resolve_scheduled_owners(
            st, {'ownerRole': 'regional-vp', 'villageId': 'north'}), [])

    def test_senior_director_resolves_all_and_by_team(self):
        st = _state()
        self.assertEqual(sim._resolve_scheduled_owners(
            st, {'ownerRole': 'senior-director'}), ['ben'])
        self.assertEqual(sim._resolve_scheduled_owners(
            st, {'ownerRole': 'senior-director', 'teamId': 'ben'}), ['ben'])
        self.assertEqual(sim._resolve_scheduled_owners(
            st, {'ownerRole': 'senior-director', 'teamId': 'ghost'}), [])

    def test_worker_needs_an_agent_id(self):
        st = _state()
        self.assertEqual(sim._resolve_scheduled_owners(
            st, {'ownerRole': 'worker', 'agentId': 'zoe'}), ['zoe'])
        self.assertEqual(sim._resolve_scheduled_owners(
            st, {'ownerRole': 'worker'}), [])
        self.assertEqual(sim._resolve_scheduled_owners(
            st, {'ownerRole': 'worker', 'agentId': 'ghost'}), [])


class OnceCadenceTests(unittest.TestCase):
    """One-shot scheduled items (owner direction 2026-11-11): fire once at
    notBeforeMs. ownerRole 'player' surfaces to the operator's inbox and the
    email/telegram outbox instead of minting an agent card."""

    def _item(self, not_before, owner_role='player'):
        return {'id': 'sch-once-1', 'title': 'Review the Eidetic Engine plan',
                'ownerRole': owner_role, 'cadence': 'once',
                'notBeforeMs': not_before,
                'instructions': 'Schedule the work order.',
                'enabled': True}

    def test_player_item_fires_once_into_the_operator_inbox(self):
        st = _state()
        st['playerInbox'] = []
        st['emailOutbox'] = []
        st['scheduledItems'] = [self._item(1_700_000_000_000)]
        with mock.patch.object(serve, 'log_action'), \
             mock.patch.object(sim, '_queue_player_email') as mail:
            sim._scheduled_items_pass(st, 1_700_000_000_001)
        self.assertEqual(len(st['playerInbox']), 1)
        self.assertIn('Eidetic', st['playerInbox'][0]['question'])
        mail.assert_called_once()
        item = st['scheduledItems'][0]
        self.assertFalse(item['enabled'], 'a once item must not re-fire')

    def test_player_item_waits_until_not_before(self):
        st = _state()
        st['playerInbox'] = []
        st['emailOutbox'] = []
        st['scheduledItems'] = [self._item(1_700_000_000_000)]
        with mock.patch.object(serve, 'log_action'), \
             mock.patch.object(sim, '_queue_player_email') as mail:
            sim._scheduled_items_pass(st, 1_700_000_000_000 - 1)
        self.assertEqual(st['playerInbox'], [])
        mail.assert_not_called()
        self.assertTrue(st['scheduledItems'][0]['enabled'])

    def test_agent_once_item_mints_one_directed_card_then_disables(self):
        st = _state()
        st['scheduledItems'] = [self._item(1_700_000_000_000,
                                           owner_role='chief-of-staff')]
        st['_villageScanSeeded'] = True
        with mock.patch.object(serve, 'log_action'), \
             mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._scheduled_items_pass(st, 1_700_000_000_001)
        self.assertEqual(qw.call_count, 1)
        self.assertEqual(qw.call_args[0][1][0]['assignedTo'], 'theo')
        self.assertFalse(st['scheduledItems'][0]['enabled'])


class EnginePassTests(unittest.TestCase):
    def _item(self, **over):
        item = dict(sim._SCHEDULED_SEED_ITEM)
        item.update(over)
        return item

    def test_seed_created_once_on_first_pass(self):
        st = _state()
        st['_villageScanSeeded'] = True
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw, \
                mock.patch.object(sim, 'serve', create=True):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        ids = [i['id'] for i in st['scheduledItems']]
        self.assertEqual(ids, ['sch-rvp-telegram-digest', 'sch-errors-forum'],
                         'the digest seed and the errors-forum seed both land')
        self.assertTrue(qw.called, 'a due seeded item mints its card')
        seeded = next(i for i in st['scheduledItems']
                      if i['id'] == 'sch-errors-forum')
        # Staggered: a fresh seed fires ~4h out, not on the seeding pass.
        self.assertEqual(seeded['lastRunAtMs'], 10_000_000_000 - 20 * 3600 * 1000)
        # Second pass inside the cadence does NOT re-mint.
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw2:
            sim._scheduled_items_pass(st, now_ms=10_000_000_000 + 60_000)
        self.assertFalse(qw2.called)

    def test_present_but_empty_list_never_reseeds(self):
        st = _state()
        st['scheduledItems'] = []
        with mock.patch.object(sim, 'queue_work', return_value=1):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        self.assertEqual(st['scheduledItems'], [],
                         'the operator deleted the seed; it stays deleted')

    def test_card_is_directed_to_the_owner_with_digest_source(self):
        st = _state()
        st['_villageScanSeeded'] = True
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw, \
                mock.patch.object(serve, 'write_telegram_alert_digest',
                                  return_value='analysis/digest.md'):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        item = qw.call_args[0][1][0]
        self.assertEqual(item['assignedTo'], 'nora')
        self.assertTrue(item['directedTo'])
        self.assertEqual(item['deliverable'], 'report')
        self.assertEqual(item['sourcePaths'], ['analysis/digest.md'])
        self.assertIn('library/analysis/digest.md', item['instructions'])

    def test_scheduled_team_pin_survives_the_mint(self):
        st = _state()
        st['_villageScanSeeded'] = True
        item = self._item(lastRunAtMs=0, owner_role='regional-vp')
        item.update(id='sch-scan-team', cadence='hourly', taskType='report',
                    deliverable='report', teamId='dev',
                    instructions='Scan the failure surface.')
        st['scheduledItems'] = [item]
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw, \
                mock.patch.object(serve, 'write_telegram_alert_digest',
                                  return_value=None):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        self.assertEqual(qw.call_args[0][1][0]['teamId'], 'dev')

    def test_no_live_owner_skips_the_period_and_logs(self):
        st = _state()
        st['agentRoster'] = [r for r in st['agentRoster']
                             if not r.get('villageChief')]
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw, \
                mock.patch.object(sim, '_log_governance') as logged:
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        self.assertFalse(qw.called)
        self.assertEqual(st['scheduledItems'][0].get('lastRunSkipped'),
                         'no-live-owner')
        self.assertTrue(logged.called)

    def test_open_previous_instance_dedups_instead_of_duplicating(self):
        st = _state()
        st['_villageScanSeeded'] = True
        with mock.patch.object(serve, 'write_telegram_alert_digest',
                               return_value=None), \
                mock.patch.object(sim, 'queue_work',
                                  side_effect=sim.queue_work):
            st['workQueue'] = [{'title': sim._SCHEDULED_SEED_ITEM['title'],
                                'notBefore': None}]
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        self.assertEqual(len(st['workQueue']), 1,
                         'an open same-title card suppresses the mint')


    def test_quiet_digest_skips_the_mint_and_logs_the_skip(self):
        st = _state()
        st['_villageScanSeeded'] = True
        with mock.patch.object(serve, 'write_telegram_alert_digest',
                               return_value=None) as w, \
                mock.patch.object(sim, 'queue_work', return_value=1) as qw, \
                mock.patch.object(sim, '_log_governance') as logged:
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        self.assertFalse(qw.called, 'a quiet digest mints no card')
        item = st['scheduledItems'][0]
        self.assertEqual(item.get('lastRunSkipped'), 'digest-quiet')
        self.assertEqual(item['lastRunAtMs'], 10_000_000_000,
                         'the quiet period still counts as scanned')
        skips = [c[0][3] for c in logged.call_args_list
                 if c[0][2] == 'scheduled_item_skipped']
        self.assertTrue(skips and 'quiet' in skips[0].get('reason', ''))

    def test_digest_since_ts_is_the_previous_scan_stamp(self):
        # lastRunAtMs is stamped BEFORE the digest call, so the writer's
        # since_ts must use the pre-period stamp -- otherwise the window
        # collapses to zero and every scan looks quiet.
        st = _state()
        st['_villageScanSeeded'] = True
        prev = 10_000_000_000 - 88_560_000  # 24.6h ago; the seed is daily
        st['scheduledItems'] = [dict(sim._SCHEDULED_SEED_ITEM)]
        st['scheduledItems'][0]['lastRunAtMs'] = prev
        with mock.patch.object(serve, 'write_telegram_alert_digest',
                               return_value='analysis/digest.md') as w, \
                mock.patch.object(sim, 'queue_work', return_value=1):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        self.assertEqual(w.call_args[1]['since_ts'], prev / 1000.0)


class VillageScanSeedTests(unittest.TestCase):
    """Operator direction 2026-11-20: the RVP runs an HOURLY proactive
    village scan (ops/failures + ops/cards) and routes village-level
    patterns to the owning director."""

    def test_village_scan_seeds_onto_running_tank(self):
        # A tank whose scheduledItems already exists (only the v1 digest
        # seed) must still gain the hourly scan -- the old absence-only
        # seeding would never fire on a live state.
        st = _state()
        st['scheduledItems'] = [dict(sim._SCHEDULED_SEED_ITEM)]
        with mock.patch.object(sim, 'queue_work', return_value=1), \
                mock.patch.object(sim, 'serve', create=True):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        ids = [i['id'] for i in st['scheduledItems']]
        self.assertIn('sch-rvp-village-scan', ids)

    def test_village_scan_is_daily_regional_vp(self):
        item = sim._SCHEDULED_VILLAGE_SCAN_ITEM
        self.assertEqual(item['cadence'], 'daily')
        self.assertEqual(item['ownerRole'], 'regional-vp')
        self.assertEqual(item['priority'], 'high')
        self.assertEqual(sim._resolve_scheduled_owners(
            _state(), item), ['nora'])

    def test_scan_mentions_surfaces_and_routing(self):
        item = sim._SCHEDULED_VILLAGE_SCAN_ITEM
        text = item['instructions']
        # 2026-11-24: the failure surface is read with agent-NATIVE tools
        # (search_library/read_library_file/project_board/read_pulse).
        # api_call cannot reach internal endpoints (SSRF-gated loopback),
        # so the template must not command it or any /api/ops path.
        self.assertNotIn('/api/ops/', text)
        for tool in ('search_library', 'read_library_file', 'project_board',
                     'read_pulse'):
            self.assertIn(tool, text)

    def test_deleted_scan_stays_deleted(self):
        st = _state()
        st['scheduledItems'] = [dict(sim._SCHEDULED_SEED_ITEM)]
        with mock.patch.object(sim, 'queue_work', return_value=1), \
                mock.patch.object(sim, 'serve', create=True):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
            # Operator deletes the scan in the UI
            st['scheduledItems'] = [i for i in st['scheduledItems']
                                    if i['id'] != 'sch-rvp-village-scan']
            sim._scheduled_items_pass(st, now_ms=10_000_000_000 + 60_000)
        ids = [i['id'] for i in st['scheduledItems']]
        self.assertNotIn('sch-rvp-village-scan', ids)


class VillageScanEventWakeTests(unittest.TestCase):
    """2026-12-24: the scan's base cadence moved to daily, and CRITICAL
    machinery/systemic events wake it early (debounced) instead of letting
    one sit until the next base fires. An open scan card holds lastRun in
    place so mid-scan events wake a follow-up the moment it closes, and a
    >26h silent gap alerts the operator (miss guard)."""

    def _scan(self):
        return dict(sim._SCHEDULED_VILLAGE_SCAN_ITEM)

    def _db_with_rows(self, n):
        ctx = mock.MagicMock()
        ctx.__enter__ = mock.MagicMock(return_value=mock.MagicMock(
            execute=mock.MagicMock(
                return_value=mock.MagicMock(
                    fetchone=mock.MagicMock(return_value=(n,))))))
        return lambda *a, **k: ctx

    def _now(self):
        return 10_000_000_000

    def test_wake_actions_are_the_critical_subset(self):
        sql = sim._SCAN_WAKE_ACTIONS_SQL
        for action in ('model_circuit_broken', 'credits_pause',
                       'specialist_task_escalated', 'coaching_loop_escalated'):
            self.assertIn(action, sql)
        for churn in ('free_pool_fallback', 'help_signal', 'telegram_alert',
                      'credits_pause_requeue'):
            self.assertNotIn(churn, sql)

    def test_event_after_last_mint_wakes_inside_debounce(self):
        now = self._now()
        item = self._scan()
        item['lastRunAtMs'] = now - 3600 * 1000  # 1h ago; debounce is 15 min
        with mock.patch.object(serve, '_db', self._db_with_rows(1)):
            self.assertTrue(sim._scan_wake_due({}, item, now,
                                               item['lastRunAtMs']))

    def test_wake_is_debounced_and_never_fires_without_a_prior_mint(self):
        now = self._now()
        item = self._scan()
        item['lastRunAtMs'] = now - 5 * 60 * 1000  # inside the 15-min debounce
        with mock.patch.object(serve, '_db', self._db_with_rows(1)):
            self.assertFalse(sim._scan_wake_due({}, item, now,
                                                item['lastRunAtMs']))
        # No prior mint at all: the base cadence governs, no wake.
        self.assertFalse(sim._scan_wake_due({}, item, now, 0))

    def test_wake_db_failure_falls_back_to_the_base_cadence(self):
        now = self._now()
        item = self._scan()
        item['lastRunAtMs'] = now - 3600 * 1000
        with mock.patch.object(serve, '_db',
                               mock.MagicMock(side_effect=RuntimeError)):
            self.assertFalse(sim._scan_wake_due({}, item, now,
                                                item['lastRunAtMs']))

    def test_open_scan_card_holds_lastrun_in_place(self):
        now = self._now()
        st = _state()
        st['scheduledItems'] = [self._scan()]
        st['scheduledItems'][0]['lastRunAtMs'] = now - 30 * 3600 * 1000
        st['tasks'] = {'t1': {'status': 'working',
                              'title': sim._SCHEDULED_VILLAGE_SCAN_ITEM['title']}}
        with mock.patch.object(sim, '_scan_wake_due', return_value=False), \
                mock.patch.object(sim, 'queue_work', return_value=1) as qw, \
                mock.patch.object(sim, '_log_governance') as logged:
            sim._scheduled_items_pass(st, now_ms=now)
        self.assertFalse(qw.called, 'an open scan card mints no duplicate')
        self.assertEqual(st['scheduledItems'][0]['lastRunAtMs'],
                         now - 30 * 3600 * 1000,
                         'the hold must not advance lastRun')
        self.assertEqual(st['scheduledItems'][0].get('lastRunSkipped'),
                         'open-card')

    def test_critical_event_wakes_the_scan_past_the_daily_base(self):
        now = self._now()
        st = _state()
        st['scheduledItems'] = [self._scan()]
        st['scheduledItems'][0]['lastRunAtMs'] = now - 3600 * 1000  # 1h ago
        with mock.patch.object(serve, '_db', self._db_with_rows(1)), \
                mock.patch.object(sim, 'queue_work', return_value=1) as qw:
            sim._scheduled_items_pass(st, now_ms=now)
        self.assertTrue(qw.called, 'a critical event wakes the daily scan')

    def test_lastrun_still_advances_on_a_normal_daily_mint(self):
        now = self._now()
        st = _state()
        st['scheduledItems'] = [self._scan()]
        st['scheduledItems'][0]['lastRunAtMs'] = now - 30 * 3600 * 1000
        with mock.patch.object(sim, '_scan_wake_due', return_value=False), \
                mock.patch.object(sim, 'queue_work', return_value=1), \
                mock.patch.object(sim, '_log_governance'):
            sim._scheduled_items_pass(st, now_ms=now)
        self.assertEqual(st['scheduledItems'][0]['lastRunAtMs'], now)

    def test_live_hourly_item_migrates_once_and_stays_migrated(self):
        now = self._now()
        st = _state()
        st['scheduledItems'] = [{'id': 'sch-rvp-village-scan',
                                 'cadence': 'hourly',
                                 'title': 'old title',
                                 'instructions': 'old text'}]
        sim._scheduled_items_pass(st, now_ms=now)
        item = st['scheduledItems'][0]
        self.assertEqual(item['cadence'], 'daily')
        self.assertEqual(item['title'],
                         sim._SCHEDULED_VILLAGE_SCAN_ITEM['title'])
        self.assertTrue(st['_villageScanDailyMigrated'])
        # An operator edit afterwards is never overwritten.
        item['title'] = 'operator edit'
        sim._scheduled_items_pass(st, now_ms=now)
        self.assertEqual(st['scheduledItems'][0]['title'], 'operator edit')

    def test_miss_guard_alerts_once_and_skips_while_a_card_is_open(self):
        now = self._now()
        st = _state()
        st['scheduledItems'] = [self._scan()]
        st['scheduledItems'][0]['lastRunAtMs'] = now - 30 * 3600 * 1000
        with mock.patch.object(sim, '_scan_wake_due', return_value=False), \
                mock.patch.object(sim, '_telegram_send_text_sync',
                                  create=True) as ping, \
                mock.patch.object(sim, 'queue_work', return_value=1):
            sim._scheduled_items_pass(st, now_ms=now)
        self.assertTrue(ping.called, 'a 30h silent gap alerts the operator')
        # The same pass mints the overdue scan, which resets the gap; the
        # guard's own re-alert stamp is set so a wedged state re-alerts at
        # most daily.
        self.assertEqual(st['villageScanMissAlerted']['ts'], now)
        # While a scan card is open (holding lastRun), no alert fires.
        st2 = _state()
        st2['scheduledItems'] = [self._scan()]
        st2['scheduledItems'][0]['lastRunAtMs'] = now - 30 * 3600 * 1000
        st2['tasks'] = {'t1': {'status': 'working',
                               'title': sim._SCHEDULED_VILLAGE_SCAN_ITEM['title']}}
        with mock.patch.object(sim, '_scan_wake_due', return_value=False), \
                mock.patch.object(sim, '_telegram_send_text_sync',
                                  create=True) as ping2:
            sim._scheduled_items_pass(st2, now_ms=now)
        self.assertFalse(ping2.called)


class DigestTests(unittest.TestCase):
    def test_participation_inequality_lines_and_gini(self):
        # Operator direction 2026-12-02 (s3 paper, arXiv 2611.08615): the
        # digest carries a 24h contribution-inequality metric. Counts come
        # from their own action_log query, keyed per agent.
        now = datetime.datetime(2026, 12, 2, 10, 0,
                                tzinfo=datetime.timezone.utc).timestamp()
        written = {}

        class FakeFile:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, text):
                written['text'] = text

        alerts = [(now - 3600, json.dumps({'preview':
            '[AI Think Tank] Failure: A content run was abandoned\n\nAgent: marcus'}))]
        contributions = [('ada', 5), ('ben', 1), ('cy', 1), ('dee', 1),
                         ('ev', 1), ('fay', 1)]

        def execute(sql, *params):
            result = mock.MagicMock()
            result.fetchall.return_value = (
                contributions if 'GROUP BY agent_id' in sql else alerts)
            return result

        with mock.patch.object(serve, '_db') as db, \
                mock.patch.object(serve, '_safe_library_path',
                                  return_value='/tmp/digest.md'), \
                mock.patch.object(serve, 'log_action'), \
                mock.patch('builtins.open', return_value=FakeFile()), \
                mock.patch.object(serve.os.path, 'dirname',
                                  return_value='/tmp'):
            conn = mock.MagicMock()
            conn.execute.side_effect = execute
            db.return_value.__enter__.return_value = conn
            serve.write_telegram_alert_digest(now=now)
        text = written['text']
        self.assertIn('Participation inequality (24h trend', text)
        self.assertIn('10 actions across 6 agents', text)
        # Sorted [1,1,1,1,1,5]: Gini = 2*45/(6*10) - 7/6 = 0.33
        self.assertIn('Gini: 0.33', text)
        self.assertIn('ada: 5', text)

    def test_participation_concentration_flag(self):
        now = datetime.datetime(2026, 12, 2, 10, 0,
                                tzinfo=datetime.timezone.utc).timestamp()
        written = {}

        class FakeFile:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, text):
                written['text'] = text

        alerts = [(now - 60, json.dumps({'preview':
            '[AI Think Tank] Failure: A content run was abandoned\n\nAgent: marcus'}))]
        contributions = [('tycoon', 14)] + [
            (f'agent{i}', 1) for i in range(7)]

        def execute(sql, *params):
            result = mock.MagicMock()
            result.fetchall.return_value = (
                contributions if 'GROUP BY agent_id' in sql else alerts)
            return result

        with mock.patch.object(serve, '_db') as db, \
                mock.patch.object(serve, '_safe_library_path',
                                  return_value='/tmp/digest.md'), \
                mock.patch.object(serve, 'log_action'), \
                mock.patch('builtins.open', return_value=FakeFile()), \
                mock.patch.object(serve.os.path, 'dirname',
                                  return_value='/tmp'):
            conn = mock.MagicMock()
            conn.execute.side_effect = execute
            db.return_value.__enter__.return_value = conn
            serve.write_telegram_alert_digest(now=now)
        self.assertIn('CONCENTRATION', written['text'])

    def test_participation_alone_never_makes_a_window_noisy(self):
        # Quiet-window rule (owner direction 2026-11-20): routine plumbing
        # must not manufacture digests. The trend section is plumbing; only
        # alerts, internal signals, or integrity anomalies are a result.
        now = datetime.datetime(2026, 12, 2, 10, 0,
                                tzinfo=datetime.timezone.utc).timestamp()
        contributions = [('ada', 5), ('ben', 1)]

        def execute(sql, *params):
            result = mock.MagicMock()
            result.fetchall.return_value = (
                contributions if 'GROUP BY agent_id' in sql else [])
            return result

        with mock.patch.object(serve, '_db') as db, \
                mock.patch.object(serve, 'log_action') as logged:
            conn = mock.MagicMock()
            conn.execute.side_effect = execute
            db.return_value.__enter__.return_value = conn
            path = serve.write_telegram_alert_digest(now=now)
        self.assertIsNone(path)
        actions = [c.args[1] for c in logged.call_args_list
                   if len(c.args) > 1]
        self.assertIn('telegram_digest_quiet', actions)

    def test_gini_formula(self):
        self.assertEqual(serve._gini([]), 0.0)
        self.assertEqual(serve._gini([0, 0]), 0.0)
        self.assertEqual(serve._gini([1, 1, 1, 1]), 0.0)
        # Sorted [0,0,0,9]: Gini = 2*36/(4*9) - 5/4 = 0.75
        self.assertEqual(serve._gini([0, 0, 0, 9]), 0.75)
        self.assertGreater(serve._gini([1, 2, 3]), 0.0)

    def test_digest_writes_grouped_alerts_to_the_library(self):
        now = datetime.datetime(2026, 11, 7, 19, 0,
                                tzinfo=datetime.timezone.utc).timestamp()
        rows = [
            (now - 3600, json.dumps({'preview':
                '[AI Think Tank] Failure: A content run was abandoned\n\nAgent: marcus'})),
            (now - 1800, json.dumps({'preview':
                '[AI Think Tank] Failure: A content run was abandoned\n\nAgent: tucker'})),
            (now - 60, json.dumps({'preview':
                '[AI Think Tank] OpenRouter credits restored\n\nRemaining $14.02.'})),
        ]
        written = {}

        class FakeFile:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, text):
                written['text'] = text

        with mock.patch.object(serve, '_db') as db, \
                mock.patch.object(serve, '_safe_library_path',
                                  return_value='/tmp/digest.md'), \
                mock.patch.object(serve, 'log_action'), \
                mock.patch('builtins.open', return_value=FakeFile()), \
                mock.patch.object(serve.os.path, 'dirname',
                                  return_value='/tmp'):
            conn = mock.MagicMock()
            conn.execute.return_value.fetchall.return_value = rows
            db.return_value.__enter__.return_value = conn
            path = serve.write_telegram_alert_digest(now=now)
        self.assertEqual(path, serve.telegram_digest_scan_path(now))
        text = written['text']
        self.assertIn('Total alerts: 3', text)
        self.assertIn('A content run was abandoned (x2)', text)
        self.assertIn('marcus', text)
        self.assertIn('OpenRouter credits restored (x1)', text)

    def test_digest_path_is_stable_per_day(self):
        self.assertEqual(serve.telegram_digest_path('2026-11-07'),
                         'analysis/telegram-alert-digest-2026-11-07.md')

    def test_digest_carries_internal_tank_signals(self):
        # Owner direction 2026-11-11: governance events that never ping the
        # operator's Telegram (pattern suppressions, freezes, cap closures,
        # churn storms, hollow grades) must reach the VP's triage feed, or
        # the sweep cannot act like a live operator monitoring session.
        now = datetime.datetime(2026, 11, 11, 5, 0,
                                tzinfo=datetime.timezone.utc).timestamp()
        telegram_rows = [(now - 3600, json.dumps({'preview':
            '[AI Think Tank] Failure: A content run was abandoned\n\nAgent: tucker'}))]
        internal_rows = [
            (now - 3500, 'card_pattern_suppressed', json.dumps(
                {'taskId': 'task-33797', 'pattern': 'title:Submit the x'})),
            (now - 3400, 'grade_artifact_mismatch', json.dumps(
                {'task': 'task-33799', 'grade': 0.0})),
            (now - 3300, 'task_requeued_unreachable', json.dumps(
                {'agent': 'piper', 'room': 'observatory'})),
            (now - 3200, 'finding_triage_unsure', json.dumps(
                {'headline': 'login endpoint returns 500',
                 'choice': 'file_bug', 'confidence': 0.31,
                 'floor': 0.6, 'taskId': 'task-35601'})),
        ]
        written = {}

        class FakeFile:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, text):
                written['text'] = text

        def fake_db():
            conn = mock.MagicMock()

            def execute(sql, *params):
                m = mock.MagicMock()
                if 'telegram_sent' in sql:
                    m.fetchall.return_value = telegram_rows
                else:
                    m.fetchall.return_value = internal_rows
                return m

            conn.execute.side_effect = execute
            return mock.MagicMock(__enter__=lambda s: conn,
                                  __exit__=lambda s, *a: False)

        with mock.patch.object(serve, '_db', fake_db), \
                mock.patch.object(serve, '_safe_library_path',
                                  return_value='/tmp/digest.md'), \
                mock.patch.object(serve, 'log_action') as la, \
                mock.patch('builtins.open', return_value=FakeFile()), \
                mock.patch.object(serve.os.path, 'dirname',
                                  return_value='/tmp'):
            path = serve.write_telegram_alert_digest(now=now)
        self.assertIsNotNone(path)
        text = written['text']
        self.assertIn('Internal tank signals', text)
        # Family headers carry the latest-occurrence age (2026-12-01) so
        # the scan agent can tell a STALE family from a recurring one.
        self.assertIn('card_pattern_suppressed (x1, latest 1.0h ago)', text)
        self.assertIn('card_pattern_suppressed (x1', text)
        self.assertIn('grade_artifact_mismatch (x1, latest 0.9h ago)', text)
        self.assertIn('task_requeued_unreachable (x1, latest 0.9h ago)', text)
        self.assertIn('piper could not reach observatory', text)
        self.assertIn('finding_triage_unsure (x1, latest 0.9h ago)', text)
        self.assertIn('login endpoint returns 500 (file_bug @ 0.31)', text)
        # The log row records the internal counts so the operator can see the
        # feed is no longer blind.
        counts = la.call_args[0][2]
        self.assertEqual(counts['internalSignals'], 4)
        self.assertEqual(counts['internalClasses'], 4)

    def test_digest_excludes_quiet_window_scheduled_skips(self):
        # 2026-12-01: a quiet digest window is the machinery working as
        # designed (owner direction 2026-11-20), NOT a signal. Reporting
        # quiet-window skips turned 78 normal skips into a "recurring
        # problem" the hourly scan re-reported every hour -- the [AUDIT]
        # bug-churn loop. Other skip reasons still surface.
        written = {}
        now = datetime.datetime(2026, 12, 1, 5, 0,
                                tzinfo=datetime.timezone.utc).timestamp()
        telegram_rows = []
        internal_rows = [
            (now - 3500, 'scheduled_item_skipped', json.dumps(
                {'id': 'sch-a', 'reason': 'telegram digest window was quiet '
                                          '(no alerts, no internal signals)'})),
            (now - 3400, 'scheduled_item_skipped', json.dumps(
                {'id': 'sch-b', 'reason': 'no live holder for ownerRole '
                                          'regional-vp'})),
            (now - 3300, 'scheduled_item_disabled', json.dumps(
                {'id': 'sch-c', 'reason': '10 consecutive failed outcomes'})),
        ]

        def fake_db():
            conn = mock.MagicMock()

            def execute(sql, *params):
                m = mock.MagicMock()
                if 'telegram_sent' in sql:
                    m.fetchall.return_value = telegram_rows
                else:
                    m.fetchall.return_value = internal_rows
                return m

            conn.execute.side_effect = execute
            return mock.MagicMock(__enter__=lambda s: conn,
                                  __exit__=lambda s, *a: False)

        def fake_open(*a, **k):
            class Writer:
                def __enter__(self2):
                    return self2

                def __exit__(self2, *a2):
                    return False

                def write(self2, text):
                    written['text'] = text
            return Writer()

        with mock.patch.object(serve, '_db', fake_db), \
                mock.patch.object(serve, '_safe_library_path',
                                  return_value='/tmp/digest.md'), \
                mock.patch.object(serve, 'log_action') as la, \
                mock.patch('builtins.open', fake_open), \
                mock.patch.object(serve.os.path, 'dirname',
                                  return_value='/tmp'):
            path = serve.write_telegram_alert_digest(now=now)
        self.assertIsNotNone(path)
        text = written['text']
        self.assertIn('scheduled_item_skipped (x1', text)
        self.assertIn('no live holder', text)
        self.assertIn('scheduled_item_disabled (x1', text)
        self.assertNotIn('quiet', text.split('Internal tank signals')[1])

    def test_digest_carries_selfedit_integrity_reconciliation(self):
        # Owner direction 2026-11-14: the normalized-deviation review found
        # selfedit deviations this scan could not see. The digest must
        # surface the 7d selfedit trend, unescalated approved/fired windows,
        # and staging growth next to the alerts.
        now = datetime.datetime(2026, 11, 14, 12, 0,
                                tzinfo=datetime.timezone.utc).timestamp()
        telegram_rows = [(now - 3600, json.dumps({'preview':
            '[AI Think Tank] Failure: A content run was abandoned\n\nAgent: tucker'}))]
        integrity_rows = {
            'action_log': [('self_edit_rolled_back', 2),
                           ('selfedit_crashed', 1)],
            'unescalated': [('win-19e1a3a954', 'approved', now - 14400)],
        }
        written = {}

        class FakeFile:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, text):
                written['text'] = text

        def fake_db():
            conn = mock.MagicMock()

            def execute(sql, *params):
                m = mock.MagicMock()
                if 'telegram_sent' in sql or 'card_pattern_suppressed' in sql:
                    m.fetchall.return_value = telegram_rows
                elif 'GROUP BY action' in sql:
                    m.fetchall.return_value = integrity_rows['action_log']
                elif 'dormancy_windows' in sql:
                    m.fetchall.return_value = integrity_rows['unescalated']
                else:
                    m.fetchall.return_value = []
                return m

            conn.execute.side_effect = execute
            return mock.MagicMock(__enter__=lambda s: conn,
                                  __exit__=lambda s, *a: False)

        with mock.patch.object(serve, '_db', fake_db), \
                mock.patch.object(serve, '_safe_library_path',
                                  return_value='/tmp/digest.md'), \
                mock.patch.object(serve, 'log_action'), \
                mock.patch('builtins.open', return_value=FakeFile()), \
                mock.patch.object(serve, '_staging_usage',
                                  return_value=(2 * 1024 * 1024 * 1024, 410)), \
                mock.patch.object(serve.os.path, 'dirname',
                                  return_value='/tmp'):
            path = serve.write_telegram_alert_digest(now=now)
        self.assertIsNotNone(path)
        text = written['text']
        self.assertIn('Selfedit integrity', text)
        self.assertIn('rollbacks=2', text)
        self.assertIn('selfedit_crashed=1', text)
        self.assertIn('win-19e1a3a954', text)
        self.assertIn('NO escalation_id and NO validator', text)
        self.assertIn('2048 MB in 410 files', text)

    def test_digest_quiet_window_writes_nothing(self):
        # Owner direction 2026-11-20: a completely quiet window (no alerts,
        # no internal signals, no integrity anomalies) skips the file and
        # the card. Routine trend plumbing does not make a window noisy.
        now = datetime.datetime(2026, 11, 20, 9, 0,
                                tzinfo=datetime.timezone.utc).timestamp()

        def fake_db():
            conn = mock.MagicMock()
            conn.execute.return_value.fetchall.return_value = []
            return mock.MagicMock(__enter__=lambda s: conn,
                                  __exit__=lambda s, *a: False)

        with mock.patch.object(serve, '_db', fake_db), \
                mock.patch.object(serve, 'log_action') as la, \
                mock.patch.object(serve, '_staging_usage',
                                  return_value=(0, 0)), \
                mock.patch('builtins.open') as op:
            path = serve.write_telegram_alert_digest(now=now)
        self.assertIsNone(path, 'a quiet window returns None, not a path')
        self.assertFalse(op.called, 'no digest file is written')
        la.call_args  # the writer logged SOMETHING
        self.assertEqual(la.call_args[0][1], 'telegram_digest_quiet')

    def test_digest_integrity_anomaly_is_never_quiet(self):
        # An unescalated approved/fired window is a real finding: the scan
        # must surface it even when the alert + signal feeds are empty.
        now = datetime.datetime(2026, 11, 20, 10, 0,
                                tzinfo=datetime.timezone.utc).timestamp()
        written = {}

        class FakeFile:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, text):
                written['text'] = text

        def fake_db():
            conn = mock.MagicMock()

            def execute(sql, *params):
                m = mock.MagicMock()
                if 'dormancy_windows' in sql:
                    m.fetchall.return_value = [
                        ('win-quiet1', 'approved', now - 7200)]
                else:
                    m.fetchall.return_value = []
                return m

            conn.execute.side_effect = execute
            return mock.MagicMock(__enter__=lambda s: conn,
                                  __exit__=lambda s, *a: False)

        with mock.patch.object(serve, '_db', fake_db), \
                mock.patch.object(serve, '_safe_library_path',
                                  return_value='/tmp/digest.md'), \
                mock.patch.object(serve, 'log_action'), \
                mock.patch('builtins.open', return_value=FakeFile()), \
                mock.patch.object(serve, '_staging_usage',
                                  return_value=(0, 0)), \
                mock.patch.object(serve.os.path, 'dirname',
                                  return_value='/tmp'):
            path = serve.write_telegram_alert_digest(now=now)
        self.assertIsNotNone(path)
        self.assertIn('NO escalation_id and NO validator', written['text'])

    def test_digest_writes_a_unique_file_per_scan(self):
        # A 30-min scan must NOT overwrite the day's earlier digests (the
        # RVP's second scan once read a 0-alert rolling window where the
        # 24h triage source had been).
        import datetime
        t1 = datetime.datetime(2026, 11, 7, 21, 47,
                               tzinfo=datetime.timezone.utc).timestamp()
        t2 = datetime.datetime(2026, 11, 7, 22, 17,
                               tzinfo=datetime.timezone.utc).timestamp()
        p1 = serve.telegram_digest_scan_path(t1)
        p2 = serve.telegram_digest_scan_path(t2)
        self.assertEqual(p1, 'analysis/telegram-alert-digest-2026-11-07-2147.md')
        self.assertNotEqual(p1, p2)


class ScheduleApiTests(unittest.TestCase):
    def _client(self):
        from fastapi.testclient import TestClient
        return TestClient(serve.app)

    def test_create_requires_owner_role_and_cadence(self):
        c = self._client()
        with mock.patch.object(serve, 'verify_session', return_value=True):
            r = c.post('/api/intent/schedule-recurring', json={'title': 'x'})
            self.assertEqual(r.status_code, 400)
            r = c.post('/api/intent/schedule-recurring',
                       json={'title': 'x', 'ownerRole': 'wizard',
                             'cadence': 'daily'})
            self.assertEqual(r.status_code, 400)
            self.assertIn('ownerRole', r.json()['error'])

    def test_create_list_edit_delete_round_trip(self):
        st = _state()
        c = self._client()
        with mock.patch.object(serve, 'verify_session', return_value=True), \
                mock.patch.object(serve, 'get_state_from_db',
                                  return_value=st), \
                mock.patch.object(serve, 'save_state_to_db',
                                  return_value=True):
            r = c.post('/api/intent/schedule-recurring', json={
                'title': 'Quarterly review of the technical agreements',
                'ownerRole': 'senior-director', 'cadence': 'quarterly',
                'deliverable': 'report'})
            self.assertEqual(r.status_code, 200, r.text)
            sid = r.json()['item']['id']
            r = c.get('/api/schedules')
            self.assertIn(sid, [i['id'] for i in r.json()['items']])
            r = c.patch(f'/api/schedules/item/{sid}', json={'enabled': False})
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.json()['item']['enabled'])
            r = c.delete(f'/api/schedules/item/{sid}')
            self.assertEqual(r.status_code, 200)
            r = c.get('/api/schedules')
            self.assertNotIn(sid, [i['id'] for i in r.json()['items']])


if __name__ == '__main__':
    unittest.main()


class DigestOnlyAlerts(unittest.TestCase):
    """Digest-only alerts land in the digest scan but never ping Telegram
    immediately (operator direction 2026-11-09): a card-pattern suppression
    is the loop stopper working, not a live failure."""

    def test_digest_scan_includes_digest_only_rows(self):
        # serve.py execs server/serve_parts/*.py at import; assert against
        # the parts source, not the shim.
        parts = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))),
            'server', 'serve_parts')
        src = open(os.path.join(parts, '425_scheduled_items.py'),
                   encoding='utf-8').read()
        self.assertIn("'telegram_sent', 'telegram_digest_only'", src,
                      'the digest scan reads telegram_digest_only rows')

    def test_stopper_uses_digest_only_channel(self):
        parts = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))),
            'village', 'sim_parts')
        src = open(os.path.join(parts, '070__fire_decision.py'),
                   encoding='utf-8').read()
        block = src[src.index('def _stop_card_pattern'):]
        block = block[:block.index('\ndef ', 10)]
        self.assertNotIn('send_player_telegram_sync', block,
                         'suppression must not ping Telegram directly')
        self.assertIn('telegram_digest_only', block,
                      'suppression logs a digest-only row instead')

class ScanSignalCadence(unittest.TestCase):
    """Operator directive 2026-12-22: the village scan modulates its cadence
    on fresh signal volume -- quiet hours stretch (capped), a hot sprint
    shortens, and one busy hour re-normalizes. Every evaluation failure
    falls back to the fixed hour."""

    def _item(self):
        import sim as _sim
        return dict(_sim._SCHEDULED_VILLAGE_SCAN_ITEM)

    def test_hot_surface_sprints_to_thirty_minutes(self):
        import sim as _sim
        import serve
        with unittest.mock.patch.object(serve, '_db', self._db_with_rows(9)):
            got = _sim._scan_signal_interval_ms(self._state(), self._item(),
                                                _now_ms(), 3600 * 1000)
        assert got == _sim._SCAN_HOT_INTERVAL_MS

    def test_quiet_hours_stretch_and_compound_to_the_cap(self):
        import sim as _sim
        import serve
        st = self._state()
        with unittest.mock.patch.object(serve, '_db', self._db_with_rows(0)):
            first = _sim._scan_signal_interval_ms(st, self._item(),
                                                  _now_ms(), 3600 * 1000)
            second = _sim._scan_signal_interval_ms(st, self._item(),
                                                   _now_ms(), 3600 * 1000)
        assert first == 7200 * 1000
        assert second == 3 * 3600 * 1000
        st['scheduledItemsQuietHours']['quiet:sch-rvp-village-scan'] = 99
        with unittest.mock.patch.object(serve, '_db', self._db_with_rows(0)):
            capped = _sim._scan_signal_interval_ms(st, self._item(),
                                                   _now_ms(), 3600 * 1000)
        assert capped == _sim._SCAN_STRETCH_CAP_MS

    def test_one_busy_hour_renormalizes_and_db_failure_falls_back(self):
        import sim as _sim
        st = self._state()
        st['scheduledItemsQuietHours'] = {'quiet:sch-rvp-village-scan': 5}
        with unittest.mock.patch.object(serve, '_db', self._db_with_rows(2)):
            got = _sim._scan_signal_interval_ms(st, self._item(),
                                                _now_ms(), 3600 * 1000)
        assert got == 3600 * 1000
        assert st['scheduledItemsQuietHours']['quiet:sch-rvp-village-scan'] == 0
        with unittest.mock.patch.object(serve, '_db',
                                        unittest.mock.MagicMock(side_effect=RuntimeError)):
            back = _sim._scan_signal_interval_ms(st, self._item(),
                                                 _now_ms(), 3600 * 1000)
        assert back == 3600 * 1000

    def _state(self):
        return {}

    def _db_with_rows(self, n):
        ctx = unittest.mock.MagicMock()
        ctx.__enter__ = unittest.mock.MagicMock(return_value=unittest.mock.MagicMock(
            execute=unittest.mock.MagicMock(
                return_value=unittest.mock.MagicMock(
                    fetchone=unittest.mock.MagicMock(return_value=(n,))))))
        return lambda *a, **k: ctx


def _now_ms():
    import time
    return int(time.time() * 1000)


class ErrorsForumItemTests(unittest.TestCase):
    """The errors board cadence (operator direction 2026-12-28): one daily
    taskType 'forum' card, owned by the regional VP, that harvests the last
    day's error classes and posts to the 'errors' board."""

    def test_seeds_once_ensure_by_id_with_marker(self):
        st = _state()
        st['_villageScanSeeded'] = True
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw, \
                mock.patch.object(sim, 'serve', create=True):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        ids = [i['id'] for i in st['scheduledItems']]
        self.assertIn('sch-errors-forum', ids)
        self.assertTrue(st['_errorsForumSeeded'])
        self.assertTrue(qw.called)
        # The first due mint is the digest scan (daily at 10_000_000_000) --
        # the errors item stamps lastRunAtMs on its own due check, so a
        # second pass inside the day must not mint another forum card.
        minted_titles = [c[0][1][0].get('title') for c in qw.call_args_list]
        self.assertNotIn(sim._SCHEDULED_ERRORS_FORUM_ITEM['title'],
                         minted_titles)

    def test_deleted_item_stays_deleted(self):
        st = _state()
        st['_villageScanSeeded'] = True
        st['_errorsForumSeeded'] = True
        st['scheduledItems'] = [dict(sim._SCHEDULED_SEED_ITEM)]
        with mock.patch.object(sim, 'queue_work', return_value=1):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        ids = [i['id'] for i in st['scheduledItems']]
        self.assertNotIn('sch-errors-forum', ids,
                         'the operator deleted the seed; it stays deleted')

    def test_forum_card_mint_shape(self):
        st = _state()
        st['_villageScanSeeded'] = True
        st['scheduledItems'] = [dict(sim._SCHEDULED_ERRORS_FORUM_ITEM)]
        with mock.patch.object(sim, 'queue_work', return_value=1) as qw, \
                mock.patch.object(sim, 'serve', create=True):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        self.assertTrue(qw.called)
        item = qw.call_args[0][1][0]
        self.assertEqual(item['title'],
                         sim._SCHEDULED_ERRORS_FORUM_ITEM['title'])
        self.assertEqual(item['assignedTo'], 'nora')
        self.assertTrue(item['directedTo'])
        self.assertEqual(item['taskType'], 'forum')
        self.assertIn('forum', item['feature'])

    def test_v2_migration_refreshes_instructions_once(self):
        st = _state()
        st['_villageScanSeeded'] = True
        st['_errorsForumSeeded'] = True
        old = 'pre-global-boards instructions'
        st['scheduledItems'] = [{
            'id': 'sch-errors-forum', 'title': 'stale title',
            'cadence': 'daily', 'ownerRole': 'regional-vp',
            'taskType': 'forum', 'instructions': old,
            'enabled': True, 'lastRunAtMs': 0,
        }]
        with mock.patch.object(sim, 'queue_work', return_value=1), \
                mock.patch.object(sim, 'serve', create=True):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000)
        item = next(i for i in st['scheduledItems']
                    if i['id'] == 'sch-errors-forum')
        self.assertEqual(item['instructions'],
                         sim._SCHEDULED_ERRORS_FORUM_ITEM['instructions'])
        self.assertIn('infra', item['instructions'])
        self.assertTrue(st['_errorsForumV2Migrated'])
        # A second pass does not re-apply (the operator may edit afterwards).
        item['instructions'] = 'operator edit'
        with mock.patch.object(sim, 'queue_work', return_value=1), \
                mock.patch.object(sim, 'serve', create=True):
            sim._scheduled_items_pass(st, now_ms=10_000_000_000 + 60_000)
        self.assertEqual(item['instructions'], 'operator edit')


    def test_owner_role_regional_vp(self):
        self.assertEqual(
            sim._resolve_scheduled_owners(
                _state(), {'ownerRole': 'regional-vp'}), ['nora'])
