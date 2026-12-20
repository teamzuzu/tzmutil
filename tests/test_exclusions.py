import io
import plistlib
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import call, patch

import tzmutil


class ExclusionTests(unittest.TestCase):
    path = '/Volumes/Test Disk'

    def invoke(self, args, results, mounted=False, uid=501, interactive=True, stat_error=None):
        with patch('os.geteuid', return_value=uid), patch('sys.stdin.isatty', return_value=interactive), \
                patch('sys.argv', ['tzmutil', 'exclusions', *args, self.path]), \
                patch('tzmutil.Path.stat', side_effect=stat_error), \
                patch('os.path.ismount', return_value=mounted), \
                patch('tzmutil.command', side_effect=results) as command, \
                patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch('sys.stderr', new_callable=io.StringIO) as err:
            code = tzmutil.main()
        return code, out.getvalue(), err.getvalue(), command.call_args_list

    def test_missing_and_inaccessible_add(self):
        for error, expected, message in [(FileNotFoundError(), 0, 'Skipped'),
                                         (PermissionError(13, 'Permission denied'), 1, 'Permission denied')]:
            code, _, err, calls = self.invoke(['add'], [], stat_error=error)
            self.assertEqual(code, expected)
            self.assertIn(message, err)
            self.assertFalse(calls)

    def test_changes_and_verification(self):
        for operation, state in [('add', 'Excluded'), ('remove', 'Included')]:
            for options, flags in [([], ['-p']), (['--sticky'], []), (['--volume'], ['-v'])]:
                with self.subTest(operation=operation, options=options):
                    result = (0, f'[{state}]  {self.path}', '')
                    code, out, err, calls = self.invoke(
                        [operation, *options], [(0, '', ''), result], flags == ['-v'])
                    self.assertEqual(code, 0, err)
                    self.assertIn(state.lower(), out)
                    runner = ["/usr/bin/sudo", "/usr/bin/tmutil"] if flags else ["tmutil"]
                    self.assertEqual(calls, [
                        call(*runner, operation + 'exclusion', *flags, self.path),
                        call('tmutil', 'isexcluded', self.path)])

    def test_root_skips_sudo(self):
        _, _, _, calls = self.invoke(['add'], [(1, '', 'denied')], uid=0)
        self.assertEqual(calls, [call('tmutil', 'addexclusion', '-p', self.path)])

    def test_noninteractive_sudo_does_not_prompt(self):
        _, _, _, calls = self.invoke(['remove'], [(1, '', 'denied')], interactive=False)
        self.assertEqual(calls, [call('/usr/bin/sudo', '-n', '/usr/bin/tmutil',
                                      'removeexclusion', '-p', self.path)])

    def test_check_only(self):
        code, out, _, calls = self.invoke(['check'], [(0, '[Excluded]  ' + self.path, '')])
        self.assertEqual(code, 0)
        self.assertIn('excluded', out)
        self.assertEqual(calls, [call('tmutil', 'isexcluded', self.path)])

    def test_permission_failure(self):
        code, _, err, calls = self.invoke(['add'], [(1, '', 'permission denied')])
        self.assertEqual(code, 1)
        self.assertIn('permission denied', err)
        self.assertEqual(len(calls), 1)

    def test_failed_verification(self):
        for result in [(1, '', 'offline'), (0, 'unexpected', ''), (0, '[Included] /other', '')]:
            code, _, err, _ = self.invoke(['remove'], [(0, '', ''), result])
            self.assertEqual(code, 1)
            self.assertIn('verification failed', err)
            self.assertIn(result[2] or result[1], err)

    @patch('tzmutil.time.sleep')
    def test_transient_unknown(self, sleep):
        unknown = (0, '[UNKNOWN]   ' + self.path, '')
        confirmed = (0, '[Excluded]  ' + self.path, '')
        code, out, err, calls = self.invoke(['add'], [(0, '', ''), unknown, confirmed])
        self.assertEqual(code, 0, err)
        self.assertIn('excluded', out)
        sleep.assert_called_once_with(0.5)
        self.assertEqual(calls[1:], [call('tmutil', 'isexcluded', self.path)] * 2)

    @patch('tzmutil.time.sleep')
    def test_unknown_fixed_path(self, sleep):
        self.path = '/Users/simonc/.codex'
        result = '[UNKNOWN]   /Users/simonc/.codex'
        for operation, paths, expected in [('add', [self.path], 'path listed'),
                                           ('remove', [], 'path not listed')]:
            with patch('tzmutil.os.stat', side_effect=FileNotFoundError(2, 'No such file')), \
                    patch('tzmutil.exclusions', return_value=paths):
                code, out, err, _ = self.invoke([operation], [(0, '', '')] + [(0, result, '')] * 3)
            self.assertEqual(sleep.call_args_list, [call(0.5), call(1)])
            sleep.reset_mock()
            self.assertEqual(code, 1)
            self.assertFalse(out)
            for message in (result, 'No such file', expected, 'remains unknown'):
                self.assertIn(message, err)

    def test_unknown_existing_path(self):
        with patch('tzmutil.os.stat'), patch('tzmutil.exclusions') as paths:
            code, _, err, _ = self.invoke(['check'], [(0, '[UNKNOWN]   ' + self.path, '')])
        self.assertEqual(code, 1)
        self.assertIn('path exists', err)
        paths.assert_not_called()

    def test_still_excluded(self):
        code, out, err, _ = self.invoke(['remove'], [(0, '', ''), (0, '[Excluded] ' + self.path, '')])
        self.assertEqual(code, 1)
        self.assertIn('excluded', out)
        self.assertIn('inherited', err)

    def test_volume_mode_must_match_target(self):
        for options, mounted in [([], True), (['--sticky'], True), (['--volume'], False)]:
            code, _, _, calls = self.invoke(['add', *options], [], mounted)
            self.assertEqual(code, 1)
            self.assertFalse(calls)


class ExclusionListTests(unittest.TestCase):
    @patch('tzmutil.subprocess.run')
    def test_live_preferences(self, run):
        paths = ['/Users/simonc/Library', '/Users/simonc/Build Cache']
        run.return_value = subprocess.CompletedProcess([], 0, plistlib.dumps({'SkipPaths': paths}))
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(tzmutil.show_exclusions(), 0)
        self.assertEqual(out.getvalue().splitlines(), ['configured path exclusions: 2', *['  ' + p for p in paths]])
        for path in paths:
            self.assertIn(path, out.getvalue())

    def test_exclusion_list_terminal_colors(self):
        with patch('tzmutil.exclusions', return_value=['/Build Cache']), \
                patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch.object(out, 'isatty', return_value=True), \
                patch.dict('os.environ', {'TERM': 'xterm'}, clear=True):
            tzmutil.show_exclusions()
            self.assertIn('\033[34mconfigured path exclusions:\033[0m \033[35m1\033[0m', out.getvalue())
            self.assertIn('\033[32m/Build Cache\033[0m', out.getvalue())
            with patch.dict('os.environ', NO_COLOR='1'):
                out.seek(0)
                out.truncate()
                tzmutil.show_exclusions()
                self.assertNotIn('\033', out.getvalue())

    @patch('tzmutil.subprocess.run')
    def test_unavailable_preferences(self, run):
        for code, data in [(1, plistlib.dumps({'SkipPaths': []})), (0, b'<plist>'),
                           (0, plistlib.dumps({})), (0, plistlib.dumps({'SkipPaths': [1]}))]:
            run.return_value = subprocess.CompletedProcess([], code, data, b'access denied')
            with patch('sys.stderr', new_callable=io.StringIO) as err:
                self.assertEqual(tzmutil.show_exclusions(), 1)
            self.assertIn('access denied' if code else 'Cannot read', err.getvalue())


class ExclusionTransferTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / 'tzmutil.exclusions'
        override = patch('tzmutil.EXCLUSION_FILE', self.file)
        override.start()
        self.addCleanup(override.stop)

    def invoke(self, operation):
        with patch('sys.argv', ['tzmutil', 'exclusions', operation]), \
                patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch('sys.stderr', new_callable=io.StringIO) as err:
            code = tzmutil.main()
        return code, out.getvalue(), err.getvalue()

    @patch('tzmutil.manage_exclusion', return_value=0)
    def test_round_trip(self, manage):
        self.file.touch()
        paths = ['/Users/simonc/.codex', '/Users/simonc/Build Cache', '/tmp/Café ']
        with patch('tzmutil.exclusions', return_value=paths):
            self.assertEqual(self.invoke('export')[0], 0)
        self.assertEqual(self.file.read_text(), '\n'.join(paths) + '\n')
        self.assertEqual(self.invoke('import')[0], 0)
        self.assertEqual(manage.call_args_list, [call('add', p, 'fixed') for p in paths])

    def test_export_creates_only_the_list(self):
        folder = self.file.parent / 'Missing Folder'
        item = self.file.parent / 'Missing File.txt'
        paths = [str(folder), str(item)]
        with patch('tzmutil.exclusions', return_value=paths):
            self.assertEqual(self.invoke('export')[0], 0)
        self.assertEqual(self.file.read_text().splitlines(), paths)
        self.assertFalse(folder.exists())
        self.assertFalse(item.exists())

    def test_merge_export(self):
        self.file.write_text('/older Mac\n\n/shared\n/older Mac')
        for paths in (['/shared', '/Build Cache', '/Build Cache'], ['/Build Cache'], []):
            with patch('tzmutil.exclusions', return_value=paths):
                self.assertEqual(self.invoke('export')[0], 0)
            self.assertEqual(self.file.read_text(), '/older Mac\n/shared\n/Build Cache\n')

    @patch('tzmutil.exclusions', return_value=['/new'])
    def test_invalid_existing_export(self, exclusions):
        for data in (b'/valid\nrelative\n', b'/bad\xff'):
            self.file.write_bytes(data)
            self.assertEqual(self.invoke('export')[0], 1)
            self.assertEqual(self.file.read_bytes(), data)

    def test_preserve_export_on_error(self):
        self.file.write_text('/original\n')
        for paths in (None, ['/broken\n/path']):
            with patch('tzmutil.exclusions', return_value=paths):
                self.assertEqual(self.invoke('export')[0], 1)
            self.assertEqual(self.file.read_text(), '/original\n')

    @patch('tzmutil.manage_exclusion')
    def test_missing_or_invalid_file(self, manage):
        self.assertEqual(self.invoke('import')[0], 1)
        self.file.write_text('/valid\n\nrelative\n')
        code, _, err = self.invoke('import')
        self.assertEqual(code, 1)
        self.assertIn('line 3', err)
        manage.assert_not_called()

    @patch('tzmutil.manage_exclusion', side_effect=[1, 0])
    def test_partial_failure(self, manage):
        self.file.write_bytes(b'/first\r\n\r\n/first\r\n/second path')
        code, out, _ = self.invoke('import')
        self.assertEqual(code, 1)
        self.assertIn('verified: 1. Failed or unverified: 1', out)
        self.assertEqual(manage.call_args_list, [
            call('add', '/first', 'fixed'), call('add', '/second path', 'fixed')])

    @patch('tzmutil.command')
    def test_import_skips_missing_local_path(self, command):
        present = self.file.parent / 'Build Cache'
        present.mkdir()
        self.file.write_text(f'{present}/missing\n{present}\n')
        command.side_effect = [(0, '', ''), (0, f'[Excluded] {present}', '')]
        code, out, err = self.invoke('import')
        self.assertEqual(code, 0, err)
        self.assertIn('Skipped: 1', out)
        self.assertIn('verified: 1', out)
        self.assertEqual(command.call_count, 2)

    @patch('tzmutil.exclusions', return_value=['/missing path', '/other', '/other'])
    @patch('builtins.input', return_value='y')
    @patch('tzmutil.manage_exclusion', side_effect=[1, 0])
    def test_remove_all_continues_after_failure(self, manage, prompt, paths):
        code, out, _ = self.invoke('remove-all')
        self.assertEqual(code, 1)
        prompt.assert_called_once()
        self.assertIn('verified: 1. Failed or unverified: 1', out)
        self.assertEqual(manage.call_args_list, [
            call('remove', '/missing path', 'fixed'), call('remove', '/other', 'fixed')])

    @patch('tzmutil.manage_exclusion')
    @patch('builtins.input', return_value='')
    def test_remove_all_no_changes(self, prompt, manage):
        for paths, expected in [(None, 1), ([], 0), (['/valid'], 1)]:
            with patch('tzmutil.exclusions', return_value=paths):
                self.assertEqual(self.invoke('remove-all')[0], expected)
        prompt.assert_called_once()
        manage.assert_not_called()
