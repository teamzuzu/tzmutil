import io
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tzmutil


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='Test Schedule ')
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / 'daily.plist'
        self.prefs = {'AutoBackup': 1, 'AutoBackupInterval': 86400}
        self.loaded = False
        self.fail_action = None
        self.actions = []

        def apply(tool, action, *args):
            self.actions.append(action)
            if action == self.fail_action:
                self.fail_action = None
                raise OSError('denied')
            if tool == '/bin/launchctl':
                if action == 'bootstrap':
                    self.assertEqual(args, ('system', str(self.file)))
                    self.loaded = True
                else:
                    self.assertEqual((action, *args), ('bootout', tzmutil.SCHEDULE_TARGET))
                    self.loaded = False
            else:
                self.assertEqual(tool, '/usr/bin/tmutil')
                self.assertIn(action, ('enable', 'disable'))
                self.prefs['AutoBackup'] = int(action == 'enable')

        for mock in [patch('tzmutil.SCHEDULE_FILE', self.file),
                     patch('tzmutil.preferences', return_value=self.prefs),
                     patch('tzmutil.job_loaded', side_effect=lambda: self.loaded),
                     patch('tzmutil.schedule_command', side_effect=apply),
                     patch('os.geteuid', return_value=0),
                     patch('sys.stdout', new_callable=io.StringIO),
                     patch('sys.stderr', new_callable=io.StringIO)]:
            mock.start()
            self.addCleanup(mock.stop)

    def run_cli(self, *args):
        with patch('sys.argv', ['tzmutil', 'schedule', *args]), patch('sys.stdout', new_callable=io.StringIO) as out:
            code = tzmutil.main()
        return code, out.getvalue()

    def test_install_change_restore(self):
        self.assertIn('Daily at 02:00', self.run_cli('02:00')[1])
        self.assertEqual(self.actions, ['bootstrap', 'disable'])
        data = plistlib.loads(self.file.read_bytes())
        self.assertEqual(data['StartCalendarInterval'], {'Hour': 2, 'Minute': 0})
        self.assertEqual(data['ProgramArguments'], ['/usr/bin/tmutil', 'startbackup', '--auto', '--rotation'])
        self.assertEqual(self.run_cli('23:59')[0], 0)
        self.assertIn('Daily at 23:59', self.run_cli()[1])
        self.assertEqual(tzmutil.read_job()[1], (True, 86400))
        self.assertEqual(self.run_cli('disable'), (0, '  schedule: Daily\n  scheduler: macOS\n'))
        self.assertFalse(self.loaded)
        self.assertFalse(self.file.exists())
        self.assertEqual(self.actions[-2:], ['enable', 'bootout'])

    def test_manual_and_noop(self):
        self.prefs['AutoBackup'] = 0
        self.assertEqual(self.run_cli('disable')[0], 0)
        self.assertFalse(self.actions)
        self.assertEqual(self.run_cli('00:00')[0], 0)
        self.assertIn('Manual', self.run_cli('disable')[1])
        self.assertEqual(self.actions, ['bootstrap', 'bootout'])

    def test_invalid_and_missing(self):
        for value in ('24:00', '2:00', '00:60', 'never'):
            self.assertEqual(self.run_cli(value)[0], 2)
        self.prefs.clear()
        self.assertEqual(self.run_cli()[0], 1)
        self.assertEqual(self.run_cli('02:00')[0], 1)
        self.assertFalse(self.actions)

    def test_install_failure_keeps_native(self):
        for action in ('bootstrap', 'disable'):
            self.fail_action = action
            self.assertEqual(self.run_cli('02:00')[0], 1)
            self.assertFalse(self.loaded)
            self.assertFalse(self.file.exists())
            self.assertTrue(self.prefs['AutoBackup'])

    def test_failed_update_or_restore_keeps_old_job(self):
        self.assertEqual(self.run_cli('03:45')[0], 0)
        for action, value in [('bootstrap', '05:15'), ('enable', 'disable')]:
            self.fail_action = action
            self.assertEqual(self.run_cli(value)[0], 1)
            self.assertTrue(self.loaded)
            self.assertIn('03:45', self.run_cli()[1])

    def test_inactive_and_conflicting_jobs(self):
        self.run_cli('12:30')
        self.loaded = False
        self.assertEqual(self.run_cli()[0], 1)
        self.loaded = True
        self.prefs['AutoBackup'] = 1
        self.assertEqual(self.run_cli()[0], 1)

    def test_foreign_plist_not_overwritten(self):
        self.file.write_bytes(plistlib.dumps({'Label': 'other'}))
        self.assertEqual(self.run_cli('01:00')[0], 1)
        self.assertFalse(self.actions)
        self.assertEqual(plistlib.loads(self.file.read_bytes()), {'Label': 'other'})
