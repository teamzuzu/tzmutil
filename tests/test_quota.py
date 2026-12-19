import io
import plistlib
import unittest
from unittest.mock import call, patch

import tzmutil


def info(*destinations):
    return 0, plistlib.dumps({'Destinations': destinations}).decode(), ''


class QuotaTests(unittest.TestCase):
    dest = dict(Name='Time Machine', ID='ABC', QuotaGB=302)
    read = call('tmutil', 'destinationinfo', '-X')
    success = (0, '', '')

    def invoke(self, args, results, answers=()):
        with patch('sys.argv', ['tzmutil', 'quota', *args]), \
                patch('tzmutil.command', side_effect=results) as command, \
                patch('os.geteuid', return_value=501), patch('sys.stdin.isatty', return_value=False), \
                patch('builtins.input', side_effect=answers) as prompt, \
                patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch('sys.stderr', new_callable=io.StringIO) as err:
            code = tzmutil.main()
        self.assertEqual(prompt.call_count, len(answers))
        return code, out.getvalue() + err.getvalue(), command.call_args_list

    def test_increase(self):
        code, output, calls = self.invoke(['500'], [
            info(self.dest), self.success, info(dict(self.dest, QuotaGB=500))])
        self.assertEqual(code, 0, output)
        self.assertIn('500 GB', output)
        self.assertEqual(calls, [self.read, call('/usr/bin/sudo', '-n', '/usr/bin/tmutil',
                                                'setquota', 'ABC', '500'), self.read])

    def test_confirm_reduction_by_id(self):
        other = dict(self.dest, ID='XYZ')
        code, output, calls = self.invoke(['200', '--destination', 'abc'], [
            info(other, self.dest), self.success, info(dict(self.dest, QuotaGB=200), other)], ['y'])
        self.assertEqual(code, 0, output)
        self.assertIn('302 GB to 200 GB', output)
        self.assertEqual(calls[1][0][-2:], ('ABC', '200'))

    def test_no_write(self):
        for args, result, answers, expected in [
                (['302'], info(self.dest), [], 0),
                (['200'], info(self.dest), [''], 1),
                (['500'], info(dict(ID='ABC')), [EOFError()], 1),
                (['500'], info(), [], 1),
                (['500'], info(self.dest, dict(ID='XYZ')), [], 1),
                (['500', '--destination', 'XYZ'], info(self.dest), [], 1)]:
            code, output, calls = self.invoke(args, [result], answers)
            self.assertEqual(code, expected, output)
            self.assertEqual(calls, [self.read])

    def test_failed_change_or_verification(self):
        for results, diagnostic in [
                ([(1, '', 'denied')], 'denied'),
                ([self.success, info(self.dest)], '302 GB'),
                ([self.success, info(dict(ID='XYZ', QuotaGB=500))], 'Could not verify'),
                ([self.success, (1, '', 'offline')], 'offline')]:
            code, output, _ = self.invoke(['500'], [info(self.dest), *results])
            self.assertEqual(code, 1)
            self.assertIn(diagnostic, output)
            self.assertNotIn('quota set', output)

    def test_invalid_size(self):
        for size in ('0', '-1', '1.5'):
            with self.assertRaises(SystemExit) as error:
                self.invoke([size], [])
            self.assertEqual(error.exception.code, 2)
