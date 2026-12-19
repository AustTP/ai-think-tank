"""Grader calibration audit (scale slice 6).

A devastating grade (<= 1.0) on a task record that carries real artifact
evidence is the false-negative signature: the grader judged the title, not
the work (the lydia distill case -- a wiki page written, graded 0.0). Such
grades are annotated `gradeSuspect`, logged as grade_artifact_mismatch,
excluded from the trailing-grade averages, and never trigger coaching. An
honest empty record (no artifact evidence) stays a legitimate low grade.
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402
import sim  # noqa: E402

_TMP_DIR = None
_PATCHER = None


def setUpModule():
    global _TMP_DIR, _PATCHER
    _TMP_DIR = tempfile.mkdtemp(prefix='think-tank-grade-cal-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP_DIR, 'test.db'),
        THINK_TANK_DIR=_TMP_DIR,
        AGENTS_DIR=os.path.join(_TMP_DIR, 'agents'),
        LIBRARY_DIR=os.path.join(_TMP_DIR, 'library'),
        PASSPORT_PATH=os.path.join(_TMP_DIR, 'library', '.passport.json'),
        BROWSE_TRAIL_PATH=os.path.join(_TMP_DIR, 'browse_trail.json'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP_DIR, ignore_errors=True)


def _task(**over):
    task = {'id': 't1', 'title': 'Distill the observatory notes',
            'room': 'pressoffice', 'taskType': 'report',
            'instructions': 'Write the wiki page.',
            'wikiPage': 'state-of-knowledge'}
    task.update(over)
    return task


def _state():
    return {
        'agentRoster': [{'id': 'theo', 'isAdmin': True},
                        {'id': 'w1', 'director': 'theo'}],
        'agents': {'theo': {'id': 'theo'}, 'w1': {'id': 'w1'}},
        'teams': [], 'tasks': {}, 'workQueue': [], 'playerInbox': [],
    }


class ArtifactEvidence(unittest.TestCase):
    def test_evidence_signals(self):
        for field, value in (('deliverableText', 'The page contents.'),
                             ('writtenPy', ['a.py']),
                             ('libraryPath', 'library/x'),
                             ('reportPath', 'archive/2026-report-task-1.md'),
                             ('wikiPage', 'state-of-knowledge'),
                             ('sourceUrls', ['https://example.test'])):
            self.assertTrue(sim._artifact_evidence_present(_task(**{field: value})),
                            field)
        # A bare completion note is grade-prompt evidence but NOT an audit
        # anchor: it can honestly describe zero output (live 2026-12-13
        # task-40147, a distill whose synthesis returned nothing usable --
        # the judge's 0 was correct, the note must not flag it suspect).
        self.assertFalse(
            sim._artifact_evidence_present(
                _task(note='Wrote the page.', wikiPage='')),
            'note')

    def test_work_order_alone_is_not_artifact_evidence(self):
        self.assertFalse(sim._artifact_evidence_present(
            _task(wikiPage='', note='')))
        self.assertFalse(sim._artifact_evidence_present(None))

    def test_grade_evidence_includes_report_path_and_body(self):
        # The RVP Telegram-scan report landed via reportPath; the grader used
        # to judge from the work order alone and graded a good triage 0.
        report = '# Triage report\n\nClass 1 is a real systemic problem.'
        with mock.patch.object(serve, '_safe_library_path',
                               return_value='/tmp/report.md'), \
                mock.patch('builtins.open',
                           mock.mock_open(read_data=report)):
            lines = sim._deliverable_evidence_lines(
                _task(reportPath='archive/2026-report-task-1.md'))
        joined = '\n'.join(lines)
        self.assertIn('Report artifact: archive/2026-report-task-1.md', joined)
        self.assertIn('Class 1 is a real systemic problem', joined)

    def test_grade_evidence_survives_a_missing_report_file(self):
        with mock.patch.object(serve, '_safe_library_path',
                               return_value='/tmp/gone.md'):
            lines = sim._deliverable_evidence_lines(
                _task(reportPath='archive/gone.md'))
        self.assertIn('Report artifact: archive/gone.md', '\n'.join(lines))

    def test_grade_evidence_reads_the_wiki_page_body(self):
        # Live 2026-12-13: every lydia distill closed with a real 0.0 grade
        # and grade_artifact_mismatch -- the evidence lines carried the page
        # NAME only ("Wiki page: state-of-knowledge"), so the judge never saw
        # the distilled content and rubber-stamped '0' like the 2026-11-07
        # report-path case. The page body must ride the prompt.
        body = '# Think Tank state of knowledge\n\nv187 distilled findings.'
        with tempfile.TemporaryDirectory() as tmp:
            cat_dir = os.path.join(tmp, 'wiki', 'think_tank')
            os.makedirs(cat_dir)
            with open(os.path.join(cat_dir, 'state-of-knowledge.md'), 'w') as fh:
                fh.write(body)
            with mock.patch.object(serve, 'LIBRARY_DIR', tmp):
                lines = sim._deliverable_evidence_lines(
                    _task(wikiPage='state-of-knowledge'))
        joined = '\n'.join(lines)
        self.assertIn('Wiki page: state-of-knowledge', joined)
        self.assertIn('v187 distilled findings', joined)

    def test_grade_evidence_survives_a_missing_wiki_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, 'wiki', 'think_tank'))
            with mock.patch.object(serve, 'LIBRARY_DIR', tmp):
                lines = sim._deliverable_evidence_lines(
                    _task(wikiPage='no-such-page'))
        self.assertIn('Wiki page: no-such-page', '\n'.join(lines))

    def test_grade_evidence_includes_crawl_pass_log(self):
        # The research executor's per-pass counts are the process evidence
        # for an empty scheduled-research run; the merge used to drop them
        # so the judge saw only the note (2026-12-03 observatory cascade).
        lines = sim._deliverable_evidence_lines(_task(
            note='Ran scheduled research for "X" -- nothing new.',
            passLog=[{'key': 'announcements', 'pages_checked': 1,
                      'candidates_found': 0},
                     {'key': 'limitations', 'pages_checked': 2,
                      'candidates_found': 0}]))
        joined = '\n'.join(lines)
        self.assertIn('Crawl pass log (process evidence):', joined)
        self.assertIn('announcements: checked 1 page(s), 0 candidate(s) kept',
                      joined)
        self.assertIn('limitations: checked 2 page(s)', joined)

    def test_grade_evidence_without_pass_log_has_no_log_section(self):
        lines = sim._deliverable_evidence_lines(_task())
        self.assertNotIn('Crawl pass log', '\n'.join(lines))


class CleanWorkOrder(unittest.TestCase):
    """The tank appends runtime guidance around a task's original ask before
    assignment (charter/relay lines, coaching notes, LTM learnings, runbook,
    refocus, team lessons). Those guide the DOING. A judge that reads them as
    acceptance criteria grades the attachments instead of the work:
    task-38300's grade prompt carried a coaching failure notice ('no file was
    added or modified') inside its 'Work order' section and graded an honest
    empty research run 2/10 at 0.1 confidence (2026-12-03)."""

    _AUGMENTED = (
        'Focus next work on weatherstation (no recent delivery).\n'
        'Crawl starting from https://a.com and update the "X" skill file.\n'
        'Your deliverable \'Help: lydia keeps closing below the delivery floor\' '
        'failed the quality pipeline. What failed: No deliverable was published: '
        'the candidate change is empty: no file was added or modified. Existing '
        'workspace preserved.. Address this on your next pass.\n'
        'From your own completed work, what you learned before:\n'
        '- [fact] The scheduled research agent can detect and report when there '
        'are no new pages since the last check.\n'
        'Team lesson from past rejected code work: Rule. Do not re-file a '
        'review on a code card that already has an open review.\n'
    )

    def test_attachments_are_stripped_from_work_order(self):
        order = sim._grade_work_order(_task(instructions=self._AUGMENTED))
        self.assertIn('Crawl starting from https://a.com', order)
        self.assertNotIn('failed the quality pipeline', order)
        self.assertNotIn('Focus next work on', order)
        self.assertNotIn('Team lesson from past rejected', order)
        self.assertNotIn('what you learned before', order)

    def test_charter_and_relay_lead_lines_are_stripped(self):
        order = sim._grade_work_order(_task(
            instructions='Current direction: ship the atlas. '
                         'Focus next work on observatory (no recent delivery).\n'
                         'Crawl the atlas source.'))
        self.assertEqual(order, 'Crawl the atlas source.')

    def test_frozen_review_contract_is_used_verbatim(self):
        contract = {'instructions': 'Write the wiki page.\n'
                                    'Your deliverable \'x\' failed the quality pipeline. '
                                    'Address this on your next pass.',
                    'acceptanceCriteria': '', 'version': 1}
        order = sim._grade_work_order(_task(instructions=self._AUGMENTED,
                                            reviewContract=contract))
        self.assertIn('Write the wiki page.', order)
        self.assertNotIn('failed the quality pipeline', order)
        self.assertNotIn('Focus next work on', order)


class CalibrationAudit(unittest.TestCase):
    def _grade(self, grade_value, **task_over):
        s = _state()
        now_ms = int(time.time() * 1000)
        with unittest.mock.patch.object(sim, '_grading_decider',
                                        return_value=grade_value):
            sim._grade_completed_task(s, 'w1', _task(**task_over), now_ms)
            # Two-phase contract: the real judgment is computed off the tick
            # thread; the test seam runs the same worker batch + merge
            # synchronously (see tests/village/conftest.py).
            sim._grade_pending_sync(s)
        return s

    def test_zero_grade_on_real_artifact_is_suspect(self):
        s = self._grade(0.0)
        entry = s['completedDeliverables'][0]
        self.assertTrue(entry['gradeSuspect'])
        self.assertEqual(entry['grade'], 0.0)
        self.assertTrue(entry['gradeIsReal'])

    def test_suspect_grade_never_coaches(self):
        s = self._grade(0.0)
        self.assertNotIn('w1', s.get('growthPlans') or {})

    def test_below_floor_above_ceiling_still_coaches(self):
        s = self._grade(3.0)
        entry = s['completedDeliverables'][0]
        self.assertFalse(entry['gradeSuspect'])
        plans = (s.get('growthPlans') or {}).get('w1') or []
        self.assertEqual(len(plans), 1)

    def test_zero_on_empty_record_is_a_legitimate_grade(self):
        s = self._grade(0.0, wikiPage='', note='', deliverableText='')
        entry = s['completedDeliverables'][0]
        self.assertFalse(entry['gradeSuspect'])
        plans = (s.get('growthPlans') or {}).get('w1') or []
        self.assertEqual(len(plans), 1)

    def test_zero_on_note_only_record_is_a_legitimate_grade(self):
        # Live 2026-12-13 (task-40147): a distill whose synthesis call
        # returned nothing usable completed with ONLY an honest note; the
        # judge's 0 was a correct verdict on a zero-output run, and the
        # mismatch audit must not flag it suspect (the note is prompt
        # evidence, not an artifact anchor).
        s = self._grade(0.0, wikiPage='', deliverableText='',
                        note='Distilled 25 finding(s), but the synthesis call '
                             'returned nothing usable.')
        entry = s['completedDeliverables'][0]
        self.assertFalse(entry['gradeSuspect'])
        self.assertEqual(entry['grade'], 0.0)

    def test_fabricated_fallback_is_never_suspect(self):
        # An outage fallback (gradeIsReal False) already carries its own
        # marker; the audit must not double-flag it.
        with unittest.mock.patch.object(sim, '_grading_decider',
                                        return_value=None):
            s = _state()
            sim._grade_completed_task(s, 'w1', _task(),
                                      int(time.time() * 1000))
        entry = s['completedDeliverables'][0]
        self.assertFalse(entry['gradeIsReal'])
        self.assertFalse(entry['gradeSuspect'])


class SuspectGradesStayOutOfAverages(unittest.TestCase):
    def test_agent_trailing_grade_excludes_suspect(self):
        s = _state()
        s['completedDeliverables'] = [
            {'agentId': 'w1', 'grade': 7.0, 'gradeIsReal': True},
            {'agentId': 'w1', 'grade': 0.0, 'gradeIsReal': True,
             'gradeSuspect': True},
        ]
        self.assertEqual(sim._agent_trailing_grade(s, 'w1'), 7.0)

    def test_room_trailing_grade_excludes_suspect(self):
        s = _state()
        s['completedDeliverables'] = [
            {'room': 'pressoffice', 'grade': 7.0, 'gradeIsReal': True},
            {'room': 'pressoffice', 'grade': 0.0, 'gradeIsReal': True,
             'gradeSuspect': True},
        ]
        self.assertEqual(sim._room_trailing_grade(s, 'pressoffice'), 7.0)


class EmptyResearchPatrol(unittest.TestCase):
    """A scheduled-research run that checked its sources and honestly found
    nothing new has NO committed deliverable (same auxiliary doctrine as
    spikes/meetings). Same task class, same judge, graded 2.0 / 6.0 / 4.0
    across three deploys at <=0.25 confidence -- every sub-floor grade then
    coached the observatory agents on cadence (2026-12-03). The skip is
    keyed on the executor's code-generated note plus a positive page count,
    so a run whose crawl visited nothing still grades."""

    _EMPTY_NOTE = ('Ran scheduled research for "X" -- nothing new since '
                   'last time (checked 50 page(s) across 3 passes).')

    def _grade(self, **task_over):
        s = _state()
        with unittest.mock.patch.object(sim, '_grading_decider',
                                        return_value=4.0):
            sim._grade_completed_task(s, 'w1', _task(
                taskType='code', room='observatory',
                research={'topicId': 'topic-16'},
                **task_over), int(time.time() * 1000))
            sim._grade_pending_sync(s)
        return s

    def test_honest_patrol_is_never_graded_or_coached(self):
        s = self._grade(note=self._EMPTY_NOTE,
                        passLog=[{'key': 'announcements', 'pages_checked': 50,
                                  'candidates_found': 0}])
        self.assertEqual(s.get('completedDeliverables') or [], [])
        self.assertNotIn('w1', s.get('growthPlans') or {})

    def test_crawl_that_checked_nothing_still_grades(self):
        s = self._grade(note=self._EMPTY_NOTE.replace('50 page', '0 page'),
                        passLog=[{'key': 'announcements', 'pages_checked': 0,
                                  'candidates_found': 0}])
        self.assertEqual(len(s.get('completedDeliverables') or []), 1)

    def test_legacy_patrol_note_without_pass_log_skips(self):
        s = self._grade(note=self._EMPTY_NOTE)
        self.assertEqual(s.get('completedDeliverables') or [], [])

    def test_zero_page_legacy_note_grades(self):
        s = self._grade(note=self._EMPTY_NOTE.replace('50 page', '0 page'))
        self.assertEqual(len(s.get('completedDeliverables') or []), 1)

    def test_a_run_that_found_content_grades_normally(self):
        s = self._grade(note='Ran scheduled research for "X" -- collected '
                             '2 new page(s) and wrote an updated skill file.',
                        passLog=[{'key': 'announcements', 'pages_checked': 50,
                                  'candidates_found': 2}])
        self.assertEqual(len(s.get('completedDeliverables') or []), 1)

    def test_non_research_low_note_still_grades(self):
        s = self._grade(note='nothing new since last time I looked at the '
                             'budget sheet, decided to stop early.')
        self.assertEqual(len(s.get('completedDeliverables') or []), 1)


if __name__ == '__main__':
    unittest.main()


class GradePromptEvidence(unittest.TestCase):
    """Regression (2026-11-01): the honest-absence line lived in a try/else
    that fired whenever the anchors call merely did not RAISE -- so a prompt
    that carried the completion note ALSO claimed the record had none, and
    the judge (honestly) graded 0. Evidence and the absence line are now
    mutually exclusive by construction."""

    def _captured_prompt(self, task_over, anchors='none'):
        s = _state()
        captured = {}

        def fake_decider(state, instructions, *args, **kwargs):
            captured['prompt'] = instructions
            return 8.0

        with unittest.mock.patch.object(sim, '_grading_decider',
                                        side_effect=fake_decider):
            with unittest.mock.patch.object(
                    serve, '_rag_room_anchors',
                    return_value=([] if anchors == 'none'
                                  else ['Comparable prior deliverable in this '
                                        'room, "x" (task-9), was graded 8/10.'])):
                sim._grade_completed_task(s, 'w1', _task(**task_over),
                                          int(time.time() * 1000))
                sim._grade_pending_sync(s)
        return captured.get('prompt', '')

    def test_evidence_present_never_claims_absence(self):
        prompt = self._captured_prompt({'note': 'Wrote the page.'})
        self.assertIn('Wrote the page.', prompt)
        self.assertNotIn('no deliverable content', prompt)

    def test_absence_line_only_on_an_empty_record(self):
        prompt = self._captured_prompt({'note': '', 'wikiPage': '', 'instructions': ''})
        self.assertIn('no deliverable content', prompt)

    def test_evidence_and_anchors_coexist_without_absence(self):
        prompt = self._captured_prompt({'note': 'Wrote the page.'},
                                       anchors='some')
        self.assertIn('Wrote the page.', prompt)
        self.assertIn('Comparable prior deliverable', prompt)
        self.assertNotIn('no deliverable content', prompt)

    def test_anchor_outage_keeps_evidence_prompt(self):
        def boom(*args, **kwargs):
            raise RuntimeError('rag down')
        s = _state()
        captured = {}

        def fake_decider(state, instructions, *args, **kwargs):
            captured['prompt'] = instructions
            return 8.0

        with unittest.mock.patch.object(sim, '_grading_decider',
                                        side_effect=fake_decider):
            with unittest.mock.patch.object(serve, '_rag_room_anchors',
                                            side_effect=boom):
                sim._grade_completed_task(
                    s, 'w1', _task(note='Wrote the page.'),
                    int(time.time() * 1000))
                sim._grade_pending_sync(s)
        self.assertIn('Wrote the page.', captured.get('prompt', ''))
        self.assertNotIn('no deliverable content', captured.get('prompt', ''))

    def test_recurring_research_prompt_carries_rubric_note(self):
        # The 2026-12-03 observatory cascade: a scheduled-research run was
        # graded 0-2 against the findings-demanding work order, and the
        # non-suspect grades coached the agents every cadence. An honest
        # empty patrol is now SKIPPED entirely (EmptyResearchPatrol); the
        # rubric note still matters for a run that found content and wrote
        # the skill file -- the judge must weigh the recurring-crawl context.
        prompt = self._captured_prompt({
            'research': {'topicId': 'topic-9', 'since': 0},
            'note': 'Ran scheduled research for "X" -- collected 2 new '
                    'page(s) and wrote an updated skill file (pending review).'})
        self.assertIn('Rubric note', prompt)
        self.assertIn('valid successful outcome', prompt)
        self.assertIn('honestly reported', prompt)

    def test_non_research_prompt_has_no_research_rubric(self):
        prompt = self._captured_prompt({'note': 'Wrote the page.'})
        self.assertNotIn('Rubric note', prompt)

    def test_prompt_work_order_is_clean_of_runtime_attachments(self):
        # End-to-end: the augmented instructions (relay + ask + coaching
        # failure + LTM + team lesson) must reach the judge with the
        # attachments stripped, not as the "work order".
        augmented = (
            'Focus next work on weatherstation (no recent delivery).\n'
            'Write the wiki page for the observatory.\n'
            "Your deliverable 'Help: lydia keeps closing below the delivery floor' "
            'failed the quality pipeline. What failed: No deliverable was published. '
            'Address this on your next pass.\n'
            'Team lesson from past rejected code work: Rule. Stop after one review.')
        prompt = self._captured_prompt({'note': 'Wrote the page.',
                                        'instructions': augmented})
        self.assertIn('Work order (what this task asked for):', prompt)
        self.assertIn('Write the wiki page for the observatory.', prompt)
        self.assertNotIn('failed the quality pipeline', prompt)
        self.assertNotIn('Focus next work on', prompt)
        self.assertNotIn('Team lesson from past rejected', prompt)
