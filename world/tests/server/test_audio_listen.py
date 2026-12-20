"""Audio-listen tests (serve_parts/212_audio_listen.py): feed parsing,
segment lifecycle, the whisper rate window, transcription multipart and
429 retry, colab overflow queueing/dispatch, alert scan + digest write,
and the record/handle helpers. The listener itself stays mocked."""
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import serve  # noqa: E402

_TMP = None
_PATCHER = None


def setUpModule():
    global _TMP, _PATCHER
    _TMP = tempfile.mkdtemp(prefix='tt-audio-')
    _PATCHER = unittest.mock.patch.multiple(
        serve,
        DB_PATH=os.path.join(_TMP, 'test.db'),
        THINK_TANK_DIR=_TMP,
        AGENTS_DIR=os.path.join(_TMP, 'agents'),
        _load_env=lambda key=None: {},
    )
    _PATCHER.start()
    serve.init_db()


def tearDownModule():
    _PATCHER.stop()
    shutil.rmtree(_TMP, ignore_errors=True)


def _reset_state():
    serve._audio_state.update(
        {'feeds': [], 'alerts_last': {}, 'digest_at': 0.0, 'rate': [],
         'patterns': [], 'colab': [], 'colab_pending': set(),
         'colab_next': 0.0, 'colab_enabled': False, 'colab_ok': None})


def _feed(label='feed1'):
    d = os.path.join(_TMP, 'audio-listen', label)
    os.makedirs(d, exist_ok=True)
    return {'label': label, 'url': 'http://stream/x', 'dir': d,
            'proc': None, 'backoff': 5.0, 'next_start': 0.0,
            'ring': [], 'pending': []}


def _segment(feed, name='seg-00001.wav', age=60.0):
    path = os.path.join(feed['dir'], name)
    with open(path, 'wb') as f:
        f.write(b'RIFF')
    t = time.time() - age
    os.utime(path, (t, t))
    return path


class Feeds(unittest.TestCase):
    def setUp(self):
        _reset_state()

    def tearDown(self):
        _reset_state()

    def test_parse_skips_bad_entries(self):
        out = serve._audio_feeds_parse(
            'one=http://a/x, bad!, =http://b/y, spaced:label=http://c/z,'
            ' good=http://d/w')
        self.assertEqual(out, [('one', 'http://a/x'),
                               ('good', 'http://d/w')])

    def test_ready_only_closed_and_sorted(self):
        feed = _feed()
        fresh = _segment(feed, 'seg-00001.wav', age=2.0)   # still live
        # same mtime second for both: os.utime truncates to whole seconds
        # on this FS, so order between them is not stable -- set distinct
        # mtimes explicitly.
        old1 = _segment(feed, 'seg-00002.wav')
        old2 = _segment(feed, 'seg-00003.wav')
        os.utime(old1, (time.time() - 60.0, time.time() - 60.0))
        os.utime(old2, (time.time() - 120.0, time.time() - 120.0))
        out = serve._audio_ready_segments(feed, time.time())
        # oldest segment first (oldest transcribed first)
        self.assertEqual(out, [old2, old1])
        self.assertNotIn(fresh, out)

    def test_ready_on_missing_dir(self):
        feed = _feed()
        shutil.rmtree(feed['dir'])
        self.assertEqual(serve._audio_ready_segments(feed, time.time()),
                         [])

    def test_sweep_deletes_old_keeps_new(self):
        feed = _feed()
        old = _segment(feed, 'seg-00002.wav', age=700.0)
        new = _segment(feed, 'seg-00003.wav', age=60.0)
        serve._audio_sweep_segments(feed, time.time())
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))


class RateWindow(unittest.TestCase):
    def setUp(self):
        _reset_state()

    def tearDown(self):
        _reset_state()

    def test_window_cap_and_drain(self):
        now = 1000.0
        for i in range(10):
            self.assertTrue(serve._audio_rate_ok(now + i))
        self.assertFalse(serve._audio_rate_ok(now + 10))
        # after 60s the oldest slides out
        self.assertTrue(serve._audio_rate_ok(now + 61.0))


def _pop_exception_or_bytes(responses):
    r = responses.pop(0)
    if isinstance(r, Exception):
        raise r
    return r


class Transcribe(unittest.TestCase):
    def tearDown(self):
        _reset_state()

    def test_no_key_raises(self):
        feed = _feed()
        path = _segment(feed)
        with self.assertRaises(RuntimeError) as ctx:
            serve._audio_transcribe_wav(path)
        self.assertIn('no GROQ_API_KEY', str(ctx.exception))

    def test_happy_and_429_retry(self):
        feed = _feed()
        path = _segment(feed)
        sleeps = []
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'hello world'
        responses = [urllib.error.HTTPError(
            'u', 429, 'rate', {'Retry-After': '7'}, None),
            b'hello world']
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={
                                            'GROQ_API_KEY': 'gk'}), \
                unittest.mock.patch.object(
                    serve, '_urlopen_with_resilience',
                    side_effect=lambda *a, **k:
                    _pop_exception_or_bytes(responses)), \
                unittest.mock.patch.object(
                    serve, '_audio_transcribe_sleep',
                    side_effect=lambda s: sleeps.append(s)):
            out = serve._audio_transcribe_wav(path)
        self.assertEqual(out, 'hello world')
        self.assertEqual(sleeps, [7.0])
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={
                                            'GROQ_API_KEY': 'gk'}), \
                unittest.mock.patch.object(
                    serve, '_urlopen_with_resilience',
                    side_effect=lambda *a, **k:
                    (_ for _ in ()).throw(urllib.error.HTTPError(
                        'u', 500, 'boom', None, None))):
            with self.assertRaises(urllib.error.HTTPError):
                serve._audio_transcribe_wav(path)


class ColabLeg(unittest.TestCase):
    def setUp(self):
        _reset_state()

    def tearDown(self):
        _reset_state()

    def test_enqueue_gates(self):
        feed = _feed()
        path = _segment(feed)
        # disabled: nothing queued
        self.assertFalse(serve._audio_colab_enqueue(feed, path))
        serve._audio_state['colab_enabled'] = True
        self.assertTrue(serve._audio_colab_enqueue(feed, path))
        # already pending
        self.assertTrue(serve._audio_colab_enqueue(feed, path))
        self.assertEqual(len(serve._audio_state['colab']), 1)

    def test_tick_requires_live_session(self):
        feed = _feed()
        path = _segment(feed)
        serve._audio_state['colab_enabled'] = True
        serve._audio_colab_enqueue(feed, path)
        with unittest.mock.patch.object(serve, 'COLAB_ENABLED', False):
            serve._audio_colab_tick(time.time())
        # queue untouched, state marked unavailable
        self.assertEqual(len(serve._audio_state['colab']), 1)
        self.assertFalse(serve._audio_state['colab_ok'])

    def test_tick_batch_success_consumes_and_records(self):
        feed = _feed()
        path = _segment(feed)
        serve._audio_state['colab_enabled'] = True
        serve._audio_colab_enqueue(feed, path)
        serve._audio_state['feeds'] = [feed]
        with unittest.mock.patch.object(serve, 'COLAB_ENABLED', True), \
                unittest.mock.patch.object(
                    serve, '_colab_session_exists', return_value=True), \
                unittest.mock.patch.object(
                    serve, '_audio_colab_transcribe_batch',
                    return_value={path: 'runtime text'}) as batch:
            serve._audio_colab_tick(time.time())
        batch.assert_called_once()
        self.assertEqual(serve._audio_state['colab'], [])
        self.assertFalse(os.path.exists(path))
        self.assertEqual(feed['pending'][0][1], 'runtime text')


class AlertsAndDigest(unittest.TestCase):
    def setUp(self):
        _reset_state()
        _reset_state()

    def tearDown(self):
        _reset_state()

    def test_patterns_bad_regex_skipped(self):
        pats = serve._audio_alert_patterns('evac, ([bad, door')
        self.assertEqual(len(pats), 2)

    def test_alert_scan_dedupes_and_sends(self):
        serve._audio_state['patterns'] = serve._audio_alert_patterns(
            'evacuation')
        sent = []
        now = time.time()
        with unittest.mock.patch.object(
                serve, '_telegram_send_text_sync',
                side_effect=lambda t: sent.append(t)):
            self.assertEqual(
                serve._audio_alert_scan('feed1', 'EVACUATION now', now), 1)
            self.assertEqual(
                serve._audio_alert_scan('feed1', 'EVACUATION now',
                                        now + 10), 0)
            self.assertEqual(
                serve._audio_alert_scan('feed1', 'EVACUATION now',
                                        now + 400), 1)
        self.assertEqual(len(sent), 2)
        self.assertIn('[audio:feed1]', sent[0])

    def test_digest_written_and_cleared(self):
        feed = _feed()
        feed['pending'] = [(time.time() - 60, 'line one')]
        serve._audio_state['feeds'] = [feed]
        path = serve._audio_digest_write(time.time())
        self.assertIsNotNone(path)
        with open(path, encoding='utf-8') as fh:
            body = fh.read()
        self.assertIn('## feed1', body)
        self.assertIn('line one', body)
        self.assertEqual(feed['pending'], [])
        # no pending -> no file
        self.assertIsNone(serve._audio_digest_write(time.time()))


class RecordAndHandle(unittest.TestCase):
    def setUp(self):
        _reset_state()

    def tearDown(self):
        _reset_state()

    def test_record_strips_and_bounded_ring(self):
        feed = _feed()
        serve._audio_state['feeds'] = [feed]
        with unittest.mock.patch.object(serve, '_audio_alert_scan'):
            serve._audio_record_transcript(feed, '  spaced   out  ', 1.0)
        self.assertEqual(feed['ring'][0][1], 'spaced out')
        self.assertEqual(feed['pending'][0][1], 'spaced out')
        # silence is an honest drop
        serve._audio_record_transcript(feed, '   ', 2.0)
        self.assertEqual(len(feed['ring']), 1)

    def test_rate_refusal_queues_for_colab(self):
        feed = _feed()
        path = _segment(feed)
        serve._audio_state['colab_enabled'] = True
        for i in range(10):
            serve._audio_rate_ok(1000.0 + i)
        self.assertFalse(serve._audio_handle_segment(feed, path, 1010.0))
        self.assertEqual(serve._audio_state['colab'], [('feed1', path)])
        self.assertTrue(os.path.exists(path))

    def test_transcribe_failure_keeps_file(self):
        feed = _feed()
        path = _segment(feed)
        with unittest.mock.patch.object(
                serve, '_audio_rate_ok', return_value=True), \
                unittest.mock.patch.object(
                    serve, '_audio_transcribe_wav',
                    side_effect=RuntimeError('groq down')):
            self.assertFalse(serve._audio_handle_segment(feed, path,
                                                         time.time()))
        self.assertTrue(os.path.exists(path))

    def test_happy_consumes_segment(self):
        feed = _feed()
        path = _segment(feed)
        serve._audio_state['feeds'] = [feed]
        with unittest.mock.patch.object(
                serve, '_audio_rate_ok', return_value=True), \
                unittest.mock.patch.object(
                    serve, '_audio_transcribe_wav',
                    return_value='transcript text'):
            self.assertTrue(serve._audio_handle_segment(feed, path,
                                                        time.time()))
        self.assertFalse(os.path.exists(path))
        self.assertEqual(feed['pending'][0][1], 'transcript text')


class FeedEnsure(unittest.TestCase):
    def setUp(self):
        _reset_state()

    def tearDown(self):
        _reset_state()

    def test_respawn_backoff_doubles(self):
        feed = _feed()
        dead = unittest.mock.MagicMock()
        dead.poll.return_value = 1
        dead.returncode = 1
        feed['proc'] = dead
        feed['backoff'] = 10.0
        now = 1000.0
        serve._audio_feed_ensure(feed, now)
        self.assertEqual(feed['backoff'], 20.0)
        self.assertEqual(feed['next_start'], now + 20.0)
        # before next_start: no spawn attempt
        feed['proc'] = None
        with unittest.mock.patch.object(serve.subprocess, 'Popen') as popen:
            serve._audio_feed_ensure(feed, now + 5)
        popen.assert_not_called()
        # past next_start: spawns and resets backoff
        with unittest.mock.patch.object(serve.subprocess, 'Popen',
                                        return_value='PROC') as popen:
            serve._audio_feed_ensure(feed, now + 30)
        popen.assert_called_once()
        self.assertEqual(feed['backoff'], 5.0)
        self.assertEqual(feed['proc'], 'PROC')

    def test_spawn_failure_backs_off_max(self):
        feed = _feed()
        with unittest.mock.patch.object(
                serve.subprocess, 'Popen',
                side_effect=OSError('no ffmpeg')):
            serve._audio_feed_ensure(feed, 1000.0)
        self.assertEqual(feed['next_start'],
                         1000.0 + serve._AUDIO_LISTEN_FFMPEG_BACKOFF_MAX_S)
