# Time Machine reporting wrapper

A Python 3 wrapper for macOS `tmutil`. Only `exclusions add` and `exclusions remove` change Time Machine settings.

```sh
./tzmutil.py status                 # destinations and quotas, job status, then last completed backup
./tzmutil.py backups                # completed backups
./tzmutil.py exclusions             # configured path exclusions
./tzmutil.py exclusions --scan-home "$HOME" # also scan for sticky exclusions
./tzmutil.py size                   # estimate latest backup size and show filesystem usage
./tzmutil.py size /path/to/backup   # estimate a specified backup and show filesystem usage
./tzmutil.py recommend              # largest 10 included directories and files (sudo)
./tzmutil.py recommend --top 25     # show 25 of each
./tzmutil.py recommend --home /Users/otheruser
```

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

`status` uses `tmutil latestbackup -t` for this Mac’s last completed backup. This can require Full Disk Access and administrator privileges. If unavailable, the command still shows destination details and exits nonzero.

`status` shows each configured destination and its Time Machine quota in GB when reported. The quota is a limit, not remaining space. Network URLs omit login details. Use `backups` for backup history.

In an interactive terminal, slow Time Machine queries and size measurements show a spinner with the current operation and elapsed seconds. It disappears when the operation finishes and stays off when output is redirected.

Status and backup listings use color on terminals. Set `NO_COLOR` to disable color; redirected output is always plain text. Backup listings show timestamps when recognizable and omit the local mount paths returned by `tmutil`. When a timestamp cannot be recognized, the backup name is shown instead.

`size` estimates the latest backup's file size with `du`, shows usage of the filesystem containing it, and counts completed backups. The file-size estimate can count shared data also present in other backups, so do not add estimates together. Filesystem usage includes shared backup data and may include other data; it is not an exact total for this Mac's backups. The latest backup may need to be mounted, and measuring it may take time. `size` requests administrator authentication through `sudo` before scanning protected files. You may also need to grant Full Disk Access to your terminal; macOS may still restrict access. If files cannot be read, the result is marked incomplete and the command exits nonzero.

The exclusion list and count come from the `SkipPaths` preference read through macOS `defaults export`. They cover configured path entries only: Time Machine also uses sticky file exclusions, volume exclusions and system rules that cannot be enumerated completely with `tmutil`. The plist is a macOS implementation detail and may change.

### Finding large items

`recommend` recursively scans the selected home directory, including hidden items, without following symlinks. Paths are relative to that directory. The command resolves your home before using `sudo` to run the scan. Enter your password when prompted. Noninteractive scans require prior authorization. macOS may still require Full Disk Access for your terminal.

Each ranking shows only items confirmed included by `tmutil isexcluded`, largest first. The scan skips configured paths immediately and checks remaining directories in batches before opening them, at every depth. Items with unknown status are omitted and the report is marked incomplete. Large items may be valuable. The separate suggestions section only lists included items from known cache, build, log and Trash locations.

Sizes estimate allocated disk space for regular files. Directory sizes omit skipped subtrees and configured excluded paths. They may include individually excluded files within scanned folders. Nested directories overlap, and hard links or shared blocks can be counted multiple times. These figures cannot predict backup savings. A partial scan omits affected directories and marks the rankings incomplete. Scan errors and unknown exclusion states cause a nonzero exit.


Some operations require appropriate permissions, Full Disk Access for the terminal or Python process, and a reachable backup destination. `tmutil listbackups` may require root and Full Disk Access. Run with suitable privileges if macOS reports an access error; do not interpret an unavailable result as an empty backup or exclusion list. The command exits nonzero when a requested result is unavailable.

The optional sticky scan reads the `com.apple.metadata:com_apple_backup_excludeItem` extended attribute recursively without following symlinks. It may be slow and may need Full Disk Access. Scan errors produce a nonzero exit status and mean results are incomplete. It only covers the selected tree and does not discover inherited exclusions or system and volume rules.
