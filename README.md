# Time Machine reporting wrapper

A read-only Python 3 wrapper for macOS `tmutil`. It does not add exclusions or change backups.

```sh
./tzmutil.py status                 # destinations and quotas, job status, then last completed backup
./tzmutil.py backups                # completed backups
./tzmutil.py exclusions             # configured path exclusions
./tzmutil.py exclusions --scan-home "$HOME" # also scan for sticky exclusions
./tzmutil.py size                   # estimate latest backup size and show filesystem usage
./tzmutil.py size /path/to/backup   # estimate a specified backup and show filesystem usage
./tzmutil.py recommend              # check known locations in your home directory
./tzmutil.py recommend --home /Users/otheruser
```

`status` uses `tmutil latestbackup -t` for this Mac’s last completed backup. This can require Full Disk Access and administrator privileges. If unavailable, the command still shows destination details and exits nonzero.

`status` shows each configured destination and its Time Machine quota in GB when reported. The quota is a limit, not remaining space. Network URLs omit login details. Use `backups` for backup history.

In an interactive terminal, slow Time Machine queries and size measurements show a spinner with the current operation and elapsed seconds. It disappears when the operation finishes and stays off when output is redirected.

Status and backup listings use color on terminals. Set `NO_COLOR` to disable color; redirected output is always plain text. Backup listings show timestamps when recognizable and omit the local mount paths returned by `tmutil`. When a timestamp cannot be recognized, the backup name is shown instead.

`size` estimates the latest backup's file size with `du`, shows usage of the filesystem containing it, and counts completed backups. The file-size estimate can count shared data also present in other backups, so do not add estimates together. Filesystem usage includes shared backup data and may include other data; it is not an exact total for this Mac's backups. The latest backup may need to be mounted, and measuring it may take time. `size` requests administrator authentication through `sudo` before scanning protected files. You may also need to grant Full Disk Access to your terminal; macOS may still restrict access. If files cannot be read, the result is marked incomplete and the command exits nonzero.

The exclusion list and count come from `SkipPaths` in `/Library/Preferences/com.apple.TimeMachine.plist`. They cover configured path entries only: Time Machine also uses sticky file exclusions, volume exclusions and system rules that cannot be enumerated completely with `tmutil`. The plist is a macOS implementation detail and may change. Recommendations check each existing candidate with `tmutil isexcluded`, including inherited and system exclusions. They cover a small set of known cache, build, log and archive locations, not every possible space saving. Directory sizes are estimates and do not predict backup savings; logs and archives may be valuable, so review each suggestion before acting.

Some operations require appropriate permissions, Full Disk Access for the terminal or Python process, and a reachable backup destination. `tmutil listbackups` may require root and Full Disk Access. Run with suitable privileges if macOS reports an access error; do not interpret an unavailable result as an empty backup or exclusion list. The command exits nonzero when a requested result is unavailable.

The optional sticky scan reads the `com.apple.metadata:com_apple_backup_excludeItem` extended attribute recursively without following symlinks. It may be slow and may need Full Disk Access. Scan errors produce a nonzero exit status and mean results are incomplete. It only covers the selected tree and does not discover inherited exclusions or system and volume rules.
