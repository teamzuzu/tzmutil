import contextlib
import io
import plistlib
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import tzmutil


class ReportingTests(unittest.TestCase):
    def test_spinner_clears_after_failed_lookup(self):
        shown = threading.Event()

        class Terminal(io.StringIO):
            def isatty(self):
                return True

            def write(self, text):
                if 'Finding last completed backup' in text:
                    shown.set()
                return super().write(text)

        def fail(*args, **kwargs):
            self.assertTrue(shown.wait(3))
            raise OSError('offline')

        with patch.dict(tzmutil.os.environ, TERM='xterm'), patch.object(tzmutil.subprocess, 'run', fail), \
                contextlib.redirect_stdout(Terminal()), contextlib.redirect_stderr(Terminal()) as err:
            self.assertEqual(tzmutil.command('tmutil', 'latestbackup', '-t'), (1, '', 'offline'))
        self.assertTrue(err.getvalue().endswith('\r\033[2K'))

    def test_redirected_output_skips_spinner(self):
        with contextlib.redirect_stdout(io.StringIO()), patch.object(threading, 'Thread') as worker:
            with tzmutil.waiting('Checking backup job'):
                worker.assert_not_called()

    def test_status_queries_destinations_without_listing_backups(self):
        data = plistlib.dumps({'Destinations': [
            dict(Name='TimeMachine', Kind='Network', URL='smb://user@nas/TimeMachine', QuotaGB=302),
            dict(Name='Backup Disk', Kind='Local', MountPoint='/Volumes/Backup Disk'),
        ]}).decode()
        with patch.object(tzmutil.subprocess, 'run', return_value=SimpleNamespace(stdout='{"Running": 0}')), patch.object(tzmutil, 'exclusions') as exclusions, \
                patch.object(tzmutil, 'command', side_effect=[(0, data, ''), (0, '{}', ''), (0, '2026-12-17-182106', '')]) as command, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.status(), 0)
        exclusions.assert_not_called()
        self.assertEqual([args for args, kwargs in command.call_args_list],
                         [('tmutil', 'destinationinfo', '-X'), ('tmutil', 'status'), ('tmutil', 'latestbackup', '-t')])
        self.assertLess(out.getvalue().index('Quota: Not reported'), out.getvalue().index('Job: Idle'))
        self.assertLess(out.getvalue().index('Job: Idle'), out.getvalue().index('Last completed backup'))
        self.assertIn('Last completed backup: 2026-12-17 18:21:06', out.getvalue())
        self.assertNotIn('EXCLUSIONS', out.getvalue())
        for label in ('smb://nas/TimeMachine', 'Quota: 302 GB', 'Backup Disk', 'Quota: Not reported'):
            self.assertIn(label, out.getvalue())
        self.assertNotIn('/Volumes/', out.getvalue())
        self.assertNotIn('BACKUPS', out.getvalue())

    def test_last_backup_errors(self):
        for result in [(1, '', 'Full Disk Access required'), (0, '', ''), (0, '2026-02-30-120000', '')]:
            with patch.object(tzmutil, 'command', return_value=result), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(tzmutil.show_last_backup(), 1)
                self.assertIn('Last completed backup: Unavailable', out.getvalue())
                self.assertIn(result[2] or 'invalid backup timestamp', out.getvalue())

    def test_destination_errors(self):
        invalid = plistlib.dumps({'Destinations': [dict(Name='Disk', Kind='Local', QuotaGB='unknown')]}).decode()
        for result, diagnostic in [((1, '', 'offline'), 'offline'), ((0, '<plist>', ''), 'interpret'),
                                   ((0, invalid, ''), 'Quota: Unavailable')]:
            with patch.object(tzmutil, 'command', return_value=result), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(tzmutil.show_destinations(), 1)
                self.assertIn(diagnostic, out.getvalue())

    def test_backup_and_size_use_matching_dates_and_hide_mount_paths(self):
        path = '/Volumes/.timemachine/id/2026-12-17-182106.backup'
        with patch.object(tzmutil, 'command', return_value=(0, path, '')), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.show_backups(), 0)
            listing = out.getvalue()
        space = SimpleNamespace(f_blocks=1000, f_bfree=400, f_bavail=300, f_frsize=1024)
        results = [(0, path, ''), (0, '1048576\t' + path, ''), (0, path, '')]
        with patch.object(tzmutil, 'authorize_size_scan', return_value=True), patch.object(tzmutil, 'command', side_effect=results), patch.object(tzmutil.os, 'statvfs', return_value=space), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.size(None), 0)
            size = out.getvalue()
        for text in (listing, size):
            self.assertIn('2026-12-17 18:21:06', text)
            self.assertNotIn('/Volumes/', text)
        self.assertIn('Backup size: 1.0 GiB', size)
        self.assertIn('Completed backups: 1', size)
        self.assertIn('may include other data', size)

    def test_size_reports_partial_du_failure(self):
        path = '/Volumes/Backup Disk/2026-12-17-182106.backup'
        space = SimpleNamespace(f_blocks=1000, f_bfree=400, f_bavail=300, f_frsize=1024)
        with patch.object(tzmutil, 'authorize_size_scan', return_value=True), patch.object(tzmutil, 'command', side_effect=[(1, '10\t' + path, 'Permission denied'), (0, path, '')]), patch.object(tzmutil.os, 'statvfs', return_value=space), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.size(path), 1)
            self.assertIn('Backup size: at least 10.0 KiB (incomplete estimate)', out.getvalue())
            self.assertIn('Could not read 1 item(s) due to permissions', out.getvalue())
            self.assertNotIn(path, out.getvalue())

    def test_authentication_failure_stops_before_scan(self):
        with patch.object(tzmutil, 'authorize_size_scan', return_value=False), patch.object(tzmutil, 'command') as command:
            self.assertEqual(tzmutil.size(None), 1)
            command.assert_not_called()

    def test_backup_list_failure_is_not_empty_success(self):
        with patch.object(tzmutil, 'command', return_value=(1, '', 'destination offline')), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.show_backups(), 1)
            self.assertIn('destination offline', out.getvalue())
            self.assertNotIn('No completed backups', out.getvalue())


if __name__ == '__main__':
    unittest.main()
