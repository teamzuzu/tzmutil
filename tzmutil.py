#!/usr/bin/env python3
"""Time Machine reporting and exclusion management."""
import argparse
import hashlib
import heapq
import errno
import json
import ctypes
import ctypes.util
import os
import plistlib
import re
import select
import subprocess
import tempfile
import termios
import tty
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager, nullcontext
from datetime import datetime
from itertools import cycle
from xml.parsers.expat import ExpatError
from pathlib import Path

PREFERENCES = '/Library/Preferences/com.apple.TimeMachine'


@contextmanager
def waiting(label):
    stream = sys.stderr
    if not sys.stdout.isatty() or not stream.isatty() or os.environ.get('TERM') == 'dumb':
        yield
        return

    done = threading.Event()
    start = time.monotonic()

    def animate():
        if done.wait(0.4):
            return
        try:
            for frame in cycle('|/-\\'):
                seconds = int(time.monotonic() - start)
                print(f'\r  {frame} {label} ({seconds}s)', file=stream, end='', flush=True)
                if done.wait(0.12):
                    break
        finally:
            print('\r\033[2K', file=stream, end='', flush=True)

    worker = threading.Thread(target=animate, daemon=True)
    worker.start()
    try:
        yield
    finally:
        done.set()
        worker.join()


def command(*args):
    labels = {
        'status': 'Checking backup job',
        'startbackup': 'Requesting backup',
        'stopbackup': 'Stopping backup',
        'destinationinfo': 'Reading destinations',
        'listbackups': 'Listing backups',
        'isexcluded': 'Checking exclusions',
    }
    label = labels.get(args[1], 'Waiting for Time Machine') if len(args) > 1 else 'Reading mounted volumes'
    try:
        # Leave the terminal clear for sudo’s password prompt.
        with nullcontext() if args[0] == "/usr/bin/sudo" else waiting(label):
            p = subprocess.run(args, capture_output=True, text=True, check=False)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except OSError as exc:
        return 1, '', str(exc)


def report_command(*args):
    code, out, err = command(*args)
    if out:
        print(out)
    if code:
        print('Unavailable: ' + (err or 'command failed'), file=sys.stderr)
    return code


def manage_exclusion(operation, path, mode):
    target = os.path.abspath(path)
    if operation == 'add':
        try:
            Path(target).stat()
        except (FileNotFoundError, NotADirectoryError):
            print(f'Skipped missing local path: {target}', file=sys.stderr)
            return None
        except OSError as exc:
            print(f'Cannot check local path {target}: {exc.strerror}', file=sys.stderr)
            return 1
    changing = operation != 'check'
    if changing:
        if os.path.ismount(os.path.realpath(target)) != (mode == 'volume'):
            print('Use --volume only for a mounted volume root. Volume roots require --volume.',
                  file=sys.stderr)
            return 1
        flags = {'fixed': ['-p'], 'sticky': [], 'volume': ['-v']}
        runner = ['tmutil']
        if mode != 'sticky' and os.geteuid() != 0:
            runner = ['/usr/bin/sudo']
            if not sys.stdin.isatty():
                runner.append('-n')
            runner.append('/usr/bin/tmutil')
        code, out, err = command(*runner, operation + 'exclusion', *flags[mode], target)
        if code:
            print(f'Cannot {operation} {mode} exclusion for {target}: '
                  + (err or out or 'command failed'), file=sys.stderr)
            if mode != 'sticky':
                print('Fixed paths and volumes require sudo and Full Disk Access.', file=sys.stderr)
            return 1
        if err:
            print(err, file=sys.stderr)

    for delay in (0, 0.5, 1) if changing else (0,):
        if delay:
            time.sleep(delay)
        code, out, err = command('tmutil', 'isexcluded', target)
        match = re.fullmatch(r'\[(Excluded|Included|UNKNOWN)\]\s+(.+)', out)
        unknown = bool(match and match[2] == target and match[1] == 'UNKNOWN')
        if code or err or not unknown:
            break
    if code or not match or match[2] != target or unknown:
        if changing:
            print('The change may have taken effect, but verification failed.', file=sys.stderr)
        print(f'Exclusion status unavailable for {target}: '
              + (err or out or 'no result'), file=sys.stderr)
        if unknown:
            if err:
                print(out, file=sys.stderr)
            try:
                os.stat(target)
            except OSError as exc:
                print(f'Cannot access {target}: {exc.strerror}', file=sys.stderr)
            else:
                print('The path exists, but Time Machine could not determine its status.',
                      file=sys.stderr)
            if changing and mode == 'fixed':
                paths = exclusions()
                if paths is not None:
                    presence = 'listed' if target in paths else 'not listed'
                    print(f'Exact fixed path {presence} in Time Machine preferences. '
                          'Effective status remains unknown.', file=sys.stderr)
        return 1

    state = match[1]
    print(styled(state.lower() + ':', GREEN if state == 'Included' else GREY), styled(target, CYAN))
    if changing and state != ('Excluded' if operation == 'add' else 'Included'):
        print('Effective status differs from the requested result. '
              'Check for other exclusions or inherited rules.', file=sys.stderr)
        return 1
    return 0


def preferences():
    result = subprocess.run(['/usr/bin/defaults', 'export', PREFERENCES, '-'],
                            capture_output=True, check=False)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors='replace').strip()
                         or f'defaults exited with status {result.returncode}')
    data = plistlib.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError('unexpected Time Machine preferences format')
    return data


def exclusions():
    try:
        data = preferences()
        paths = data.get('SkipPaths')
        if not isinstance(paths, list):
            raise ValueError('SkipPaths is not present or is not a list')
        if not all(isinstance(path, str) for path in paths):
            raise ValueError('SkipPaths contains an unexpected value')
        return paths
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError) as exc:
        print(f'Cannot read configured path exclusions: {exc}', file=sys.stderr)
        return None


EXCLUSION_FILE = Path('tzmutil.exclusions')


def validate_exclusion_paths(paths, allow_blank=False):
    for number, path in enumerate(paths, 1):
        if allow_blank and not path:
            continue
        if not os.path.isabs(path) or any(c in path for c in '\r\n\0'):
            raise ValueError(f'line {number} must contain one absolute path: {path!r}')


def read_exclusion_file():
    with EXCLUSION_FILE.open(encoding='utf-8') as stream:
        paths = [line.rstrip('\n') for line in stream]
    validate_exclusion_paths(paths, allow_blank=True)
    return dict.fromkeys(path for path in paths if path)


def export_exclusions():
    paths = exclusions()
    if paths is None:
        return 1
    try:
        validate_exclusion_paths(paths)
        try:
            merged = read_exclusion_file()
        except FileNotFoundError:
            merged = {}
        previous = len(merged)
        merged.update(dict.fromkeys(paths))
        # Replace only after a complete write, preserving any previous export on failure.
        with tempfile.TemporaryDirectory(dir=EXCLUSION_FILE.parent) as folder:
            staged = Path(folder) / EXCLUSION_FILE.name
            with staged.open('w', encoding='utf-8') as stream:
                for path in merged:
                    stream.write(path + '\n')
            staged.replace(EXCLUSION_FILE)
    except (OSError, ValueError) as exc:
        print(f'Cannot export to {EXCLUSION_FILE}: {exc}', file=sys.stderr)
        return 1
    print(f'Added {len(merged) - previous} new paths to {EXCLUSION_FILE}. '
          f'Total fixed path exclusions: {len(merged)}.')
    return 0


def import_exclusions():
    try:
        paths = read_exclusion_file()
    except (OSError, ValueError) as exc:
        print(f'Cannot import from {EXCLUSION_FILE}: {exc}', file=sys.stderr)
        return 1

    return change_fixed_paths('add', paths)


def remove_all_exclusions():
    paths = exclusions()
    if paths is None:
        return 1
    if not paths:
        print('No fixed path exclusions configured.')
        return 0
    try:
        validate_exclusion_paths(paths)
    except ValueError as exc:
        print(f'Invalid configured exclusion: {exc}', file=sys.stderr)
        return 1
    unique = dict.fromkeys(paths)
    for path in unique:
        print(f'  {path}')
    try:
        answer = input(f'Remove all {len(unique)} fixed path exclusions? [y/N] ')
    except (EOFError, KeyboardInterrupt):
        answer = ''
    if answer.strip().lower() not in ('y', 'yes'):
        print('Exclusions unchanged.', file=sys.stderr)
        return 1
    return change_fixed_paths('remove', unique)


def change_fixed_paths(operation, paths):
    verified = failed = skipped = 0
    for path in paths:
        result = manage_exclusion(operation, path, 'fixed')
        if result is None:
            skipped += 1
        elif result:
            failed += 1
        else:
            verified += 1
    print(f'Fixed path changes verified: {verified}. Failed or unverified: {failed}. Skipped: {skipped}.')
    return int(bool(failed))


def show_exclusions(scan_home=None):
    paths = exclusions()
    if paths is None:
        return 1
    print(styled('configured path exclusions:', BLUE), styled(str(len(paths)), PURPLE))
    for path in paths:
        print(f'  {styled(path, GREEN)}')
    if scan_home:
        return scan_sticky(scan_home)
    return 0


def scan_sticky(home):
    root = Path(home).expanduser().absolute()
    if not root.is_dir():
        print(f'Cannot scan home directory: {root}', file=sys.stderr)
        return 1
    errors = []
    count = 0
    attribute = b'com.apple.metadata:com_apple_backup_excludeItem'
    libc = ctypes.CDLL(ctypes.util.find_library('System'), use_errno=True)
    getxattr = libc.getxattr
    getxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
    getxattr.restype = ctypes.c_ssize_t
    missing = {errno.ENOENT, getattr(errno, 'ENOATTR', 93), getattr(errno, 'ENODATA', 61)}
    def check(path):
        nonlocal count
        try:
            encoded = os.fsencode(path)
            length = getxattr(encoded, attribute, None, 0, 0, 1)  # XATTR_NOFOLLOW
            if length < 0:
                raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
            buf = ctypes.create_string_buffer(length)
            actual = getxattr(encoded, attribute, buf, length, 0, 1)
            if actual < 0:
                raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
            if b'com.apple.backupd' in buf.raw[:actual]:
                print('  ' + styled(path, CYAN))
                count += 1
        except OSError as exc:
            if exc.errno not in missing:
                errors.append((path, str(exc)))
    print()
    heading('sticky exclusions')
    field('scan root', root)
    check(root)
    def onerror(exc):
        errors.append((exc.filename or str(root), str(exc)))
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
        for name in dirs + files:
            check(os.path.join(directory, name))
    field('sticky items found', count, GREEN)
    field('scan errors', len(errors), WARNING if errors else GREY)
    for path, error in errors[:20]:
        print(f'  Cannot inspect {path}: {error}', file=sys.stderr)
    if len(errors) > 20:
        print(f'  ... {len(errors) - 20} more errors', file=sys.stderr)
    print('This is a scoped metadata scan, not a complete list of inherited, system, or volume exclusions.')
    return int(bool(errors))


BLUE = '34'
CYAN = '36'
GREEN = '32'
PURPLE = '35'
GREY = '90'
WARNING = '33'
RED = '31'


def styled(text, color):
    if sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb':
        return f"\033[{color}m{text}\033[0m"
    return text


def heading(text):
    print(styled(text.lower(), BLUE))


def field(label, value, color=CYAN):
    print(f'  {label.lower()}: ' + styled(str(value), color))


def backup_row(key, stamp, name):
    print(f'  {styled(key, CYAN)}  {styled(backup_label(stamp), GREEN)}  {styled(name, PURPLE)}')


def backup_label(path):
    name = path.rstrip('/').rsplit('/', 1)[-1]
    match = re.search(r'(\d{4}-\d{2}-\d{2})[-T](\d{2})(\d{2})(\d{2})', name)
    if match:
        return f'{match.group(1)} {match.group(2)}:{match.group(3)}:{match.group(4)}'
    return name or path


def backup_dates(mount=None, attempt_mount=False):
    args = ['tmutil', 'listbackups', '-t']
    if mount:
        args.extend(['-d', mount])
    if attempt_mount:
        args.append('-m')
    code, out, err = command(*args)
    if code or err:
        raise ValueError(err or out or 'tmutil listbackups failed')
    dates = []
    for line in out.splitlines():
        match = re.fullmatch(r'(\d{4}-\d{2}-\d{2})[-T](\d{6})', line.strip())
        if not match:
            raise ValueError(f'Unrecognized backup timestamp: {line!r}')
        stamp = '-'.join(match.groups())
        datetime.strptime(stamp, '%Y-%m-%d-%H%M%S')
        dates.append(stamp)
    if len(set(dates)) != len(dates):
        raise ValueError('Duplicate backup timestamps on this destination')
    return dates


def backup_inventory(destinations, attempt_mount=False):
    rows = {}
    errors = []
    for dest in destinations:
        try:
            if not isinstance(dest, dict) or not all(
                    isinstance(dest.get(k), str) and dest[k].strip() for k in ('Name', 'ID')):
                raise ValueError('Missing destination name or ID')
            mount = dest.get('MountPoint')
            if mount and (not isinstance(mount, str) or not os.path.isabs(mount)):
                raise ValueError('Invalid destination mount point')
            if not mount and len(destinations) > 1:
                raise ValueError(f"{dest['Name']} is not mounted")
            dates = backup_dates(mount, attempt_mount and not mount)
            for stamp in dates:
                identity = dest['ID'].lower() + '/' + stamp
                key = hashlib.sha256(identity.encode()).hexdigest()[:12]
                if key in rows:
                    raise ValueError('Ambiguous backup ID')
                rows[key] = (dest, stamp)
        except ValueError as exc:
            errors.append(str(exc))
    return rows, errors


def show_backups(destinations):
    if destinations is None:
        print('  ' + styled('Unavailable', WARNING) + ': cannot identify backup destinations.')
        return 1
    rows, errors = backup_inventory(destinations)
    if rows:
        if not errors:
            print('  ' + styled(str(len(rows)), PURPLE) + ' completed backup(s)')
        heading('  ID            BACKUP DATE          DESTINATION')
        for key, (dest, stamp) in rows.items():
            backup_row(key, stamp, dest['Name'])
    elif not errors:
        print('  ' + styled('No completed backups found.', GREY))
    for error in errors:
        print('  ' + styled('Unavailable', WARNING) + ': ' + error)
    return int(bool(errors))


def snapshot_volume(stamp, paths, mounts):
    """Map a listed Time Machine snapshot to its writable APFS backing volume."""
    devices = []
    volumes = {}
    snapshot = f'com.apple.TimeMachine.{stamp}.backup@'
    for line in mounts.splitlines():
        match = re.fullmatch(r'(\S+) on (/.+) \(apfs, (.+)\)', line)
        if not match:
            continue
        source, mount, flags = match.groups()
        readonly = 'read-only' in flags.split(', ')
        if source.startswith(snapshot) and readonly:
            device = source[len(snapshot):]
            if any(path == mount or path.startswith(mount + '/') for path in paths):
                devices.append(device)
        elif not readonly and re.fullmatch(r'/dev/disk[0-9]+s[0-9]+', source):
            volumes.setdefault(source, []).append(mount)
    if len(devices) != 1 or len(volumes.get(devices[0], [])) != 1:
        raise ValueError('Cannot uniquely match the selected snapshot to a mounted APFS backup volume.')
    return volumes[devices[0]][0]


def network_backup_volume(stamp):
    code, out, err = command('tmutil', 'listbackups', '-m')
    if code or err:
        raise ValueError(err or out or 'Cannot list mounted backups')
    paths = [path.rstrip('/') for path in out.splitlines()]
    if not paths or not all(os.path.isabs(path) for path in paths):
        raise ValueError('Cannot verify mounted backup paths from tmutil')
    code, mounts, err = command('/sbin/mount')
    if code or err:
        raise ValueError(err or 'Cannot read the system mount table')
    return snapshot_volume(stamp, paths, mounts)


def delete_backup(key):
    if key is None:
        heading('COMPLETED BACKUPS')
        return show_backups(read_destinations())
    if not re.fullmatch('[0-9a-f]{12}', key):
        print('Use a full backup ID from status or delete.', file=sys.stderr)
        return 2
    try:
        destinations = read_destinations()
        if not destinations:
            raise ValueError('No destination available')
        rows, errors = backup_inventory(destinations, attempt_mount=True)
        if errors:
            raise ValueError(' / '.join(errors))
        if key not in rows:
            raise ValueError('Backup ID not found. Run delete to refresh the list.')
        dest, stamp = rows[key]
        backup_row(key, stamp, dest['Name'])
        try:
            answer = input(styled('Permanently delete this backup?', RED) + ' [y/N] ')
        except (EOFError, KeyboardInterrupt):
            print('\nCancelled.', file=sys.stderr)
            return 1
        if answer.strip().lower() not in ('y', 'yes'):
            print('Cancelled.')
            return 0

        # Re-resolve the destination after the prompt and never use an unscoped delete.
        current = read_destinations() or []
        matches = [d for d in current
                   if isinstance(d, dict) and d.get('ID') == dest['ID']]
        if len(matches) != 1:
            raise ValueError('Cannot verify the original backup destination.')
        mount = matches[0].get('MountPoint')
        if not mount and len(current) == 1 and matches[0].get('Kind') == 'Network':
            mount = network_backup_volume(stamp)
        if not isinstance(mount, str) or not os.path.isabs(mount) or not os.path.ismount(mount):
            raise ValueError('Cannot verify the mounted destination. Mount the backup disk and retry.')
        if stamp not in backup_dates(mount):
            raise ValueError('Selected backup is no longer present on this destination')
        args = ['/usr/bin/tmutil', 'delete', '-d', mount, '-t', stamp]
        if os.geteuid() != 0:
            args = ['/usr/bin/sudo'] + ([] if sys.stdin.isatty() else ['-n']) + args
        code, out, err = command(*args)
        if code:
            raise ValueError(err or out or 'tmutil delete failed')
        try:
            if stamp in backup_dates(mount):
                raise ValueError('backup still listed')
        except ValueError as exc:
            raise ValueError(f'Deletion could not be verified: {exc}') from exc
        print(f"Deleted {backup_label(stamp)} from {dest['Name']}.")
        return 0
    except ValueError as exc:
        print(f'Backup deletion: {exc}', file=sys.stderr)
        return 1


def counter(value):
    """plutil may return OpenStep counters as strings."""
    text = str(value)
    if re.fullmatch(r'[0-9]{1,20}', text):
        return int(text)
    return None


def remaining_time(value):
    try:
        if isinstance(value, bool) or float(value) < 0:
            return 'Unavailable'
        seconds = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return 'Unavailable'
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}'


class MonitorProgress:
    def __init__(self):
        self.reset()

    def reset(self):
        self.session = self.first = self.previous = None

    def rates(self, session, count):
        if count is None:
            self.reset()
            return 'Unavailable', 'Unavailable'
        now = time.monotonic()
        sample = (now, count)
        if (session != self.session or self.previous is None
                or count < self.previous[1] or now <= self.previous[0]):
            self.session = session
            self.first = self.previous = sample
            return 'Waiting for next update', 'Waiting for next update'

        def rate(baseline):
            elapsed = now - baseline[0]
            return human_size((count - baseline[1]) / elapsed / 1024) + '/s'

        result = rate(self.previous), rate(self.first)
        self.previous = sample
        return result

    def display(self, data, progress):
        copied = counter(progress.get('bytes'))
        files = counter(progress.get('files'))
        session = (data.get('DestinationID'), data.get('BackupPhase'), data.get('BackupID'))
        speed, average = self.rates(session, copied)

        def counts(value, total, formatter):
            current = formatter(value) if value is not None else 'Unavailable'
            target = counter(total)
            return current if target is None else f'{current} / {formatter(target)}'

        def metric(label, value, color):
            if value.startswith(('Unavailable', 'Waiting')):
                color = WARNING
            field(label, value, color)

        print()
        metric('Data', counts(copied, progress.get('totalBytes'), lambda n: human_size(n / 1024)), CYAN)
        metric('Files', counts(files, progress.get('totalFiles'), lambda n: f'{n:,}'), CYAN)
        metric('Speed', speed, GREEN)
        metric('Average', average, GREEN)
        metric('Remaining', remaining_time(progress.get('TimeRemaining')), PURPLE)


def show_job(metrics=None):
    """Display the job and return whether it is running, or None if unavailable."""
    code, out, err = command('tmutil', 'status')
    if code:
        print('  ' + styled('Unavailable', WARNING) + ': ' + (err or out or 'command failed'))
        return None
    # tmutil returns an OpenStep property list, preceded by a descriptive line.
    start = out.find('{')
    try:
        if start < 0:
            raise ValueError('missing status dictionary')
        result = subprocess.run(['plutil', '-convert', 'json', '-o', '-', '-'],
                                input=out[start:], capture_output=True, text=True, check=True)
        data = json.loads(result.stdout)
        running = str(data['Running']).lower()
        if running not in ('0', '1', 'false', 'true'):
            raise ValueError('unrecognized running state')
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError) as exc:
        print('  ' + styled('Unavailable', WARNING) + f': could not interpret tmutil status ({exc})')
        if out:
            print('  Raw status:\n' + '\n'.join('    ' + line for line in out.splitlines()))
        return None
    active = running in ('1', 'true')
    field('job', 'Running' if active else 'Idle', GREEN if active else GREY)
    if active:
        if data.get('BackupPhase'):
            phase = str(data['BackupPhase'])
            field('phase', phase)
        progress = data.get('Progress')
        if not isinstance(progress, dict):
            progress = {}
        for value in (data.get('Percent'), progress.get('Percent')):
            try:
                percent = float(value) * 100
            except (ValueError, TypeError, OverflowError):
                continue
            if not isinstance(value, bool) and 0 <= percent <= 100:
                value = f'{percent:.1f}%'
                field('progress', value, GREEN)
                break
        if metrics is not None:
            metrics.display(data, progress)
    return active


def read_destinations():
    code, out, err = command('tmutil', 'destinationinfo', '-X')
    if code:
        print('  Unavailable: ' + (err or out or 'tmutil destinationinfo failed'))
        return None
    try:
        data = plistlib.loads(out.encode())
        destinations = data['Destinations']
        if not isinstance(destinations, list):
            raise ValueError('expected a destination list')
    except (ValueError, KeyError, TypeError, plistlib.InvalidFileException, ExpatError) as exc:
        print(f'  Unavailable: could not interpret tmutil destinationinfo ({exc})')
        return None

    return destinations


def quota_destination(destination_id):
    destinations = read_destinations()
    if destinations is None:
        return None
    if not destinations:
        print('No Time Machine destinations configured.', file=sys.stderr)
        return None
    if destination_id is None and len(destinations) > 1:
        print('Choose a destination with --destination ID. See status for IDs.', file=sys.stderr)
        return None
    matches = []
    for dest in destinations:
        if not isinstance(dest, dict):
            continue
        identifier = dest.get('ID')
        if not isinstance(identifier, str) or not identifier.strip():
            continue
        if destination_id is None or identifier.lower() == destination_id.lower():
            matches.append(dest)
    if len(matches) != 1:
        print('Cannot identify a unique destination. Check the ID in status.', file=sys.stderr)
        return None
    return matches[0]


def set_quota(gb, destination_id):
    dest = quota_destination(destination_id)
    if dest is None:
        return 1
    identifier = dest['ID']
    label = f"{dest.get('Name') or 'Destination'} ({identifier})"
    current = dest.get('QuotaGB')
    known = type(current) is int and current > 0
    if known and current == gb:
        print(f'{label} already has a quota of {gb} GB.')
        return 0
    if not known or gb < current:
        previous = f'{current} GB' if known else 'unknown'
        print(f'{label} quota change from {previous} to {gb} GB.')
        try:
            confirmed = input('Apply this quota? [y/N] ').strip().lower() in ('y', 'yes')
        except (EOFError, KeyboardInterrupt):
            confirmed = False
        if not confirmed:
            print('Quota unchanged.', file=sys.stderr)
            return 1

    args = ['/usr/bin/tmutil', 'setquota', identifier, str(gb)]
    if os.geteuid() != 0:
        args = ['/usr/bin/sudo'] + ([] if sys.stdin.isatty() else ['-n']) + args
    code, out, err = command(*args)
    if code:
        print(f'Cannot set quota for {label}: ' + (err or out or 'command failed'), file=sys.stderr)
        return 1
    if err:
        print(err, file=sys.stderr)
    updated = quota_destination(identifier)
    actual = updated.get('QuotaGB') if updated else None
    if type(actual) is not int or actual != gb:
        reported = f'{actual} GB' if type(actual) is int and actual > 0 else 'unavailable'
        print(f'Could not verify the requested {gb} GB quota for {label}. '
              f'Reported quota: {reported}. Check status before retrying.', file=sys.stderr)
        return 1
    print(f'{label} quota set to {gb} GB. Takes effect on the next backup to this destination.')
    return 0


def show_destinations(destinations):
    if destinations is None:
        return 1
    code = 0
    if not destinations:
        print('  No destinations configured.')
    for index, dest in enumerate(destinations):
        if index:
            print()
        if not isinstance(dest, dict) or not all(
                isinstance(dest.get(key), str) and dest[key].strip() for key in ('Name', 'Kind')):
            print('  Unavailable: invalid destination name or kind')
            code = 1
            continue
        field('name', dest['Name'], GREEN)
        field('kind', dest['Kind'], PURPLE)
        if dest['Kind'] == 'Network' and 'URL' in dest and not isinstance(dest['URL'], str):
            print('  url: Unavailable (invalid network URL)')
            code = 1
        elif dest['Kind'] == 'Network' and dest.get('URL'):
            url = re.sub(r'^(\w+://)[^/]*@', r'\1', dest['URL'])
            field('url', url)
        if dest.get('ID'):
            field('id', dest['ID'])
        quota = dest.get('QuotaGB')
        if 'QuotaGB' not in dest:
            field('quota', 'Not reported', GREY)
        elif type(quota) is int and quota > 0:
            field('quota', f'{quota} GB', GREEN)
        else:
            print(f'  quota: Unavailable (unexpected QuotaGB value {quota!r})')
            code = 1
    return code


def show_time_machine(metrics=None):
    if metrics is None:
        heading('time machine')
    else:
        stamp = time.strftime('%Y-%m-%d %H:%M:%S %Z')
        print(styled('time machine', BLUE) + ' - ' + styled(stamp, PURPLE))
        print()
    return show_job(metrics)


def monitor_key(seconds):
    """Read single keys while retaining Ctrl+C and restore the terminal on exit."""
    fd = sys.stdin.fileno()
    original = termios.tcgetattr(fd)
    deadline = time.monotonic() + seconds
    try:
        tty.setcbreak(fd)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                return None
            key = os.read(fd, 1).lower()
            if not key or key == b'x':
                return 'x'
            if key in (b'b', b'k'):
                return key.decode('ascii')
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, original)


def monitor():
    interactive = sys.stdout.isatty() and os.environ.get('TERM') != 'dumb'
    keyboard = sys.stdout.isatty() and sys.stdin.isatty()
    metrics = MonitorProgress()
    active = None
    notice = ''
    try:
        while True:
            started = time.monotonic()
            if interactive:
                print('\033[H\033[2J', end='')
            active = show_time_machine(metrics)
            if not active:
                metrics.reset()
            if notice:
                print('  ' + styled(notice, WARNING))
                notice = ''
            if keyboard:
                print()
                print(styled('x', CYAN) + ' exit ' + styled('b', GREEN) + ' start a backup '
                      + styled('k', RED) + ' kill backup job')
            sys.stdout.flush()
            delay = max(0, 5 - (time.monotonic() - started))
            if not keyboard:
                time.sleep(delay)
                continue
            key = monitor_key(delay)
            if key == 'x':
                return 0
            if key == 'b':
                if active:
                    notice = 'A backup is already running.'
                    continue
                code, out, err = command('tmutil', 'startbackup')
                notice = ('Cannot start backup: ' + (err or out or 'command failed')
                          if code else 'Backup requested.')
            elif key == 'k':
                if active is not True:
                    notice = 'No confirmed running backup to stop.'
                    continue
                code, out, err = command('tmutil', 'stopbackup')
                notice = ('Cannot stop backup: ' + (err or out or 'command failed')
                          if code else 'Backup cancellation requested.')
    except KeyboardInterrupt:
        print()
        return int(active is None)


SCHEDULE_LABEL = 'com.teamzuzu.tzmutil.daily'
SCHEDULE_FILE = Path('/Library/LaunchDaemons') / (SCHEDULE_LABEL + '.plist')
SCHEDULE_TARGET = 'system/' + SCHEDULE_LABEL
SCHEDULE_ERRORS = (OSError, ValueError, plistlib.InvalidFileException, ExpatError)


def native_schedule():
    prefs = preferences()
    enabled = prefs.get('AutoBackup')
    interval = prefs.get('AutoBackupInterval')
    if enabled not in (0, 1):
        raise ValueError('missing or invalid AutoBackup preference')
    if interval is not None and (type(interval) is not int or interval <= 0):
        raise ValueError('invalid AutoBackupInterval preference')
    return bool(enabled), interval


def daily_job(clock, original):
    hour, minute = map(int, clock.split(':'))
    enabled, interval = original
    return {
        'Label': SCHEDULE_LABEL,
        'ProgramArguments': ['/usr/bin/tmutil', 'startbackup', '--auto', '--rotation'],
        'StartCalendarInterval': {'Hour': hour, 'Minute': minute},
        'EnvironmentVariables': {
            'TZMUTIL_PREVIOUS_AUTO': str(int(enabled)),
            'TZMUTIL_PREVIOUS_INTERVAL': str(interval or 0),
        },
    }


def read_job():
    try:
        data = SCHEDULE_FILE.read_bytes()
    except FileNotFoundError:
        return None
    job = plistlib.loads(data)
    try:
        calendar = job['StartCalendarInterval']
        clock = f"{calendar['Hour']:02d}:{calendar['Minute']:02d}"
        saved = job['EnvironmentVariables']
        original = (bool(int(saved['TZMUTIL_PREVIOUS_AUTO'])), int(saved['TZMUTIL_PREVIOUS_INTERVAL']) or None)
        if not valid_clock(clock) or job != daily_job(clock, original):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'Unrecognized schedule file: {SCHEDULE_FILE}') from None
    return clock, original


def valid_clock(value):
    return re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value)


def schedule_command(*args):
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode:
        raise OSError(result.stderr.strip() or result.stdout.strip() or f'{args[1]} failed')


def job_loaded():
    result = subprocess.run(['/bin/launchctl', 'print', SCHEDULE_TARGET],
                            capture_output=True, text=True, check=False)
    if not result.returncode:
        return True
    if 'Could not find service' in result.stderr:
        return False
    raise OSError(result.stderr.strip() or 'Cannot query launchd')


def show_schedule():
    try:
        enabled, interval = native_schedule()
        job = read_job()
        if job:
            if not job_loaded():
                raise ValueError(f'daily job at {job[0]} is not loaded')
            field('schedule', f'Daily at {job[0]} (local time)', PURPLE)
            field('scheduler', 'tzmutil', GREEN)
            if enabled:
                print('  Warning: macOS automatic backups are also enabled.')
                return 1
        else:
            frequency = {3600: 'Hourly', 86400: 'Daily', 604800: 'Weekly'}
            if not enabled:
                label = 'Manual'
            elif interval is None:
                label = 'Automatic (frequency unavailable)'
            else:
                label = frequency.get(interval, f'Every {interval} seconds')
            field('schedule', label, PURPLE if enabled else GREY)
            field('scheduler', 'macOS')
            return int(enabled and interval is None)
        return 0
    except SCHEDULE_ERRORS as exc:
        print(f'  schedule: Unavailable ({exc})')
        return 1


def install_job(job):
    # Write in the destination directory so launchd never sees a partial plist.
    with tempfile.NamedTemporaryFile(dir=SCHEDULE_FILE.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            plistlib.dump(daily_job(*job), tmp)
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            os.replace(name, SCHEDULE_FILE)
        finally:
            name.unlink(missing_ok=True)
    schedule_command('/bin/launchctl', 'bootstrap', 'system', str(SCHEDULE_FILE))
    if not job_loaded():
        raise OSError('launchd did not load the daily backup job')


def set_native(enabled):
    schedule_command('/usr/bin/tmutil', 'enable' if enabled else 'disable')
    if native_schedule()[0] != enabled:
        raise OSError('macOS did not confirm the automatic backup setting')


def change_schedule(value):
    old = read_job()
    if not old and value == 'disable':
        return
    current = native_schedule()
    loaded = job_loaded()
    if loaded and not old:
        raise ValueError('A launchd job already uses the tzmutil label without a matching file')
    original = old[1] if old else current
    if value == 'disable':
        # Keep the daily job until native scheduling has been restored.
        if current[0] != original[0]:
            set_native(original[0])
        if original[0] and original[1] and native_schedule()[1] != original[1]:
            raise ValueError(f'Check the original {original[1]}-second frequency in Time Machine settings '
                             'before retrying schedule disable')
        if loaded:
            schedule_command('/bin/launchctl', 'bootout', SCHEDULE_TARGET)
        SCHEDULE_FILE.unlink()
        return

    if loaded:
        schedule_command('/bin/launchctl', 'bootout', SCHEDULE_TARGET)
    try:
        install_job((value, original))
        if current[0]:
            set_native(False)
    except SCHEDULE_ERRORS as exc:
        try:
            if current[0] and not native_schedule()[0]:
                set_native(True)
            if job_loaded():
                schedule_command('/bin/launchctl', 'bootout', SCHEDULE_TARGET)
            if old:
                install_job(old)
            else:
                SCHEDULE_FILE.unlink(missing_ok=True)
        except SCHEDULE_ERRORS as rollback:
            raise OSError(f'{exc}. Could not restore previous schedule: {rollback}') from exc
        raise


def schedule(value):
    if value is None:
        return show_schedule()
    if value != 'disable' and not valid_clock(value):
        print('Use a 24-hour local time (HH:MM) or disable.', file=sys.stderr)
        return 2
    try:
        if os.geteuid() != 0:
            args = ['/usr/bin/sudo']
            if not sys.stdin.isatty():
                args.append('-n')
            args.extend(['/usr/bin/python3', '-I', '-S', os.path.abspath(__file__), 'schedule', value])
            return subprocess.run(args, check=False).returncode
        change_schedule(value)
        return show_schedule()
    except SCHEDULE_ERRORS as exc:
        print(f'Cannot change backup schedule: {exc}', file=sys.stderr)
        return 1


def status():
    heading('DESTINATIONS')
    destinations = read_destinations()
    code = show_destinations(destinations)
    print()
    code |= int(show_time_machine() is None)
    code |= show_schedule()
    print()
    heading('COMPLETED BACKUPS')
    code |= show_backups(destinations)
    return int(bool(code))


def human_size(kib):
    value = float(kib) * 1024
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'):
        if value < 1024 or unit == 'PiB':
            return f'{value:.1f} {unit}'
        value /= 1024


def included_paths(paths):
    included = set()
    missing = set()
    for start in range(0, len(paths), 64):
        batch = paths[start:start + 64]
        code, out, err = command('/usr/bin/tmutil', 'isexcluded', *batch)
        if code:
            print('Cannot check exclusions: ' + (err or out or 'command failed'), file=sys.stderr)
            missing.update(batch)
            continue
        remaining = set(batch)
        for line in out.splitlines():
            match = re.fullmatch(r'\[(Excluded|Included)\]\s+(.+)', line)
            if match and match[2] in remaining:
                remaining.remove(match[2])
                if match[1] == 'Included':
                    included.add(match[2])
        if remaining:
            print(f'Cannot determine exclusion status for {len(remaining)} items, '
                  f'including {min(remaining)}', file=sys.stderr)
            missing.update(remaining)
    return included, missing


def scan_home(home, top, candidates):
    files, directories, known = [], [], {}
    errors = unchecked = 0
    # Skip configured paths before even querying individual entries. If the
    # preferences are unavailable, tmutil still checks every directory.
    fixed = set(exclusions() or ())
    if any(str(parent) in fixed for parent in (Path(home), *Path(home).parents)):
        return [], [], {}, 0

    def record(heap, size, path):
        if len(heap) < top:
            heapq.heappush(heap, (size, path))
        elif size > heap[0][0]:
            heapq.heapreplace(heap, (size, path))
        if path in candidates:
            known[path] = size

    def failed(exc):
        nonlocal errors
        errors += 1
        if errors <= 5:
            print(f'Cannot measure: {exc}', file=sys.stderr)

    pending = deque([home])
    totals = {}
    incomplete = set()
    file_batch = []

    def flush_files():
        nonlocal unchecked
        included, missing = included_paths([path for _, path in file_batch])
        unchecked += len(missing)
        for size, path in file_batch:
            if path in included:
                record(files, size, path)
        file_batch.clear()

    with waiting('Scanning home directory'):
        # Batch siblings across different parents. Only open confirmed directories.
        while pending:
            batch = [pending.popleft() for _ in range(min(64, len(pending)))]
            allowed, missing = included_paths(batch)
            unchecked += len(missing)
            if missing:
                # An unknown subtree makes its parent's total unreliable.
                incomplete.update(os.path.dirname(p) for p in missing)
            for folder in batch:
                if folder not in allowed:
                    continue
                totals[folder] = 0
                try:
                    with os.scandir(folder) as entries:
                        for entry in entries:
                            if entry.path in fixed:
                                continue
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    pending.append(entry.path)
                                elif entry.is_file(follow_symlinks=False):
                                    size = entry.stat(follow_symlinks=False).st_blocks * 512
                                    totals[folder] += size
                                    if len(files) < top or size > files[0][0] or entry.path in candidates:
                                        file_batch.append((size, entry.path))
                                        if len(file_batch) == 64:
                                            flush_files()
                            except OSError as exc:
                                failed(exc)
                                incomplete.add(folder)
                except OSError as exc:
                    failed(exc)
                    incomplete.add(folder)
        flush_files()

    # Parents were inserted first, so roll complete totals up in reverse order.
    for folder in reversed(list(totals)):
        if folder == home:
            continue
        parent = os.path.dirname(folder)
        if folder in incomplete:
            incomplete.add(parent)
        else:
            totals[parent] += totals[folder]
            record(directories, totals[folder], folder)
    if unchecked:
        print(f'Incomplete rankings: status unavailable for {unchecked} items.', file=sys.stderr)
    if errors:
        print(f'Incomplete scan ({errors} errors). Overall rankings unavailable. '
              'Showing accessible items only, omitting incomplete directories.', file=sys.stderr)
    return sorted(files, reverse=True), sorted(directories, reverse=True), known, errors + unchecked


def recommendations(home, top=10):
    home = os.path.abspath(os.path.expanduser(home))
    if os.geteuid() != 0:
        # Resolve the caller's home before sudo changes HOME. Keep authentication
        # on the terminal and isolate Python from user site packages and PYTHONPATH.
        args = ['/usr/bin/sudo']
        if not sys.stdin.isatty():
            args.append('-n')
        args.extend(['/usr/bin/python3', '-I', '-S', os.path.abspath(__file__),
                     'recommend', '--home', home, '--top', str(top)])
        try:
            return subprocess.run(args, check=False).returncode
        except OSError as exc:
            print(f'Cannot start administrator scan: {exc}', file=sys.stderr)
            return 1
    if not os.path.isdir(home):
        print(f'Home directory is not accessible: {home}', file=sys.stderr)
        return 1
    candidates = [
        ('Library/Caches', 'Regenerable application caches'),
        ('.cache', 'Regenerable application caches'),
        ('Library/Developer/Xcode/DerivedData', 'Regenerable Xcode build products'),
        ('Library/Developer/Xcode/Archives', 'Xcode archives; keep if needed for release debugging'),
        ('Library/Developer/CoreSimulator/Caches', 'Regenerable simulator caches'),
        ('Library/Logs', 'Application logs; keep if needed for diagnostics'),
        ('.Trash', 'Files in Trash; check before excluding'),
    ]
    reasons = {os.path.join(home, name): reason for name, reason in candidates}
    print('Scanning ' + styled(home, PURPLE) + '. No exclusions will be changed.', flush=True)
    files, directories, known, errors = scan_home(home, top, reasons)
    print('Only included items are shown. Directory sizes omit skipped folders.')
    print('Sizes can overlap. Review large items before excluding them.')
    def ranked_item(path, size):
        amount = styled(human_size(size / 1024).rjust(11), GREEN)
        print('  ' + amount + '  ' + styled(os.path.relpath(path, home), CYAN))

    for label, items in [('DIRECTORIES', directories), ('FILES', files)]:
        heading('LARGEST ' + label + (' (PARTIAL SCAN)' if errors else ''))
        if not items:
            print('  No results available.' if errors else '  None found.')
        for size, path in items:
            ranked_item(path, size)

    heading('KNOWN EXCLUSION CANDIDATES')
    for path in sorted(known, key=known.get, reverse=True):
        ranked_item(path, known[path])
        print('    ' + styled(reasons[path], GREY))
    if not known:
        print('  No confirmed included candidates among measured locations.')
    print('Disk usage does not predict backup savings.')
    return int(bool(errors))


class CommandParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_help(sys.stderr)
        self.exit(2, f'\n{self.prog}: error: {message}\n')

    def format_help(self):
        # Apply colour after argparse has calculated wrapping and indentation.
        text = super().format_help()
        text = re.sub(r'(?m)^(usage:|[^ \n][^:\n]*:$)', lambda m: styled(m[0].lower(), BLUE), text)
        text = re.sub(r'(?m)^(  )([a-z][a-z-]*)(?=  |$)', lambda m: m[1] + styled(m[2], GREEN), text)
        text = re.sub(r'(?<!\S)(--?[a-z][a-z-]*)', lambda m: styled(m[0], CYAN), text)
        return re.sub(r'\b(COMMAND|PATH|ID|TOP|HOME|HH:MM)\b', lambda m: styled(m[0], PURPLE), text)


class CommandHelp(argparse.HelpFormatter):
    def _format_action(self, action):
        if isinstance(action, argparse._SubParsersAction):
            return ''.join(self._format_action(item) for item in action._get_subactions())
        return super()._format_action(action)


def main():
    parser = CommandParser(description=__doc__, formatter_class=CommandHelp)
    sub = parser.add_subparsers(dest='action', required=True, title='commands', metavar='COMMAND')
    sub.add_parser('status', help='show destinations and backup info')
    quota = sub.add_parser('quota', help='set a destination quota in GB')
    quota.add_argument('gb', metavar='GB', type=int, help='positive whole number of gigabytes')
    quota.add_argument('--destination', metavar='ID', help='destination ID from status (required for multiple destinations)')
    p = sub.add_parser('delete', help='list backup IDs or delete one completed backup')
    p.add_argument('id', nargs='?', metavar='ID', type=str.lower, help='backup ID from status or delete')
    sub.add_parser('backup-now', help='request a backup and monitor progress')
    p = sub.add_parser('schedule', help='show, set or remove the daily backup time')
    p.add_argument('value', nargs='?', metavar='HH:MM|disable', help='local time or disable to restore macOS scheduling')
    sub.add_parser('monitor', help='refresh Time Machine job status every 5')
    p = sub.add_parser('exclusions', help='list, check, change, export or import exclusions')
    p.add_argument('--scan-home', metavar='PATH', help='also scan PATH recursively for sticky exclusion metadata')
    operations = p.add_subparsers(dest='operation')
    operations.add_parser('remove-all', help='confirm and remove all configured fixed path exclusions')
    operations.add_parser('export', help='create or merge fixed paths into tzmutil.exclusions')
    operations.add_parser('import', help='add fixed paths from tzmutil.exclusions')
    for operation in ('check', 'add', 'remove'):
        action = operations.add_parser(operation, help=f'{operation} an exclusion')
        action.add_argument('path', metavar='PATH', type=str)
        action.set_defaults(mode='fixed')
        if operation != 'check':
            modes = action.add_mutually_exclusive_group()
            modes.add_argument('--sticky', dest='mode', action='store_const', const='sticky',
                               help='follow the item instead of its fixed path')
            modes.add_argument('--volume', dest='mode', action='store_const', const='volume',
                               help='apply to a mounted volume root')
    p = sub.add_parser('recommend', help='rank included files and directories using sudo')
    p.add_argument('--top', type=int, default=10, help='items per ranking (default: 10)')
    p.add_argument('--home', default=str(Path.home()), help='home directory to inspect')
    args = parser.parse_args(sys.argv[1:] or ['-h'])
    if args.action == 'status':
        return status()
    if args.action == 'quota':
        if args.gb < 1:
            quota.error('GB must be positive')
        return set_quota(args.gb, args.destination)
    if args.action == 'delete':
        return delete_backup(args.id)
    if args.action == 'backup-now':
        code = report_command('tmutil', 'startbackup')
        if code:
            return code
        return monitor()
    if args.action == 'schedule':
        return schedule(args.value)
    if args.action == 'monitor':
        return monitor()
    if args.action == 'exclusions':
        if args.operation:
            if args.scan_home is not None:
                parser.error('--scan-home is only available when listing exclusions')
            if args.operation == 'remove-all':
                return remove_all_exclusions()
            if args.operation == 'export':
                return export_exclusions()
            if args.operation == 'import':
                return import_exclusions()
            if not args.path:
                parser.error('PATH cannot be empty')
            return manage_exclusion(args.operation, args.path, args.mode) or 0
        return show_exclusions(args.scan_home)
    if args.top < 1:
        parser.error('--top must be positive')
    return recommendations(args.home, args.top)


if __name__ == '__main__':
    sys.exit(main())
