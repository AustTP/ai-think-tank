"""Full-path tests for serve_parts/440_rejection_lessons.py.

The module name (test_rejection_lessons_full) avoids colliding with any
existing lesson tests: this one covers the write path end to end against a
temp skills dir and a redirected settings table."""
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402
import agents.skill_prompts as skill_prompts  # noqa: E402

_TMP = None
_PATCHER = None
_SKILLS_TMP = None


def setUpModule():
    global _TMP, _PATCHER, _SKILLS_TMP
    _TMP = tempfile.mkdtemp(prefix='tt-lessons-')
    _SKILLS_TMP = tempfile.mkdtemp(prefix='tt-lessons-skills-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        COLAB_STANDBY_ENABLED=False,
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)
    shutil.rmtree(_SKILLS_TMP, ignore_errors=True)


def _skills_dir():
    d = os.path.join(_SKILLS_TMP, 'skills')
    os.makedirs(d, exist_ok=True)
    return d


def _task(**over):
    t = {'id': 'task-1', 'title': 'Publish the report',
         'assignedTo': 'ruth'}
    t.update(over)
    return t


class Slug(unittest.TestCase):
    def test_lead_token_plus_error_code(self):
        slug = serve._lesson_slug(
            'flake8 F401: unused import in tools/a.py', 'Any title')
        # 'flake8' has no word boundary before '8', so the lead token is
        # dropped and the error code carries the slug alone.
        assert slug == 'lesson-f401'

    def test_normalized_note_fallback(self):
        # The lead-token regex only captures the FIRST word (it requires a
        # word boundary), so prose notes collapse to their first token.
        slug = serve._lesson_slug('The model returned no shell command',
                                  'title')
        assert slug == 'lesson-the'

    def test_title_fallback_when_note_empty(self):
        slug = serve._lesson_slug('', 'Deliver the report!')
        assert slug.startswith('lesson-')
        assert slug != 'lesson-unspecified'

    def test_unspecified_when_both_empty(self):
        assert serve._lesson_slug('', '') == 'lesson-unspecified'
        assert serve._lesson_slug(None, None) == 'lesson-unspecified'


class Capture(unittest.TestCase):
    def setUp(self):
        with serve._db() as conn:
            conn.execute('DELETE FROM settings')
        shutil.rmtree(_SKILLS_TMP, ignore_errors=True)
        os.makedirs(_SKILLS_TMP, exist_ok=True)
        self._dir_patch = unittest.mock.patch.object(
            skill_prompts, 'SKILLS_DIR',
            __import__('pathlib').Path(_SKILLS_TMP))
        self._dir_patch.start()
        self.addCleanup(self._dir_patch.stop)
        self.feedback = []

        def fake_feedback(state, agent_id, text, source=None):
            self.feedback.append((agent_id, text, source))
        self._fb_patch = unittest.mock.patch.object(
            serve, '_append_feedback', side_effect=fake_feedback,
            create=True)
        self._fb_patch.start()
        self.addCleanup(self._fb_patch.stop)

    def test_first_rejection_writes_skill_and_feedback(self):
        serve._capture_rejection_lesson(
            {'agents': {}}, _task(), 'mypy no-untyped-def: annotate it', False)
        slug = serve._lesson_slug('mypy no-untyped-def: annotate it',
                                  'Publish the report')
        assert slug == 'lesson-mypy'
        path = os.path.join(_SKILLS_TMP, f'{slug}.md')
        assert os.path.isfile(path)
        with open(path) as fh:
            body = fh.read()
        assert '## What went wrong' in body
        assert 'mypy no-untyped-def' in body[:400]
        assert 'Failing check: mypy' in body
        assert len(self.feedback) == 1
        agent_id, text, source = self.feedback[0]
        assert agent_id == 'ruth'
        assert source == 'lesson'
        assert slug in text

    def test_recurring_failure_within_window_keeps_one_file(self):
        note = 'mypy no-untyped-def: annotate it'
        slug = serve._lesson_slug(note, 'Publish the report')
        serve._capture_rejection_lesson({'agents': {}}, _task(), note, False)
        path = os.path.join(_SKILLS_TMP, f'{slug}.md')
        with open(path) as fh:
            first = fh.read()
        serve._capture_rejection_lesson(
            {'agents': {}}, _task(id='task-2'), note, False)
        with open(path) as fh:
            second = fh.read()
        assert first == second
        assert len(self.feedback) == 1
        index = serve._lesson_index()
        assert list(index) == [slug]

    def test_corrupt_index_is_rebuilt(self):
        serve._set_setting('rejection_lesson_index', 'garbage-entry,,x@notnum')
        serve._capture_rejection_lesson(
            {'agents': {}}, _task(), 'mypy no-untyped-def: rebuild', False)
        index = serve._lesson_index()
        assert 'x' not in index
        assert 'lesson-mypy' in index

    def test_cap_prunes_oldest(self):
        # Seed 60 entries spanning old timestamps.
        now = __import__('time').time()
        index = {f'lesson-old-{i:02d}': now - 86400 * (i + 1)
                 for i in range(60)}
        serve._save_lesson_index(index)
        serve._capture_rejection_lesson(
            {'agents': {}}, _task(), 'mypy no-untyped-def: fresh', False)
        index = serve._lesson_index()
        assert len(index) <= serve._LESSON_MAX_FILES
        assert 'lesson-old-59' not in index

    def test_silent_failure_never_raises(self):
        with unittest.mock.patch.object(
                serve, '_lesson_index', side_effect=RuntimeError('boom')):
            serve._capture_rejection_lesson(
                {'agents': {}}, _task(), 'mypy no-untyped-def: x', False)


class FeedbackNoAuthor(unittest.TestCase):
    def test_no_author_still_writes_skill(self):
        with unittest.mock.patch.object(
                skill_prompts, 'SKILLS_DIR',
                __import__('pathlib').Path(_SKILLS_TMP)):
            serve._capture_rejection_lesson(
                {'agents': {}}, _task(assignedTo=None),
                'mypy no-untyped-def: annotate', False)
        slug = serve._lesson_slug('mypy no-untyped-def: annotate', 'T')
        assert os.path.isfile(os.path.join(_SKILLS_TMP, f'{slug}.md'))


def test_no_note_no_title_is_noop():
    with serve._db() as conn:
        conn.execute('DELETE FROM settings')
    with unittest.mock.patch.object(
            serve, '_lesson_index', return_value={}):
        serve._capture_rejection_lesson({'agents': {}}, _task(title=''), '',
                                        False)
    assert serve._lesson_index() == {}
