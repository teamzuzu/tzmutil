import io
import re
import unittest
from unittest.mock import patch

import tzmutil


class DeleteTests(unittest.TestCase):
    disk = dict(Name='Backup Disk', ID='disk-a', MountPoint='/Volumes/Backup Disk')
    stamp = '2026-12-17-182106'
    other = '2026-12-18-192106'

    def setUp(self):
        for name, mock in {
            'dest': patch('tzmutil.read_destinations', return_value=[self.disk]),
            'cmd': patch('tzmutil.command', return_value=(0, self.stamp, '')),
            'confirm': patch('builtins.input', return_value='y'),
            'mounted': patch('os.path.ismount', return_value=True),
            'uid': patch('os.geteuid', return_value=501),
            'tty': patch('sys.stdin.isatty', return_value=True),
        }.items():
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def cli(self, *args):
        with patch('sys.argv', ['tzmutil', *args]), patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch('sys.stderr', new_callable=io.StringIO) as err:
            code = tzmutil.main()
        return code, out.getvalue() + err.getvalue()

    def listed_id(self):
        code, text = self.cli('delete')
        self.assertEqual(code, 0, text)
        self.assertNotIn('/Volumes', text)
        self.confirm.assert_not_called()
        return re.search(r'([0-9a-f]{12})  2026-12-17 18:21:06', text)[1]

    def test_status_same_id_after_reordering(self):
        key = self.listed_id()
        self.cmd.return_value = (0, self.other + '\n' + self.stamp, '')
        with patch('tzmutil.show_time_machine', return_value=False), patch('tzmutil.show_schedule', return_value=0):
            self.assertIn(key + '  2026-12-17 18:21:06', self.cli('status')[1])
        self.dest.return_value = [dict(self.disk, ID='disk-b')]
        self.assertNotEqual(self.listed_id(), key)

    def test_exact_target_and_verification(self):
        key = self.listed_id()
        self.cmd.reset_mock()
        both = (0, self.other + '\n' + self.stamp, '')
        self.cmd.side_effect = [both, both, (0, '', ''), (0, self.other, '')]
        code, text = self.cli('delete', key)
        self.assertEqual(code, 0, text)
        self.assertIn('Deleted 2026-12-17 18:21:06', text)
        self.assertEqual(self.cmd.call_args_list[2][0], ('/usr/bin/sudo', '/usr/bin/tmutil', 'delete',
                                                        '-d', '/Volumes/Backup Disk', '-t', self.stamp))
        self.assertEqual(self.cmd.call_count, 4)

    def test_no_delete_on_bad_or_stale_inventory(self):
        key = self.listed_id()
        for value in [self.other, 'bad', '2026-02-30-012345', self.stamp + '\n' + self.stamp]:
            self.cmd.return_value = (0, value, '')
            self.assertEqual(self.cli('delete', key)[0], 1)
        self.confirm.assert_not_called()
        self.assertFalse(any('delete' in args for args, _ in self.cmd.call_args_list))

    def test_cancel_or_mount_change(self):
        key = self.listed_id()
        self.confirm.return_value = ''
        self.assertIn('Cancelled', self.cli('delete', key)[1])
        self.confirm.return_value = 'yes'
        self.dest.side_effect = [[self.disk], [dict(self.disk, ID='different')]]
        self.assertEqual(self.cli('delete', key)[0], 1)
        self.assertFalse(any('delete' in args for args, _ in self.cmd.call_args_list))

    def test_failed_deletion_or_verification(self):
        key = self.listed_id()
        ok = (0, self.stamp, '')
        for results in [[(1, '', 'permission denied')], [(0, '', ''), ok],
                        [(0, '', ''), (1, '', 'offline')]]:
            self.cmd.side_effect = [ok, ok] + results
            code, text = self.cli('delete', key)
            self.assertEqual(code, 1)
            self.assertNotIn('Deleted ', text)

    network = dict(Name='TimeMachine', Kind='Network', ID='8EDE5C7D-70A4-44E8-94CE-4EFDD697C7E7')
    snapshot = '/Volumes/.timemachine/0839FC6D-84AC-4DC7-8BE0-0365FB00C908/2026-12-19-214227.backup'
    mounts = ('//user@nas/TimeMachine on /Volumes/TimeMachine (smbfs, nobrowse)\n'
              '/dev/disk5s1 on /Volumes/Backups of rocco2 2 (apfs, local, journaled, nobrowse)\n'
              'com.apple.TimeMachine.2026-12-19-214227.backup@/dev/disk5s1 on ' + snapshot +
              ' (apfs, local, read-only, journaled, nobrowse)')

    def test_network_snapshot_without_destination_mountpoint(self):
        self.dest.return_value = [self.network]
        stamp = '2026-12-19-214227'
        self.cmd.side_effect = [(0, stamp, ''), (0, self.snapshot + '/' + stamp + '.backup', ''),
                                (0, self.mounts, ''), (0, stamp, ''), (0, '', ''), (0, self.other, '')]
        code, text = self.cli('delete', '49a283297f33')
        self.assertEqual(code, 0, text)
        self.assertIn('2026-12-19 21:42:27', text)
        self.assertNotIn('/Volumes', text)
        self.assertEqual(self.cmd.call_args_list[4][0], ('/usr/bin/sudo', '/usr/bin/tmutil', 'delete',
                                                        '-d', '/Volumes/Backups of rocco2 2', '-t', stamp))

    def test_network_unverified_snapshot_never_deletes(self):
        self.dest.return_value = [self.network]
        for paths, mounts in [(self.snapshot + '-other', self.mounts),
                              (self.snapshot, self.mounts.replace('read-only', 'local')),
                              (self.snapshot, self.mounts.replace('/dev/disk5s1 on /Volumes/Backups',
                                                                  '/dev/disk9s1 on /Volumes/Backups')),
                              (self.snapshot, self.mounts + '\n' + self.mounts)]:
            self.cmd.side_effect = [(0, '2026-12-19-214227', ''), (0, paths, ''), (0, mounts, '')]
            self.assertEqual(self.cli('delete', '49a283297f33')[0], 1)
        self.assertFalse(any('delete' in args for args, _ in self.cmd.call_args_list))
