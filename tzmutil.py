#!/usr/bin/env python3
"""Time Machine reporting and exclusion management."""
import argparse
import heapq
import errno
import json
import ctypes
import ctypes.util
import os
import plistlib
import re
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager, nullcontext
from itertools import cycle
from xml.parsers.expat import ExpatError
from datetime import datetime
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
        'latestbackup': 'Finding last completed backup',
        'destinationinfo': 'Reading destinations',
        'listbackups': 'Listing backups',
        'isexcluded': 'Checking exclusions',
    }
    label = labels.get(args[1], 'Waiting for Time Machine') if args[0] in ('tmutil', '/usr/bin/tmutil') else 'Measuring files'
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

    code, out, err = command('tmutil', 'isexcluded', target)
    match = re.fullmatch(r'\[(Excluded|Included)\]\s+(.+)', out)
    if code or not match or match[2] != target:
        if changing:
            print('The change may have taken effect, but verification failed.', file=sys.stderr)
        print(f'Exclusion status unavailable for {target}: '
              + (err or out or 'no result'), file=sys.stderr)
        return 1

    state = match[1]
    print(f'{state}: {target}')
    if changing and state != ('Excluded' if operation == 'add' else 'Included'):
        print('Effective status differs from the requested result. '
              'Check for other exclusions or inherited rules.', file=sys.stderr)
        return 1
    return 0


def exclusions():
    try:
        result = subprocess.run(['/usr/bin/defaults', 'export', PREFERENCES, '-'],
                                capture_output=True, check=False)
        if result.returncode:
            raise ValueError(result.stderr.decode(errors='replace').strip()
                             or f'defaults exited with status {result.returncode}')
        data = plistlib.loads(result.stdout)
        if not isinstance(data, dict):
            raise ValueError('unexpected Time Machine preferences format')
        paths = data.get('SkipPaths')
        if not isinstance(paths, list):
            raise ValueError('SkipPaths is not present or is not a list')
        if not all(isinstance(path, str) for path in paths):
            raise ValueError('SkipPaths contains an unexpected value')
        return paths
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError) as exc:
        print(f'Cannot read configured path exclusions: {exc}', file=sys.stderr)
        return None


def show_exclusions(scan_home=None):
    paths = exclusions()
    if paths is None:
        return 1
    print(f'Configured path exclusions: {len(paths)}')
    for path in paths:
        print(f'  {path}')
    print('This list does not enumerate sticky file exclusions, volume exclusions, or system rules.')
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
                print(f'  {path}')
                count += 1
        except OSError as exc:
            if exc.errno not in missing:
                errors.append((path, str(exc)))
    print(f'\nScanning for sticky exclusion metadata under {root} (without following symlinks):')
    check(root)
    def onerror(exc):
        errors.append((exc.filename or str(root), str(exc)))
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
        for name in dirs + files:
            check(os.path.join(directory, name))
    print(f'Sticky items found: {count}; scan errors: {len(errors)}')
    for path, error in errors[:20]:
        print(f'  Cannot inspect {path}: {error}', file=sys.stderr)
    if len(errors) > 20:
        print(f'  ... {len(errors) - 20} more errors', file=sys.stderr)
    print('This is a scoped metadata scan, not a complete list of inherited, system, or volume exclusions.')
    return int(bool(errors))


def styled(text, color):
    if sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb':
        return f"\033[{color}m{text}\033[0m"
    return text


def heading(text):
    print(styled(text, '1;36'))


def backup_label(path):
    name = path.rstrip('/').rsplit('/', 1)[-1]
    match = re.search(r'(\d{4}-\d{2}-\d{2})[-T](\d{2})(\d{2})(\d{2})', name)
    if match:
        return f'{match.group(1)} {match.group(2)}:{match.group(3)}:{match.group(4)}'
    return name or path


def show_backups():
    code, out, err = command('tmutil', 'listbackups')
    if code:
        print('  ' + styled('Unavailable', '1;33') + ': ' + (err or out or 'command failed'))
        return 1
    backups = [line for line in out.splitlines() if line.strip()]
    if not backups:
        print('  No completed backups found.')
        return 0
    print(f'  {len(backups)} completed backup(s)')
    for path in backups:
        print(f'  {styled(backup_label(path), "1;32")}')
    return 0


def show_job():
    code, out, err = command('tmutil', 'status')
    if code:
        print('  ' + styled('Unavailable', '1;33') + ': ' + (err or out or 'command failed'))
        return 1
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
        print('  ' + styled('Unavailable', '1;33') + f': could not interpret tmutil status ({exc})')
        if out:
            print('  Raw status:\n' + '\n'.join('    ' + line for line in out.splitlines()))
        return 1
    active = running in ('1', 'true')
    print('  Job: ' + styled('Running' if active else 'Idle', '1;32' if active else '1;34'))
    if active:
        if data.get('BackupPhase'):
            print(f"  Phase: {data['BackupPhase']}")
        progress = data.get('Progress')
        if isinstance(progress, dict):
            try:
                percent = float(progress['Percent']) * 100
                if 0 <= percent <= 100:
                    print(f'  Progress: {percent:.1f}%')
            except (KeyError, ValueError, TypeError):
                pass
    return 0


def show_destinations():
    code, out, err = command('tmutil', 'destinationinfo', '-X')
    if code:
        print('  Unavailable: ' + (err or out or 'tmutil destinationinfo failed'))
        return 1
    try:
        data = plistlib.loads(out.encode())
        destinations = data['Destinations']
        if not isinstance(destinations, list):
            raise ValueError('expected a destination list')
    except (ValueError, KeyError, TypeError, plistlib.InvalidFileException, ExpatError) as exc:
        print(f'  Unavailable: could not interpret tmutil destinationinfo ({exc})')
        return 1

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
        print(f"  Name: {dest['Name']}")
        print(f"  Kind: {dest['Kind']}")
        if dest['Kind'] == 'Network' and 'URL' in dest and not isinstance(dest['URL'], str):
            print('  URL: Unavailable (invalid network URL)')
            code = 1
        elif dest['Kind'] == 'Network' and dest.get('URL'):
            url = re.sub(r'^(\w+://)[^/]*@', r'\1', dest['URL'])
            print(f'  URL: {url}')
        if dest.get('ID'):
            print(f"  ID: {dest['ID']}")
        quota = dest.get('QuotaGB')
        if 'QuotaGB' not in dest:
            print('  Quota: Not reported')
        elif type(quota) is int and quota > 0:
            print(f'  Quota: {quota} GB')
        else:
            print(f'  Quota: Unavailable (unexpected QuotaGB value {quota!r})')
            code = 1
    return code


def show_last_backup():
    code, out, err = command('tmutil', 'latestbackup', '-t')
    if code:
        reason = err or out or 'tmutil latestbackup failed'
    else:
        try:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}[-T]\d{6}', out):
                raise ValueError
            stamp = datetime.strptime(out.replace('T', '-'), '%Y-%m-%d-%H%M%S')
        except ValueError:
            reason = err or 'missing or invalid backup timestamp'
        else:
            print(f'  Last completed backup: {stamp:%Y-%m-%d %H:%M:%S}')
            return 0
    print(f'  Last completed backup: Unavailable ({reason.splitlines()[0]})')
    return 1


def status():
    heading('DESTINATIONS')
    code = show_destinations()
    print()
    heading('TIME MACHINE')
    code |= show_job()
    code |= show_last_backup()
    return int(bool(code))


def authorize_size_scan():
    if os.geteuid() == 0:
        return True
    interactive = sys.stdin.isatty() and sys.stderr.isatty()
    print('Administrator access is needed to scan protected backup files.', flush=True)
    try:
        args = ['sudo', '-v'] if interactive else ['sudo', '-n', '-v']
        result = subprocess.run(args, check=False)
    except OSError as exc:
        print(f'Cannot request administrator access: {exc}', file=sys.stderr)
        return False
    if result.returncode:
        print('Administrator authentication failed or is unavailable. Run this command in a terminal.', file=sys.stderr)
        return False
    return True


def size(path):
    if not authorize_size_scan():
        return 1
    if not path:
        code, path, err = command('tmutil', 'latestbackup', '-m')
        if code or not path:
            print('Cannot find a mounted latest backup: ' + (err or path or 'no backup found'), file=sys.stderr)
            return 1
    heading('BACKUP SIZE')
    print(f'  Backup: {styled(backup_label(path), "1;32")}')
    print('  Measuring files; this may take a while...')
    du_args = ('du', '-sk', path) if os.geteuid() == 0 else ('sudo', '-n', 'du', '-sk', path)
    code, out, err = command(*du_args)
    match = re.match(r'^(\d+)\s', out)
    failed = False
    if code:
        if match:
            print(f'  Backup size: at least {human_size(int(match.group(1)))} (incomplete estimate)')
        else:
            print('  Backup size: unavailable')
        errors = [line for line in err.splitlines() if line.strip()]
        if errors and all('Permission denied' in line or 'Operation not permitted' in line for line in errors):
            print(f'  Could not read {len(errors)} item(s) due to permissions.')
            print('  Grant Full Disk Access to your terminal; macOS may still restrict some files.')
        elif errors:
            print(f'  Scan reported {len(errors)} error(s). First error: {errors[0]}')
        else:
            print('  Scan failed without a diagnostic.')
        failed = True
    elif not match:
        print('  Backup size: unavailable (could not interpret du output)')
        failed = True
    else:
        print(f'  Backup size: {styled(human_size(int(match.group(1))), "1;32")} (filesystem estimate)')
        print('  This counts files in this backup; shared data may also appear in other backups.')
    try:
        with waiting('Checking filesystem usage'):
            space = os.statvfs(path)
        total = space.f_blocks * space.f_frsize
        used = (space.f_blocks - space.f_bfree) * space.f_frsize
        available = space.f_bavail * space.f_frsize
        print(f'  Backup filesystem: {human_size(used / 1024)} used of {human_size(total / 1024)}; {human_size(available / 1024)} available')
        print('  Filesystem usage includes shared backup data and may include other data.')
    except OSError as exc:
        print(f'  Backup filesystem usage: unavailable ({exc})')
        failed = True
    list_code, backups, list_err = command('tmutil', 'listbackups')
    if list_code:
        print('  Backup count: unavailable (' + (list_err or backups or 'command failed') + ')')
        failed = True
    else:
        count = sum(bool(line.strip()) for line in backups.splitlines())
        print(f'  Completed backups: {count} (use backups to see dates)')
    return int(failed)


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
    print(f'Scanning {home}. No exclusions will be changed.', flush=True)
    files, directories, known, errors = scan_home(home, top, reasons)
    print('Only included items are shown. Directory sizes omit skipped folders.')
    print('Sizes can overlap. Review large items before excluding them.')
    for label, items in [('DIRECTORIES', directories), ('FILES', files)]:
        heading('LARGEST ' + label + (' (PARTIAL SCAN)' if errors else ''))
        if not items:
            print('  No results available.' if errors else '  None found.')
        for size, path in items:
            print(f'  {human_size(size / 1024):>11}  {os.path.relpath(path, home)}')

    heading('KNOWN EXCLUSION CANDIDATES')
    for path in sorted(known, key=known.get, reverse=True):
        print(f'  {human_size(known[path] / 1024):>11}  {os.path.relpath(path, home)}')
        print(f'    {reasons[path]}')
    if not known:
        print('  No confirmed included candidates among measured locations.')
    print('Disk usage does not predict backup savings.')
    return int(bool(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('status', help='show destinations and quotas, job status, then last completed backup')
    sub.add_parser('backups', help='list completed backups')
    p = sub.add_parser('exclusions', help='list, check or change exclusions')
    p.add_argument('--scan-home', metavar='PATH', help='also scan PATH recursively for sticky exclusion metadata')
    operations = p.add_subparsers(dest='operation')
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
    p = sub.add_parser('size', help='estimate latest backup size and show backup filesystem usage')
    p.add_argument('path', nargs='?', help='mounted backup path (default: latest backup)')
    p = sub.add_parser('recommend', help='rank included files and directories using sudo')
    p.add_argument('--top', type=int, default=10, help='items per ranking (default: 10)')
    p.add_argument('--home', default=str(Path.home()), help='home directory to inspect')
    args = parser.parse_args()
    if args.action == 'status':
        return status()
    if args.action == 'backups':
        heading('COMPLETED BACKUPS')
        return show_backups()
    if args.action == 'exclusions':
        if args.operation:
            if args.scan_home is not None:
                parser.error('--scan-home is only available when listing exclusions')
            if not args.path:
                parser.error('PATH cannot be empty')
            return manage_exclusion(args.operation, args.path, args.mode)
        return show_exclusions(args.scan_home)
    if args.action == 'size':
        return size(args.path)
    if args.top < 1:
        parser.error('--top must be positive')
    return recommendations(args.home, args.top)


if __name__ == '__main__':
    sys.exit(main())
