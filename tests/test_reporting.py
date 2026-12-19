import contextlib
import io
import re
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
                if 'Listing backups' in text:
                    shown.set()
                return super().write(text)

        def fail(*args, **kwargs):
            self.assertTrue(shown.wait(3))
            raise OSError('offline')

        with patch.dict(tzmutil.os.environ, TERM='xterm'), patch.object(tzmutil.subprocess, 'run', fail), \
                contextlib.redirect_stdout(Terminal()), contextlib.redirect_stderr(Terminal()) as err:
            self.assertEqual(tzmutil.command('tmutil', 'listbackups'), (1, '', 'offline'))
        self.assertTrue(err.getvalue().endswith('\r\033[2K'))

    def test_redirected_output_skips_spinner(self):
        with contextlib.redirect_stdout(io.StringIO()), patch.object(threading, 'Thread') as worker:
            with tzmutil.waiting('Checking backup job'):
                worker.assert_not_called()

    def test_no_arguments_match_help(self):
        outputs = []
        for args in ([], ['-h']):
            with patch('sys.argv', ['tzmutil', *args]), contextlib.redirect_stdout(io.StringIO()) as out, \
                    self.assertRaises(SystemExit) as exit_code:
                tzmutil.main()
            self.assertEqual(exit_code.exception.code, 0)
            self.assertIn('usage: tzmutil [-h] COMMAND ...', out.getvalue())
            self.assertNotIn('{', out.getvalue())
            self.assertEqual(out.getvalue().count('backup-now'), 1)
            outputs.append(out.getvalue())
        self.assertEqual(*outputs)

    def test_invalid_command_shows_full_help(self):
        for prefix in ([], ['exclusions']):
            with patch('sys.argv', ['tzmutil', *prefix, '-h']), \
                    contextlib.redirect_stdout(io.StringIO()) as help_text, self.assertRaises(SystemExit):
                tzmutil.main()
            with patch('sys.argv', ['tzmutil', *prefix, 'oops']), \
                    contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as result:
                tzmutil.main()
            self.assertEqual(result.exception.code, 2)
            self.assertEqual(out.getvalue(), '')
            self.assertTrue(err.getvalue().startswith(help_text.getvalue()))
            self.assertIn('invalid choice', err.getvalue())
            self.assertIn('oops', err.getvalue())

    def test_terminal_palette_preserves_plain_output(self):
        def render(env):
            with patch.dict('os.environ', env, clear=True), patch('sys.argv', ['tzmutil', '-h']), \
                    contextlib.redirect_stdout(io.StringIO()) as out, patch.object(out, 'isatty', return_value=True), \
                    patch('tzmutil.command', return_value=(0, '{}', '')), \
                    patch('tzmutil.subprocess.run', return_value=SimpleNamespace(stdout='{"Running":0}')):
                with self.assertRaises(SystemExit):
                    tzmutil.main()
                tzmutil.show_time_machine()
                tzmutil.backup_row('aabbcc112233', '2026-12-19-214227', 'TimeMachine')
                return out.getvalue()

        colored = render({'TERM': 'xterm'})
        for color, text in [(34, 'commands:'), (34, 'time machine'), (90, 'Idle'), (36, 'aabbcc112233'),
                            (32, '2026-12-19 21:42:27'), (35, 'TimeMachine')]:
            self.assertIn(f'\033[{color}m{text}\033[0m', colored)
        plain = re.sub(r'\033\[[0-9]+m', '', colored)
        self.assertEqual(render({'TERM': 'xterm', 'NO_COLOR': '1'}), plain)
        self.assertEqual(render({'TERM': 'dumb'}), plain)

    def test_backup_now(self):
        for result in [(0, '', ''), (1, '', 'destination unavailable')]:
            with patch('sys.argv', ['tzmutil', 'backup-now']), patch('tzmutil.monitor', return_value=0) as monitor, \
                    patch('tzmutil.command', return_value=result) as command, \
                    contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(tzmutil.main(), result[0])
            command.assert_called_once_with('tmutil', 'startbackup')
            if result[0]:
                self.assertIn(result[2], err.getvalue())
                monitor.assert_not_called()
            else:
                monitor.assert_called_once_with()

    def test_monitor_refreshes_only_job_and_recovers(self):
        running = SimpleNamespace(stdout='{"Running":1,"BackupPhase":"Copying","Progress":{"Percent":0.334}}')
        idle = SimpleNamespace(stdout='{"Running":0}')
        with patch('sys.argv', ['tzmutil', 'monitor']), \
                patch('tzmutil.command', side_effect=[(1, '', 'offline'), (0, '{}', ''), (0, '{}', '')]) as query, \
                patch('tzmutil.subprocess.run', side_effect=[running, idle]), \
                patch('tzmutil.time.monotonic', side_effect=[0, 0.25, 5, 5, 10, 10]), \
                patch('tzmutil.time.sleep', side_effect=[None, None, KeyboardInterrupt]) as sleep, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.main(), 0)
        self.assertEqual([args for args, _ in query.call_args_list], [('tmutil', 'status')] * 3)
        self.assertEqual([args[0] for args, _ in sleep.call_args_list], [4.75, 5, 5])
        self.assertEqual(out.getvalue().count('time machine'), 3)
        self.assertNotIn('updated:', out.getvalue())
        self.assertEqual(len(re.findall(r'(?m)^time machine - \d{4}-\d\d-\d\d \d\d:\d\d:\d\d ', out.getvalue())), 3)
        self.assertNotIn('kill backup job', out.getvalue())
        for label in ('Unavailable: offline', 'job: Running', 'phase: Copying', 'progress: 33.4%', 'job: Idle'):
            self.assertIn(label, out.getvalue())
        self.assertNotIn('\033', out.getvalue())

    @patch('tzmutil.read_job', return_value=None)
    @patch('tzmutil.preferences', return_value={'AutoBackup': 1, 'AutoBackupInterval': 86400})
    def test_status_lists_backups_without_latest(self, prefs, job):
        history = '2026-12-16-120000\n2026-12-17-182106'
        data = plistlib.dumps({'Destinations': [
            dict(Name='TimeMachine', Kind='Network', ID='nas', MountPoint='/Volumes/NAS', URL='smb://user@nas/TimeMachine', QuotaGB=302),
            dict(Name='Backup Disk', Kind='Local', ID='local', MountPoint='/Volumes/Backup Disk'),
        ]}).decode()
        with patch.object(tzmutil.subprocess, 'run', return_value=SimpleNamespace(stdout='{"Running": 0}')), patch.object(tzmutil, 'exclusions') as exclusions, \
                patch.object(tzmutil, 'command', side_effect=[(0, data, ''), (0, '{}', ''), (0, history, ''), (0, '', '')]) as command, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.status(), 0)
        exclusions.assert_not_called()
        self.assertEqual([args for args, kwargs in command.call_args_list],
                         [('tmutil', 'destinationinfo', '-X'), ('tmutil', 'status'),
                          ('tmutil', 'listbackups', '-t', '-d', '/Volumes/NAS'),
                          ('tmutil', 'listbackups', '-t', '-d', '/Volumes/Backup Disk')])
        self.assertLess(out.getvalue().index('quota: Not reported'), out.getvalue().index('job: Idle'))
        self.assertNotIn('Last completed backup', out.getvalue())
        self.assertIn('schedule: Daily\n  scheduler: macOS', out.getvalue())
        self.assertNotIn('EXCLUSIONS', out.getvalue())
        for label in ('smb://nas/TimeMachine', 'quota: 302 GB', 'Backup Disk', 'quota: Not reported'):
            self.assertIn(label, out.getvalue())
        self.assertNotIn('/Volumes/', out.getvalue())
        self.assertIn('completed backups', out.getvalue())
        self.assertIn('2 completed backup(s)', out.getvalue())
        self.assertLess(out.getvalue().index('job: Idle'), out.getvalue().index('2026-12-16 12:00:00'))

    def test_status_reports_history_failure(self):
        with patch('tzmutil.show_schedule', return_value=0), patch.object(tzmutil, 'show_destinations', return_value=0), \
                patch.object(tzmutil, 'show_job', return_value=False), \
                patch.object(tzmutil, 'command', return_value=(1, '', 'Full Disk Access required')), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.status(), 1)
        self.assertIn('Unavailable: Full Disk Access required', out.getvalue())

    def test_destination_errors(self):
        invalid = plistlib.dumps({'Destinations': [dict(Name='Disk', Kind='Local', QuotaGB='unknown')]}).decode()
        for result, diagnostic in [((1, '', 'offline'), 'offline'), ((0, '<plist>', ''), 'interpret'),
                                   ((0, invalid, ''), 'quota: Unavailable')]:
            with patch.object(tzmutil, 'command', return_value=result), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(tzmutil.show_destinations(tzmutil.read_destinations()), 1)
                self.assertIn(diagnostic, out.getvalue())

    def test_backup_listing_formats_dates_and_hides_mount_paths(self):
        path = '2026-12-17-182106'
        with patch.object(tzmutil, 'command', return_value=(0, path, '')), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.show_backups([dict(Name='Disk', ID='abc', MountPoint='/Volumes/Backup Disk')]), 0)
            listing = out.getvalue()
        self.assertIn('2026-12-17 18:21:06', listing)
        self.assertNotIn('/Volumes/', listing)

    def test_backup_list_failure_is_not_empty_success(self):
        with patch.object(tzmutil, 'command', return_value=(1, '', 'destination offline')), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tzmutil.show_backups([dict(Name='Disk', ID='abc', MountPoint='/Volumes/Backup Disk')]), 1)
            self.assertIn('destination offline', out.getvalue())
            self.assertNotIn('No completed backups', out.getvalue())


class MonitorKeyTests(unittest.TestCase):
    @patch.dict('os.environ', NO_COLOR='1')
    def test_stop_key(self):
        for active, response, message in [
            (True, (0, '', ''), 'cancellation requested'),
            (True, (1, '', 'denied'), 'Cannot stop backup: denied'),
            (False, None, 'No confirmed running backup'),
            (None, None, 'No confirmed running backup'),
        ]:
            with patch('sys.stdin.isatty', return_value=True), \
                    patch('sys.stdout', new_callable=io.StringIO) as out, \
                    patch.object(out, 'isatty', return_value=True), \
                    patch('tzmutil.show_time_machine', side_effect=[active, False]), \
                    patch('tzmutil.monitor_key', side_effect=['k', 'x']), \
                    patch('tzmutil.command', return_value=response) as command:
                self.assertEqual(tzmutil.monitor(), 0)
            self.assertIn('\n\nx exit b start a backup k kill backup job\n', out.getvalue())
            self.assertIn(message, out.getvalue())
            if active:
                command.assert_called_once_with('tmutil', 'stopbackup')
            else:
                command.assert_not_called()

    @patch.dict('os.environ', TERM='dumb')
    def test_start_and_spacing(self):
        for response, message in [((0, '', ''), 'Backup requested.'), ((1, '', 'offline'), 'Cannot start backup: offline')]:
            idle = SimpleNamespace(stdout='{"Running":0}')
            running = SimpleNamespace(stdout='{"Running":1}')
            status = (0, '{}', '')
            with patch('sys.stdin.isatty', return_value=True), \
                    patch('sys.stdout', new_callable=io.StringIO) as out, \
                    patch.object(out, 'isatty', return_value=True), \
                    patch('tzmutil.subprocess.run', side_effect=[idle, running, running]), \
                    patch('tzmutil.monitor_key', side_effect=['b', None, 'x']), \
                    patch('tzmutil.command', side_effect=[status, response, status, status]) as command:
                self.assertEqual(tzmutil.monitor(), 0)
            self.assertEqual(command.call_args_list[1][0], ('tmutil', 'startbackup'))
            controls = '\n\nx exit b start a backup k kill backup job\n'
            self.assertEqual(len(re.findall(r'time machine - [^\n]+\n\n  job:', out.getvalue())), 3)
            self.assertIn('job: Idle' + controls, out.getvalue())
            self.assertIn(message + controls, out.getvalue())
            self.assertIn('remaining: Unavailable' + controls, out.getvalue())

    def test_exit_keeps_backup_running(self):
        with patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True), \
                patch('tzmutil.show_time_machine', return_value=True), patch('builtins.print'), \
                patch('tzmutil.monitor_key', return_value='x'), patch('tzmutil.command') as command:
            self.assertEqual(tzmutil.monitor(), 0)
            command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
