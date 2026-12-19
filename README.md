# Time Machine reporting wrapper

A Python 3 wrapper for macOS `tmutil`. Exclusion and schedule changes modify Time Machine settings. The monitor can also start or stop a backup.

```sh
./tzmutil.py                        # show help, same as -h
./tzmutil.py status                 # destinations, quotas, job status, schedule and backup history
./tzmutil.py delete                 # list completed backups and their IDs
./tzmutil.py delete ID              # confirm deletion of one backup by ID
./tzmutil.py backup-now             # request a backup and monitor progress
./tzmutil.py schedule               # show the current schedule
./tzmutil.py schedule 02:00         # request a daily backup at 02:00 local time
./tzmutil.py schedule disable       # remove the custom time and restore native scheduling
./tzmutil.py monitor                # refresh job status every 5 seconds (x exits, b starts, k stops)
./tzmutil.py exclusions             # configured path exclusions
./tzmutil.py exclusions --scan-home "$HOME" # also scan for sticky exclusions
./tzmutil.py recommend              # largest 10 included directories and files (sudo)
./tzmutil.py recommend --top 25     # show 25 of each
./tzmutil.py recommend --home /Users/otheruser
```

`backup-now` requests a manual backup without changing the schedule. Time Machine skips starting a second backup if one is already running. A successful request opens the monitor automatically. Press `x` to exit and leave the backup running.

### Deleting a completed backup

Run `./tzmutil.py delete` or `./tzmutil.py status` to find the 12-character backup ID. The ID comes from the destination ID and timestamp, so it stays the same when the list changes. Copy it into `./tzmutil.py delete ID`. Check the displayed destination and date before answering `y`. Press Enter to cancel.

Deletion is permanent. The command rechecks the mounted destination and timestamp, requests administrator access through `sudo`, and verifies the selected backup disappears from the list. It cannot delete local snapshots or in-progress backups. For a single network destination with no reported mount point, the command matches the selected mounted snapshot to its writable APFS volume. It stops if the match is missing or ambiguous. If several destinations are configured, mount them before deleting. A failed verification means the outcome is uncertain. Refresh the list before trying again.

### Scheduling backups

`schedule` and `status` show the current frequency and scheduler. Native macOS preferences report a frequency such as Daily, without a fixed start time. These preferences are an implementation detail and may change.

Use a 24-hour local time to install a system-wide launchd job. Changes require administrator access via `sudo` and may require Full Disk Access. The job runs `tmutil startbackup --auto --rotation` without needing a logged-in user or a copy of this repository. It uses Time Machine's configured destinations. A sleeping Mac can run the job on wake. The time is a request, and a backup still depends on destination availability and macOS conditions.

The file `/Library/LaunchDaemons/com.teamzuzu.tzmutil.daily.plist` stores the schedule and original automatic backup setting. After loading the job, tzmutil turns off native automatic scheduling to avoid duplicates. Changing the time preserves the original setting. Use `schedule disable` to restore it, including manual mode if previously selected. The command checks the saved frequency when restoring automatic backups. If the frequency changed, restore it in Time Machine settings and retry. With no custom job, `schedule disable` leaves macOS settings alone.

### Managing exclusions

```sh
./tzmutil.py exclusions check "$HOME/Downloads"
./tzmutil.py exclusions add "$HOME/Downloads"
./tzmutil.py exclusions remove "$HOME/Downloads"
./tzmutil.py exclusions add --sticky "$HOME/Build Cache"
./tzmutil.py exclusions remove --sticky "$HOME/Build Cache"
./tzmutil.py exclusions add --volume "/Volumes/Scratch Disk"
./tzmutil.py exclusions remove --volume "/Volumes/Scratch Disk"
```

Changes affect future backups. The default rule stays at the specified path. A sticky rule follows the item when moved and is copied with it. A volume rule tracks the mounted volume by UUID. For fixed paths and volumes, the wrapper invokes `sudo` automatically for the change. Enter your password if prompted. Your terminal also needs Full Disk Access. Without an interactive stdin, `sudo` must already be authorized. Use the same mode to remove a rule.

`check` reports effective inclusion across all rules. Both known states exit successfully. After a change, the wrapper checks the effective state and exits nonzero if it differs from the requested state or cannot be verified. A parent folder or system rule can still exclude an item after removal. An effective status alone cannot confirm which rule applies.

### Reporting

`status` shows each configured destination and its Time Machine quota in GB when reported. The quota is a limit, not remaining space. Network URLs omit login details. The report ends with the completed backup list.

`monitor` shows the current job, phase and progress. During a backup it displays the data and file counts reported by Time Machine, their estimated totals when available, and Time Machine’s estimated time remaining (HH:MM:SS).

Speed measures the change in reported bytes over the last two samples. Average measures the same change since the first continuous sample in this phase. Both measure backup progress rather than network traffic. Rates start after two readings and reset on a phase or destination change, a missing or decreasing byte count, or an idle or failed status update.

The monitor refreshes immediately and every five seconds, even when idle or after a failed query. Each update includes the local date, time and time zone. In a terminal, press `b` to start a backup or `k` to request cancellation of the running backup via `tmutil stopbackup`. The monitor keeps refreshing. Press `x` or Ctrl+C to exit the monitor without stopping the backup. Redirected output appends each update without terminal control codes.

In an interactive terminal, slow Time Machine queries and home directory scans show a spinner with the current operation and elapsed seconds. It disappears when the operation finishes and stays off when output is redirected.

Terminal output uses lowercase blue headings, green highlights, cyan identifiers and paths, purple accents and dark grey for inactive values such as `Idle`. Set `NO_COLOR` to disable color; redirected output is always plain text. Backup listings show dates and destination names. Unrecognized timestamps make the listing unavailable.

### Finding large items

`recommend` recursively scans the selected home directory, including hidden items, without following symlinks. Paths are relative to that directory. The command resolves your home before using `sudo` to run the scan. Enter your password when prompted. Noninteractive scans require prior authorization. macOS may still require Full Disk Access for your terminal.

Each ranking shows only items confirmed included by `tmutil isexcluded`, largest first. The scan skips configured paths immediately and checks remaining directories in batches before opening them, at every depth. Items with unknown status are omitted and the report is marked incomplete. Large items may be valuable. The separate suggestions section only lists included items from known cache, build, log and Trash locations.

Sizes estimate allocated disk space for regular files. Directory sizes omit skipped subtrees and configured excluded paths. They may include individually excluded files within scanned folders. Nested directories overlap, and hard links or shared blocks can be counted multiple times. These figures cannot predict backup savings. A partial scan omits affected directories and marks the rankings incomplete. Scan errors and unknown exclusion states cause a nonzero exit.


Some operations require appropriate permissions, Full Disk Access for the terminal or Python process, and a reachable backup destination. `tmutil listbackups` may require root and Full Disk Access. Run with suitable privileges if macOS reports an access error; do not interpret an unavailable result as an empty backup or exclusion list. The command exits nonzero when a requested result is unavailable.

The optional sticky scan reads the `com.apple.metadata:com_apple_backup_excludeItem` extended attribute recursively without following symlinks. It may be slow and may need Full Disk Access. Scan errors produce a nonzero exit status and mean results are incomplete. It only covers the selected tree and does not discover inherited exclusions or system and volume rules.
