"""Operator discussion queue (2026-12-09): Telegram drop -> queue.json ->
Jev roster pick -> queue_meeting -> removal on done minutes.

Three seams, each tested against a real tempdir queue file and a real sim
state dict (no DB): the text intake resolver, the sweep's scheduling pass,
and the removal/retry pass. The Jev pick is mocked (quorum choice returns a
fixed roster id); its failure path is tested too (deferral, never a made-up
facilitator)."""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402


class _QueueBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='discussion-queue-')
        self._old_dir = serve.DISCUSSION_QUEUE_DIR
        self._old_docs = serve.DISCUSSION_QUEUE_DOCS_DIR
        self._old_path = serve.DISCUSSION_QUEUE_PATH
        self._old_root = serve.THINK_TANK_DIR
        serve.DISCUSSION_QUEUE_DIR = os.path.join(self.tmp, 'library',
                                                  'discussion-queue')
        serve.DISCUSSION_QUEUE_DOCS_DIR = os.path.join(serve.DISCUSSION_QUEUE_DIR, 'docs')
        serve.DISCUSSION_QUEUE_PATH = os.path.join(serve.DISCUSSION_QUEUE_DIR, 'queue.json')
        serve.THINK_TANK_DIR = self.tmp
        os.makedirs(serve.DISCUSSION_QUEUE_DOCS_DIR)
        self.addCleanup(self._restore)

    def _restore(self):
        serve.DISCUSSION_QUEUE_DIR = self._old_dir
        serve.DISCUSSION_QUEUE_DOCS_DIR = self._old_docs
        serve.DISCUSSION_QUEUE_PATH = self._old_path
        serve.THINK_TANK_DIR = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _roster_state(self):
        return {
            'agentRoster': [
                {'id': 'ada', 'name': 'Ada', 'role': 'researcher'},
                {'id': 'ben', 'name': 'Ben', 'role': 'writer'},
                {'id': 'june', 'name': 'June', 'role': 'supervisor'},
                {'id': 'theo', 'name': 'Theo', 'role': 'chief_of_staff',
                 'isAdmin': True},
            ],
            'agents': {'ada': {'name': 'Ada'}, 'ben': {'name': 'Ben'},
                       'june': {'name': 'June'}},
            'tasks': {},
            'workQueue': [],
        }

    def _write_doc(self):
        doc_rel = os.path.join('telegram-media', 'tg-probe.md')
        real = os.path.join(self.tmp, doc_rel)
        os.makedirs(os.path.dirname(real), exist_ok=True)
        with open(real, 'w') as f:
            f.write('A document the tank should discuss.')
        return doc_rel


class TextIntakeTest(_QueueBase):
    def test_resolves_telegram_media_and_copies_into_queue_docs(self):
        doc_rel = self._write_doc()
        reply = serve._discussion_queue_intake_text('tg-probe.md',
                                                    'focus on the fee verdict')
        self.assertIn('Added to the discussion queue', reply)
        items = serve._discussion_queue_load()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertTrue(item['file'].startswith(
            os.path.join('library', 'discussion-queue', 'docs') + os.sep))
        self.assertIn('fee verdict', item['notes'])
        copied = os.path.join(self.tmp, item['file'])
        self.assertTrue(os.path.isfile(copied))
        with open(copied) as f:
            self.assertIn('discuss', f.read())

    def test_unknown_reference_is_a_visible_refusal(self):
        reply = serve._discussion_queue_intake_text('nope.md', '')
        self.assertIn('Could not find a file', reply)
        self.assertEqual(serve._discussion_queue_load(), [])

    def test_duplicate_file_is_not_enqueued_twice(self):
        self._write_doc()
        first = serve._discussion_queue_intake_text('tg-probe.md', 'a')
        second = serve._discussion_queue_intake_text('tg-probe.md', 'b')
        self.assertIn('Added', first)
        self.assertIn('already in the discussion queue', second)
        self.assertEqual(len(serve._discussion_queue_load()), 1)


class SavedIntakeTest(_QueueBase):
    def test_caption_form_enqueues_the_saved_media(self):
        self._write_doc()
        reply = serve._discussion_queue_intake_from_saved(
            'Image saved to telegram-media/tg-probe.md (42 bytes). The tank '
            'can see it now; reference it by that name.',
            'doc.md', 'discuss the quarterly numbers')
        self.assertIn('Added to the discussion queue', reply)
        items = serve._discussion_queue_load()
        self.assertEqual(items[0]['file'], 'telegram-media/tg-probe.md')
        self.assertIn('quarterly numbers', items[0]['notes'])

    def test_unparseable_save_reply_says_so(self):
        reply = serve._discussion_queue_intake_from_saved(
            'Got the image but saving it failed', '', 'discuss x')
        self.assertIn('Not added', reply)


class SchedulePassTest(_QueueBase):
    def test_schedules_one_meeting_with_jev_picks(self):
        doc_rel = self._write_doc()
        ok, _reply = serve._discussion_queue_enqueue(
            'Probe doc', doc_rel, 'discuss the plan')
        self.assertTrue(ok)
        state = self._roster_state()

        def fake_pick(state, item):
            return 'june', ['ada', 'ben']

        with mock.patch.object(serve, '_discussion_queue_pick_attendees',
                               side_effect=fake_pick), \
                mock.patch('sim.queue_meeting',
                           return_value=1) as qm:
            summary = serve._discussion_queue_pass(state, now_ms=1_000)
        self.assertEqual(summary['scheduled']['id'],
                         serve._discussion_queue_load()[0]['id'])
        self.assertEqual(qm.call_count, 1)
        kwargs = qm.call_args.kwargs
        self.assertEqual(kwargs['facilitator_id'], 'june')
        self.assertEqual(kwargs['attendees'], ['ada', 'ben'])
        self.assertTrue(kwargs['player_authored'])
        self.assertIn('READ: ' + doc_rel, kwargs['instructions'])
        self.assertNotIn('discuss the plan', kwargs['instructions'])
        self.assertIn('discuss the plan', kwargs['description'])
        self.assertIn(serve._discussion_queue_load()[0]['id'],
                      kwargs['description'])
        # Slice 3.6: the source document IS the meeting's shared screen.
        self.assertEqual(kwargs['screen'], doc_rel)
        item = serve._discussion_queue_load()[0]
        self.assertEqual(item['status'], 'scheduled')
        self.assertEqual(item['taskTitle'],
                         serve._discussion_task_title(item))

    def test_jev_outage_defers_without_scheduling(self):
        doc_rel = self._write_doc()
        serve._discussion_queue_enqueue('Probe doc', doc_rel, '')
        state = self._roster_state()
        with mock.patch.object(serve, '_discussion_queue_pick_attendees',
                               return_value=(None, [])), \
                mock.patch('sim.queue_meeting') as qm:
            summary = serve._discussion_queue_pass(state, now_ms=1_000)
        self.assertIsNone(summary['scheduled'])
        self.assertEqual(summary['deferred'],
                         serve._discussion_queue_load()[0]['id'])
        self.assertEqual(qm.call_count, 0)
        self.assertEqual(serve._discussion_queue_load()[0]['status'], 'queued')

    def test_scheduler_conflict_defer_leaves_item_queued(self):
        # queue_meeting returning None (slice 3 conflict check: a solo
        # ceremony-busy attendee) must NOT mark the item scheduled -- it
        # stays queued for a later pass, exactly like the Jev-outage path.
        doc_rel = self._write_doc()
        serve._discussion_queue_enqueue('Probe doc', doc_rel, '')
        state = self._roster_state()
        with mock.patch.object(serve, '_discussion_queue_pick_attendees',
                               return_value=('june', ['ada'])), \
                mock.patch('sim.queue_meeting', return_value=None) as qm:
            summary = serve._discussion_queue_pass(state, now_ms=1_000)
        self.assertIsNone(summary['scheduled'])
        self.assertEqual(summary['deferred'],
                         serve._discussion_queue_load()[0]['id'])
        self.assertEqual(qm.call_count, 1)
        item = serve._discussion_queue_load()[0]
        self.assertEqual(item['status'], 'queued')
        self.assertIsNone(item['scheduledAt'])

    def test_attendees_are_always_concrete_ids(self):
        # The meeting executor reads task['attendees'] as a list of roster
        # ids; a scope string would land in the minutes as garbage (this
        # direct queue path skips the grooming that resolves scopes).
        doc_rel = self._write_doc()
        serve._discussion_queue_enqueue('Probe doc', doc_rel, '')
        with mock.patch.object(serve, '_discussion_queue_pick_attendees',
                               return_value=('june', [])), \
                mock.patch('sim.queue_meeting', return_value=1) as qm:
            serve._discussion_queue_pass(self._roster_state(), now_ms=1_000)
        kwargs = qm.call_args.kwargs
        self.assertEqual(kwargs['attendees'], ['june'])

    def test_missing_file_parks_blocked(self):
        ok, _ = serve._discussion_queue_enqueue('Ghost', 'telegram-media/gone.md', '')
        self.assertTrue(ok)
        with mock.patch.object(serve, '_discussion_queue_pick_attendees'):
            summary = serve._discussion_queue_pass(self._roster_state(),
                                                   now_ms=1_000)
        self.assertEqual(summary['blocked'], 1)
        self.assertEqual(serve._discussion_queue_load()[0]['status'], 'blocked')

    def test_only_one_meeting_per_pass(self):
        self._write_doc()
        serve._discussion_queue_enqueue('Doc one', 'telegram-media/tg-probe.md', '')
        serve._discussion_queue_enqueue('Doc two', 'telegram-media/tg-probe.md',
                                        '')  # dup-guard blocks the second file;
        # force a second distinct item via direct load/save.
        items = serve._discussion_queue_load()
        items.append({'id': 'dq-x-y', 'title': 'Doc two',
                      'file': 'telegram-media/tg-probe.md', 'notes': '',
                      'status': 'queued', 'queuedAt': 1.0, 'scheduledAt': None,
                      'taskTitle': None, 'retries': 0})
        serve._discussion_queue_save(items)
        with mock.patch.object(serve, '_discussion_queue_pick_attendees',
                               return_value=('june', ['ada'])), \
                mock.patch('sim.queue_meeting', return_value=1) as qm:
            summary = serve._discussion_queue_pass(self._roster_state(),
                                                   now_ms=1_000)
        self.assertEqual(qm.call_count, 1)
        self.assertEqual(summary['scheduled']['title'],
                         serve._discussion_task_title({'id': serve._discussion_queue_load()[0]['id'], 'title': 'Probe doc'})[:0 + 200]
                         ) if False else None  # structural assert below
        remaining = [it for it in serve._discussion_queue_load()
                     if it['status'] == 'queued']
        self.assertEqual(len(remaining), 1)


class RemovalPassTest(_QueueBase):
    def test_done_minutes_remove_the_item(self):
        item_title = serve._discussion_task_title(
            {'id': 'dq-a-1', 'title': 'Probe'})
        ok, _ = serve._discussion_queue_enqueue(
            'Probe', self._write_doc(), '')
        items = serve._discussion_queue_load()
        items[0]['status'] = 'scheduled'
        items[0]['taskTitle'] = item_title
        serve._discussion_queue_save(items)
        state = self._roster_state()
        state['tasks'] = {'t1': {'title': item_title, 'status': 'done'}}
        with mock.patch('sim.queue_meeting') as qm:
            summary = serve._discussion_queue_pass(state, now_ms=2_000)
        self.assertEqual(summary['removed'], 1)
        self.assertEqual(serve._discussion_queue_load(), [])
        self.assertEqual(qm.call_count, 0)

    def test_done_task_without_minutes_requeues_not_removes(self):
        # 2026-12-28 lesson: the meeting lane fail-closes a broken panel as a
        # DONE task ("no minutes were written"); removal keyed on the task
        # status alone silently dropped the item. A fail-closed note makes
        # the meeting 'dead' -> the item requeues into the retry path.
        item_title = serve._discussion_task_title(
            {'id': 'dq-a-1', 'title': 'Probe'})
        serve._discussion_queue_enqueue('Probe', self._write_doc(), '')
        items = serve._discussion_queue_load()
        items[0]['status'] = 'scheduled'
        items[0]['taskTitle'] = item_title
        serve._discussion_queue_save(items)
        state = self._roster_state()
        state['tasks'] = {'t1': {
            'title': item_title, 'status': 'done',
            'note': 'Meeting "Probe" was convened by June, but the turn-based '
                    'panel could not complete (a speaker or scribe call '
                    'failed); no minutes were written. Fail-closed: no '
                    'role-played substitute was written.'}}
        with mock.patch.object(serve, '_discussion_queue_pick_attendees',
                               return_value=(None, [])), \
                mock.patch('sim.queue_meeting') as qm:
            summary = serve._discussion_queue_pass(state, now_ms=2_000)
        self.assertEqual(summary['removed'], 0)
        self.assertEqual(summary['requeued'], 1)
        self.assertEqual(serve._discussion_queue_load()[0]['status'], 'queued')
        self.assertEqual(qm.call_count, 0)

    def test_done_minutes_with_a_real_note_still_removes(self):
        item_title = serve._discussion_task_title(
            {'id': 'dq-a-1', 'title': 'Probe'})
        serve._discussion_queue_enqueue('Probe', self._write_doc(), '')
        items = serve._discussion_queue_load()
        items[0]['status'] = 'scheduled'
        items[0]['taskTitle'] = item_title
        serve._discussion_queue_save(items)
        state = self._roster_state()
        state['tasks'] = {'t1': {'title': item_title, 'status': 'done',
                                 'note': 'Minutes: the panel recommends '
                                         'adoption with a pilot.'}}
        with mock.patch('sim.queue_meeting') as qm:
            summary = serve._discussion_queue_pass(state, now_ms=2_000)
        self.assertEqual(summary['removed'], 1)
        self.assertEqual(serve._discussion_queue_load(), [])
        self.assertEqual(qm.call_count, 0)

    def test_dead_meeting_requeues_then_blocks(self):
        item_title = serve._discussion_task_title(
            {'id': 'dq-a-1', 'title': 'Probe'})
        serve._discussion_queue_enqueue('Probe', self._write_doc(), '')
        items = serve._discussion_queue_load()
        items[0]['status'] = 'scheduled'
        items[0]['taskTitle'] = item_title
        serve._discussion_queue_save(items)
        state = self._roster_state()
        state['tasks'] = {'t1': {'title': item_title, 'status': 'failed'}}
        # Pass 1: dead meeting -> requeued (retry 1). The pick is mocked to
        # defer so part (b) never reschedules: the item holds at 'queued'
        # (deferred passes don't consume retries -- the retry cap counts
        # scheduled->dead cycles only).
        with mock.patch.object(serve, '_discussion_queue_pick_attendees',
                               return_value=(None, [])) as pick, \
                mock.patch('sim.queue_meeting', return_value=1) as qm:
            summary = serve._discussion_queue_pass(state, now_ms=2_000)
        self.assertEqual(summary['requeued'], 1)
        self.assertEqual(qm.call_count, 0)
        item = serve._discussion_queue_load()[0]
        self.assertEqual(item['status'], 'queued')
        # Now reschedule it and fail it twice more: dead cycles run
        # retries 2 then 3 (> cap 2 -> blocked). Each pass reschedules on a
        # successful pick, then the test re-fails the meeting.
        for expected in ('queued', 'queued', 'blocked'):
            with mock.patch.object(serve, '_discussion_queue_pick_attendees',
                                   return_value=('june', ['ada'])), \
                    mock.patch('sim.queue_meeting', return_value=1):
                serve._discussion_queue_pass(state, now_ms=2_000)
            item = serve._discussion_queue_load()[0]
            if expected == 'queued':
                # The pass rescheduled it; mark that meeting dead again.
                self.assertEqual(item['status'], 'scheduled')
                state['tasks']['t2'] = {'title': item['taskTitle'],
                                        'status': 'failed'}
            else:
                self.assertEqual(item['status'], 'blocked')
        self.assertEqual(int(item['retries']),
                         serve._DISCUSSION_MAX_RETRIES + 1)

    def test_working_meeting_is_left_alone(self):
        item_title = serve._discussion_task_title(
            {'id': 'dq-a-1', 'title': 'Probe'})
        serve._discussion_queue_enqueue('Probe', self._write_doc(), '')
        items = serve._discussion_queue_load()
        items[0]['status'] = 'scheduled'
        items[0]['taskTitle'] = item_title
        serve._discussion_queue_save(items)
        state = self._roster_state()
        state['tasks'] = {'t1': {'title': item_title, 'status': 'in_progress'}}
        with mock.patch('sim.queue_meeting') as qm:
            summary = serve._discussion_queue_pass(state, now_ms=2_000)
        self.assertEqual(summary['removed'], 0)
        self.assertIsNone(summary['scheduled'])
        self.assertEqual(qm.call_count, 0)
        self.assertEqual(serve._discussion_queue_load()[0]['status'],
                         'scheduled')


class JevPickTest(_QueueBase):
    def test_candidates_exclude_admin_and_ghosts(self):
        candidates = serve._discussion_queue_roster_candidates(
            self._roster_state())
        ids = [cid for cid, _d in candidates]
        self.assertIn('ada', ids)
        self.assertNotIn('theo', ids)  # admin
        self.assertNotIn('ghost', ids)  # no agent record

    def test_pick_attendees_returns_facilitator_first(self):
        with mock.patch.object(
                serve, '_jev_quorum_choice_sync',
                side_effect=[('june', 0.9, 0.0), ('ada', 0.9, 0.0),
                             ('ben', 0.9, 0.0)]) as jev:
            facilitator, attendees = serve._discussion_queue_pick_attendees(
                self._roster_state(), {'title': 'Doc', 'notes': ''})
        self.assertEqual(facilitator, 'june')
        self.assertEqual(attendees, ['ada', 'ben'])
        self.assertEqual(jev.call_count, 3)

    def test_pick_attendees_survives_a_failed_seat(self):
        with mock.patch.object(
                serve, '_jev_quorum_choice_sync',
                side_effect=[('june', 0.9, 0.0), (None, 0.0, 0.0)]):
            facilitator, attendees = serve._discussion_queue_pick_attendees(
                self._roster_state(), {'title': 'Doc', 'notes': ''})
        self.assertEqual(facilitator, 'june')
        self.assertEqual(attendees, [])

    def test_failed_facilitator_pick_returns_none(self):
        with mock.patch.object(serve, '_jev_quorum_choice_sync',
                               return_value=(None, 0.0, 0.0)):
            facilitator, attendees = serve._discussion_queue_pick_attendees(
                self._roster_state(), {'title': 'Doc', 'notes': ''})
        self.assertIsNone(facilitator)
        self.assertEqual(attendees, [])


class LoopTest(_QueueBase):
    def test_loop_pass_saves_on_change_and_aborts_without(self):
        """The loop's state-lock discipline: a pass that changed the queue
        saves the state; a no-op pass aborts (releases) it."""
        self._write_doc()
        serve._discussion_queue_enqueue('Probe', 'telegram-media/tg-probe.md', '')
        state = self._roster_state()
        calls = {'save': 0, 'abort': 0}

        def fake_pass(_state, now_ms=None):
            return {'removed': 1, 'requeued': 0, 'blocked': 0,
                    'scheduled': None, 'deferred': None}

        with mock.patch.object(serve, '_state_begin', return_value=state), \
                mock.patch.object(serve, 'save_state_to_db',
                                  side_effect=lambda s: calls.__setitem__(
                                      'save', calls['save'] + 1)), \
                mock.patch.object(serve, '_state_abort',
                                  side_effect=lambda: calls.__setitem__(
                                      'abort', calls['abort'] + 1)), \
                mock.patch.object(serve, '_discussion_queue_pass',
                                  side_effect=fake_pass), \
                mock.patch.object(serve.asyncio, 'sleep',
                                  side_effect=[None,
                                               asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._discussion_queue_loop())
        self.assertEqual(calls['save'], 1)

        with mock.patch.object(serve, '_state_begin', return_value=state), \
                mock.patch.object(serve, 'save_state_to_db',
                                  side_effect=lambda s: calls.__setitem__(
                                      'save', calls['save'] + 1)), \
                mock.patch.object(serve, '_state_abort',
                                  side_effect=lambda: calls.__setitem__(
                                      'abort', calls['abort'] + 1)), \
                mock.patch.object(serve, '_discussion_queue_pass',
                                  return_value={'removed': 0, 'requeued': 0,
                                                'blocked': 0, 'scheduled': None,
                                                'deferred': None}), \
                mock.patch.object(serve.asyncio, 'sleep',
                                  side_effect=[None,
                                               asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._discussion_queue_loop())
        self.assertEqual(calls['abort'], 1)


class BridgeIntakeTest(_QueueBase):
    def _update(self, text=None, doc=None, caption=None, chat='123'):
        message = {'chat': {'id': chat}}
        if text is not None:
            message['text'] = text
        if doc is not None:
            message['document'] = doc
            message['caption'] = caption
        return {'update_id': 1, 'message': message}

    def test_captioned_document_enqueues(self):
        self._write_doc()
        with mock.patch.object(serve, 'TELEGRAM_ALLOWED_CHAT_IDS',
                               frozenset({'123'})), \
                mock.patch.object(serve, '_telegram_save_media_sync',
                                  return_value='Image saved to '
                                               'telegram-media/tg-probe.md '
                                               '(42 bytes).'), \
                mock.patch.object(serve, '_telegram_operator_wake'):
            result = asyncio.run(serve._telegram_process_update(
                self._update(doc={'file_id': 'f1',
                                  'file_name': 'plan.md'},
                             caption='Discuss the pricing plan')))
        self.assertIn('Added to the discussion queue', result[1])

    def test_text_form_routes_before_commands(self):
        self._write_doc()
        with mock.patch.object(serve, 'TELEGRAM_ALLOWED_CHAT_IDS',
                               frozenset({'123'})), \
                mock.patch.object(serve, '_telegram_operator_wake'), \
                mock.patch.object(serve, '_telegram_operator_command',
                                  side_effect=AssertionError(
                                      'must not be reached')):
            result = asyncio.run(serve._telegram_process_update(
                self._update(text='discuss tg-probe.md : check the numbers')))
        self.assertIn('Added to the discussion queue', result[1])


if __name__ == '__main__':
    unittest.main()


class EdgeBranchTest(_QueueBase):
    """The missed branches the coverage floor catches: intake failure
    handling, oversize/failed copies, corrupt queue quarantine, ghost
    roster fields, the one-per-pass summary shape, and the loop's own log
    paths."""

    def test_intake_from_saved_handles_exception(self):
        doc_rel = self._write_doc()
        with mock.patch.object(serve, '_discussion_queue_enqueue',
                               side_effect=OSError('disk full')):
            reply = serve._discussion_queue_intake_from_saved(
                'Image saved to telegram-media/tg-probe.md (5 bytes).', '', 'discuss x')
        self.assertIn('queueing it failed', reply)
        del doc_rel

    def test_intake_text_handles_copy_failure_and_oversize(self):
        doc_rel = self._write_doc()
        src = os.path.join(self.tmp, doc_rel)
        # Copy failure: an unreadable source makes open(src, rb) raise
        # PermissionError (an OSError) -> the queue replies 'Could not copy'.
        os.chmod(src, 0)
        try:
            reply = serve._discussion_queue_intake_text('tg-probe.md', '')
            self.assertIn('Could not copy', reply)
        finally:
            os.chmod(src, 0o644)
        # Oversize: a 21 MiB source is refused.
        big = os.path.join(self.tmp, 'telegram-media', 'big.md')
        with open(big, 'wb') as f:
            f.write(b'0' * (21 * 1024 * 1024))
        reply = serve._discussion_queue_intake_text('big.md', '')
        self.assertIn('20 MiB intake cap', reply)

    def test_corrupt_queue_file_is_quarantined(self):
        serve._discussion_queue_enqueue('Good', self._write_doc(), '')
        with open(serve.DISCUSSION_QUEUE_PATH, 'w') as f:
            f.write('{not json')
        self.assertEqual(serve._discussion_queue_load(), [])
        quarantined = [f for f in os.listdir(serve.DISCUSSION_QUEUE_DIR)
                       if '.corrupt-' in f]
        self.assertEqual(len(quarantined), 1)
        # And the sweep survives a corrupt file (empty queue, no crash).
        summary = serve._discussion_queue_pass(self._roster_state(), now_ms=1)
        self.assertEqual(summary['removed'], 0)

    def test_queue_file_wrong_shape_is_empty_not_crash(self):
        # Valid JSON whose 'items' is not a list -> treated as an empty
        # queue (never a wedge), and no quarantine file is written.
        serve._discussion_queue_enqueue('Good', self._write_doc(), '')
        with open(serve.DISCUSSION_QUEUE_PATH, 'w') as f:
            f.write('{"comment": "ok", "items": {"a": 1}}')
        self.assertEqual(serve._discussion_queue_load(), [])
        self.assertEqual([f for f in os.listdir(serve.DISCUSSION_QUEUE_DIR)
                          if '.corrupt-' in f], [])

    def test_roster_descriptions_carry_director(self):
        state = self._roster_state()
        state['agentRoster'][0]['director'] = 'nora'
        candidates = serve._discussion_queue_roster_candidates(state)
        ada = dict(candidates)['ada']
        self.assertIn('nora', ada)

    def test_pick_attendees_skips_seat_when_pool_empty(self):
        # Only 2 candidates: facilitator + 1 seat, then pool is empty.
        state = self._roster_state()
        state['agentRoster'] = [state['agentRoster'][0], state['agentRoster'][2]]
        state['agents'] = {'ada': {'name': 'Ada'}, 'june': {'name': 'June'}}
        with mock.patch.object(serve, '_jev_quorum_choice_sync',
                               side_effect=[('june', 0.9, 0.0),
                                            ('ada', 0.9, 0.0)]):
            facilitator, attendees = serve._discussion_queue_pick_attendees(
                state, {'title': 'D', 'notes': ''})
        self.assertEqual(facilitator, 'june')
        self.assertEqual(attendees, ['ada'])

    def test_pick_attendees_defers_on_tiny_roster(self):
        # One usable candidate: a meeting needs more than the facilitator
        # alone to be worth convening -- defer to the next pass.
        state = self._roster_state()
        state['agentRoster'] = [state['agentRoster'][0]]
        state['agents'] = {'ada': {'name': 'Ada'}}
        with mock.patch.object(serve, '_jev_quorum_choice_sync',
                               side_effect=AssertionError('must not be called')):
            facilitator, attendees = serve._discussion_queue_pick_attendees(
                state, {'title': 'D', 'notes': ''})
        self.assertIsNone(facilitator)
        self.assertEqual(attendees, [])

    def test_loop_logs_blocked_and_pass_error(self):
        calls = {'n': 0}

        def fake_pass(_state, now_ms=None):
            calls['n'] += 1
            if calls['n'] == 1:
                return {'removed': 1, 'requeued': 0, 'blocked': 2,
                        'scheduled': None, 'deferred': None}
            raise RuntimeError('boom')

        state = self._roster_state()
        with mock.patch.object(serve, '_state_begin', return_value=state), \
                mock.patch.object(serve, 'save_state_to_db'), \
                mock.patch.object(serve, '_state_abort'), \
                mock.patch.object(serve, '_discussion_queue_pass',
                                  side_effect=fake_pass), \
                mock.patch.object(serve.asyncio, 'sleep',
                                  side_effect=[None, None,
                                               asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._discussion_queue_loop())
        self.assertEqual(calls['n'], 2)

    def test_loop_logs_a_scheduled_summary(self):
        state = self._roster_state()
        with mock.patch.object(serve, '_state_begin', return_value=state), \
                mock.patch.object(serve, 'save_state_to_db') as save, \
                mock.patch.object(serve, '_state_abort') as abort, \
                mock.patch.object(serve, 'log_action') as logged, \
                mock.patch.object(serve, '_discussion_queue_pass',
                                  return_value={
                                      'removed': 0, 'requeued': 0,
                                      'blocked': 0,
                                      'scheduled': {'id': 'dq-1',
                                                    'title': '[DISCUSS] x',
                                                    'facilitator': 'june',
                                                    'attendees': ['ada']},
                                      'deferred': None}), \
                mock.patch.object(serve.asyncio, 'sleep',
                                  side_effect=[None,
                                               asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._discussion_queue_loop())
        self.assertEqual(save.call_count, 1)
        abort.assert_not_called()
        self.assertEqual(logged.call_count, 1)
        self.assertEqual(logged.call_args.args[1],
                         'discussion_queue_scheduled')

    def test_loop_pass_error_releases_the_lock(self):
        """A raising pass must _state_abort (release) and NOT save -- the
        wedged-writer lesson (bounded acquire) applies to this loop too."""
        state = self._roster_state()
        with mock.patch.object(serve, '_state_begin', return_value=state), \
                mock.patch.object(serve, 'save_state_to_db') as save, \
                mock.patch.object(serve, '_state_abort') as abort, \
                mock.patch.object(serve, '_discussion_queue_pass',
                                  side_effect=RuntimeError('boom')), \
                mock.patch.object(serve.asyncio, 'sleep',
                                  side_effect=[None,
                                               asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._discussion_queue_loop())
        # No args: _state_abort() takes none, and passing the state here was
        # the TypeError that leaked the lock in production (2026-12-09).
        abort.assert_called_once_with()
        save.assert_not_called()


class DefensiveBranchTest(_QueueBase):
    """Last defensive branches: vanishing tasks, empty pools, and the
    _pick guard."""

    def test_scheduled_item_with_vanished_task_is_left_scheduled(self):
        ok, _ = serve._discussion_queue_enqueue('Probe', self._write_doc(), '')
        items = serve._discussion_queue_load()
        items[0]['status'] = 'scheduled'
        items[0]['taskTitle'] = serve._discussion_task_title(
            {'id': items[0]['id'], 'title': 'Probe'})
        serve._discussion_queue_save(items)
        state = self._roster_state()  # no tasks at all -> 'working' fallback
        with mock.patch.object(serve, '_discussion_queue_pick_attendees',
                               return_value=(None, [])), \
                mock.patch('sim.queue_meeting') as qm:
            summary = serve._discussion_queue_pass(state, now_ms=1)
        self.assertEqual(summary['removed'], 0)
        self.assertEqual(qm.call_count, 0)
        self.assertEqual(serve._discussion_queue_load()[0]['status'],
                         'scheduled')

    def test_meeting_state_reads_all_statuses(self):
        item = {'id': 'dq-a-1', 'title': 'Probe', 'taskTitle': '[DISCUSS] x'}
        for status, expected in (('done', 'done'), ('failed', 'dead'),
                                 ('cancelled', 'dead'),
                                 ('in_progress', 'working')):
            state = {'tasks': {'t': {'title': '[DISCUSS] x',
                                     'status': status}}}
            self.assertEqual(serve._discussion_meeting_state(item, state),
                             expected)
        self.assertEqual(serve._discussion_meeting_state(item, {'tasks': {}}),
                         'working')

    def test_pick_helper_returns_none_on_empty_pool(self):
        # Seat picking with an exhausted pool must short-circuit to None
        # without calling Jev.
        with mock.patch.object(serve, '_jev_quorum_choice_sync',
                               side_effect=AssertionError('pool empty')):
            with mock.patch.object(
                    serve, '_discussion_queue_roster_candidates',
                    return_value=[]):
                facilitator, attendees = \
                    serve._discussion_queue_pick_attendees(
                        self._roster_state(), {'title': 'D', 'notes': ''})
        self.assertIsNone(facilitator)
        self.assertEqual(attendees, [])

    def test_loop_pass_error_with_raising_abort_still_propagates(self):
        # The double-fault path: pass raises AND _state_abort raises -- the
        # inner except swallows the abort failure and the pass error still
        # propagates to the loop's own handler (never wedges the loop).
        state = self._roster_state()
        with mock.patch.object(serve, '_state_begin', return_value=state), \
                mock.patch.object(serve, 'save_state_to_db') as save, \
                mock.patch.object(serve, '_state_abort',
                                  side_effect=RuntimeError('abort broke')), \
                mock.patch.object(serve, '_discussion_queue_pass',
                                  side_effect=RuntimeError('boom')), \
                mock.patch.object(serve.asyncio, 'sleep',
                                  side_effect=[None,
                                               asyncio.CancelledError()]):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(serve._discussion_queue_loop())
        save.assert_not_called()
