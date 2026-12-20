"""archive_sandboxes.py tests: prefix gating, stage-vs-workspace policy,
tar+delete, retention, and dry-run behavior over a real temp tree."""
import importlib.util
import os
import shutil
import sys
import tarfile
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    'archive_sandboxes', os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))), '..',
        'scripts', 'archive_sandboxes.py'))
ars = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ars)


class Archive(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='tt-arch-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / 'sandboxes'
        self.arc = self.tmp / 'arc'
        self.root.mkdir()
        self.now = time.time()

        def aged(name, hours):
            p = self.root / name
            p.mkdir()
            os.utime(p, (self.now - hours * 3600,
                         self.now - hours * 3600))
        aged('story-1', 8 * 24)
        aged('spike-2', 1)                 # too fresh: skipped
        aged('stage-3', 3)                 # over stage window: deleted
        aged('stage-4', 1)                 # within retry window: kept
        aged('random-5', 8 * 24)           # wrong prefix: untouched
        (self.root / 'a-file.txt').write_text('x')

    def _run(self, dry=False, retention=0):
        ars.archive_old_sandboxes(self.root, self.arc, 7, 2, retention,
                                  dry)

    def test_ages_prefixes_and_tars_workspace(self):
        self._run()
        tar = self.arc / 'story-1.tar.gz'
        self.assertTrue(tar.exists())
        with tarfile.open(tar) as t:
            self.assertIn('story-1', t.getnames()[0])
        self.assertFalse((self.root / 'story-1').exists())
        # policy edges
        self.assertTrue((self.root / 'spike-2').exists())     # fresh
        self.assertFalse((self.root / 'stage-3').exists())    # deleted
        self.assertTrue((self.root / 'stage-4').exists())     # window
        self.assertTrue((self.root / 'random-5').exists())    # not matched
        self.assertTrue((self.root / 'a-file.txt').exists())  # not a dir

    def test_dry_run_touches_nothing(self):
        self._run(dry=True)
        # the archive dir is created eagerly at the top of the pass, but
        # nothing is written into it and no workspace is touched
        self.assertFalse(list(self.arc.glob('*')))
        for name in ('story-1', 'stage-3'):
            self.assertTrue((self.root / name).exists())

    def test_retention_deletes_old_tars(self):
        self._run()
        old = self.arc / 'story-1.tar.gz'
        # age the tarball beyond retention
        os.utime(old, (time.time() - 100 * 86400,) * 2)
        self._run(retention=90)
        self.assertFalse(old.exists())

    def test_tar_failure_cleans_partial_tarball(self):
        with unittest.mock.patch.object(tarfile, 'open',
                                        side_effect=OSError('disk full')):
            self._run()
        self.assertFalse((self.arc / 'story-1.tar.gz').exists())
        # original workspace is kept when archiving failed
        self.assertTrue((self.root / 'story-1').exists())


if __name__ == '__main__':
    unittest.main()
