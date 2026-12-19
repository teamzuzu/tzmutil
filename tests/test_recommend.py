import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tzmutil


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        prefs = patch("tzmutil.exclusions", return_value=[])
        self.preferences = prefs.start()
        self.addCleanup(prefs.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.folder = self.home / 'Build Files'
        self.folder.mkdir()
        self.large = self.folder / 'large file'
        self.large.write_bytes(os.urandom(65536))
        (self.home / '.cache').mkdir()
        (self.home / '.cache' / 'small').write_bytes(b'small')
        (self.home / 'link').symlink_to(self.home)

    def report(self, response=None):
        def check(tool, verb, *paths):
            self.assertEqual((tool, verb), ('/usr/bin/tmutil', 'isexcluded'))
            return response or (0, '\n'.join(
                ('[Excluded]' if path == str(self.large) else '[Included]') + '  ' + path
                for path in paths), '')

        with patch('os.geteuid', return_value=0), \
                patch('tzmutil.command', side_effect=check), patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch('sys.stderr', new_callable=io.StringIO) as err:
            code = tzmutil.recommendations(self.home, 1)
        return code, out.getvalue(), err.getvalue()

    def test_recursive_top_and_known_candidates(self):
        code, out, err = self.report()
        self.assertEqual(code, 0, err)
        self.assertIn('.cache', out)
        self.assertNotIn('large file', out)
        self.assertIn('.cache/small', out)
        self.assertNotIn('link', out)
        self.assertIn('Regenerable application caches', out)

    def test_partial_scan(self):
        scan = os.scandir

        def restricted(path):
            if path == str(self.folder):
                raise PermissionError('blocked')
            return scan(path)

        with patch('os.scandir', restricted):
            code, out, err = self.report()
        self.assertEqual(code, 1)
        self.assertIn('blocked', err)
        self.assertIn('partial scan', out)
        self.assertNotIn('Build Files', out)
        self.assertIn('.cache/small', out)

    def test_unknown_status(self):
        for response in [(1, '', 'denied'), (0, 'malformed', '')]:
            code, out, err = self.report(response)
            self.assertEqual(code, 1)
            self.assertNotIn('large file', out)
            self.assertIn('status unavailable', err)
            self.assertNotIn('Regenerable', out)

    def test_excluded_tree_is_skipped(self):
        with patch('os.geteuid', return_value=0), patch('tzmutil.command') as check, \
                patch('sys.stdout', new_callable=io.StringIO) as out:
            check.side_effect = lambda tool, verb, *paths: (
                0, '\n'.join(('[Excluded] ' if path == str(self.folder) else '[Included] ') + path
                             for path in paths), '')
            self.assertEqual(tzmutil.recommendations(self.home, 1), 0)
        self.assertNotIn('Build Files', out.getvalue())
        self.assertIn('.cache/small', out.getvalue())
        for args, _ in check.call_args_list:
            self.assertNotIn(str(self.large), args)

    def test_sudo_preserves_target_and_propagates_failure(self):
        with patch('os.geteuid', return_value=501), patch('tzmutil.subprocess.run') as run, \
                patch('sys.stdin.isatty', return_value=True), patch('tzmutil.scan_home') as scan:
            run.return_value.returncode = 1
            self.assertEqual(tzmutil.recommendations(self.folder, 3), 1)
            args = run.call_args[0][0]
            self.assertEqual(args[:2], ['/usr/bin/sudo', '/usr/bin/python3'])
            self.assertEqual(args[-5:], ['recommend', '--home', str(self.folder), '--top', '3'])
            scan.assert_not_called()

    def test_nested_exclusions_pruned_before_open(self):
        fixed = self.folder / 'Fixed Cache'
        sticky = self.folder / 'Sticky Cache'
        for folder in (fixed, sticky):
            folder.mkdir()
            (folder / 'ignored').write_bytes(os.urandom(65536))
        self.preferences.return_value = [str(fixed)]
        checked = []

        def check(tool, verb, *paths):
            checked.extend(paths)
            return 0, '\n'.join(('[Excluded] ' if p == str(sticky) else '[Included] ') + p
                                for p in paths), ''

        with patch('tzmutil.command', side_effect=check), patch('os.scandir', wraps=os.scandir) as scan:
            _, dirs, _, errors = tzmutil.scan_home(str(self.home), 10, {})
        self.assertEqual(errors, 0)
        self.assertNotIn(str(fixed), checked)
        self.assertIn(str(sticky), checked)
        for folder in (fixed, sticky):
            self.assertNotIn(str(folder), [args[0] for args, _ in scan.call_args_list])
            self.assertNotIn(str(folder / 'ignored'), checked)
        self.assertIn((self.large.stat().st_blocks * 512, str(self.folder)), dirs)

    def test_excluded_scan_root(self):
        self.preferences.return_value = [str(self.home)]
        with patch('os.scandir') as scan, patch('tzmutil.command') as check:
            self.assertEqual(tzmutil.scan_home(str(self.folder), 1, {}), ([], [], {}, 0))
            scan.assert_not_called()
            check.assert_not_called()

    def test_unknown_subtree_only_invalidates_its_ancestors(self):
        unknown = self.folder / 'unknown'
        excluded = self.home / '.cache' / 'excluded'
        unknown.mkdir()
        excluded.mkdir()

        def check(tool, verb, *paths):
            return 0, '\n'.join(('[Excluded] ' if p == str(excluded) else '[Included] ') + p
                                for p in paths if p != str(unknown)), ''

        with patch('tzmutil.command', side_effect=check), patch('sys.stderr', new_callable=io.StringIO):
            _, dirs, _, errors = tzmutil.scan_home(str(self.home), 10, {})
        self.assertEqual(errors, 1)
        self.assertEqual([path for _, path in dirs], [str(self.home / '.cache')])
