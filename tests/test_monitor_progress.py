import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import tzmutil


class MonitorProgressTests(unittest.TestCase):
    def test_rates_use_actual_elapsed_time(self):
        metrics = tzmutil.MonitorProgress()
        mib = 1024 ** 2
        with patch('tzmutil.time.monotonic', side_effect=[10, 15, 23, 28]):
            self.assertIn('Waiting', metrics.rates('A', 100 * mib)[0])
            self.assertEqual(metrics.rates('A', 110 * mib), ('2.0 MiB/s', '2.0 MiB/s'))
            self.assertEqual(metrics.rates('A', 142 * mib), ('4.0 MiB/s', '3.2 MiB/s'))
            self.assertEqual(metrics.rates('A', 142 * mib)[0], '0.0 B/s')

    def test_discontinuities(self):
        metrics = tzmutil.MonitorProgress()
        with patch('tzmutil.time.monotonic', side_effect=range(10)):
            metrics.rates('A', 100)
            for session, count in [('A', 50), ('B', 100)]:
                self.assertIn('Waiting', metrics.rates(session, count)[1])
            self.assertEqual(metrics.rates('B', None), ('Unavailable', 'Unavailable'))
            self.assertIn('Waiting', metrics.rates('B', 200)[0])
            metrics.reset()
            self.assertIn('Waiting', metrics.rates('B', 300)[1])

    def test_active_job_with_string_counters(self):
        result = SimpleNamespace(stdout='''{"Running":"1","BackupPhase":"Copying","Percent":"0.25",
            "Progress":{"bytes":"1073741824","totalBytes":4294967296,"files":1234,
            "totalFiles":"4567","TimeRemaining":"3088.25"}}''')
        with patch('tzmutil.command', return_value=(0, '{}', '')), \
                patch('tzmutil.subprocess.run', return_value=result), redirect_stdout(io.StringIO()) as out:
            self.assertTrue(tzmutil.show_job(tzmutil.MonitorProgress()))
        for label in ('progress: 25.0%', '1.0 GiB / 4.0 GiB', '1,234 / 4,567', '00:51:28', 'speed:', 'average:'):
            self.assertIn(label, out.getvalue())

    def test_unavailable_data(self):
        for progress in [{}, {'files': -1, 'bytes': 'bad', 'TimeRemaining': -1},
                         {'files': False, 'bytes': -1, 'TimeRemaining': 'nan'}]:
            with redirect_stdout(io.StringIO()) as out:
                tzmutil.MonitorProgress().display({}, progress)
            self.assertEqual(out.getvalue().count('Unavailable'), 5)

    def test_monitor_colors_are_optional(self):
        for env, colored in [({'TERM': 'xterm'}, True), ({'TERM': 'dumb'}, False),
                             ({'TERM': 'xterm', 'NO_COLOR': '1'}, False)]:
            with patch.dict('os.environ', env, clear=True), redirect_stdout(io.StringIO()) as out, \
                    patch.object(out, 'isatty', return_value=True):
                tzmutil.MonitorProgress().display({}, {'bytes': 123, 'files': 2, 'TimeRemaining': 55})
            self.assertEqual('\033[' in out.getvalue(), colored)
