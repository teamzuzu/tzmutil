<p align="center">
  <img src="docs/tzmutil.svg" width="96" alt="Terminal prompt inside a backup clock">
</p>

<h1 align="center">tzmutil</h1>

<p align="center">Control macOS timemachine from the terminal - quickly check status, add / import exclusions, run backups etc.
Also checks your home dir for big files
</p>

## Current limitations

- You must add your backup destination manually in macOS Time Machine settings.
- Multiple destinations are untested and very likely unsupported.
- The built-in `tzmutil` scheduler is completely untested.

## Install with Homebrew

```sh
brew tap teamzuzu/tzmutil https://github.com/teamzuzu/tzmutil.git
brew install teamzuzu/tzmutil/tzmutil
tzmutil --help
```

Homebrew installs Python if needed. Use `tzmutil` in place of `./tzmutil.py`
in the examples below. To upgrade, run `brew update` followed by
`brew upgrade teamzuzu/tzmutil/tzmutil`.

## 🚀 Quick start

```sh
./tzmutil.py             # Help
./tzmutil.py status      # Destinations, quotas, schedule and backup IDs
./tzmutil.py backup-now  # Start a backup and open the monitor
./tzmutil.py monitor     # Watch without starting a backup
```

## Destination quota

```sh
./tzmutil.py quota 500                     # Set the only destination to 500 GB
./tzmutil.py quota 500 --destination ID    # Use the ID shown by status
```

Use a positive whole number of GB. The optional `--destination` flag selects a destination by ID.
The command asks for confirmation before lowering a quota or when the current
quota is unknown. It uses sudo when needed and checks the saved quota afterwards.
The change takes effect on the next backup to that destination. Server storage limits still apply.

## 📊 Monitor

Updates every **5 seconds**. Shows progress, bytes, files, backup speed and time remaining when available.

```text
                      b start
                    ┌──────────▶ backing up
                    │                │
backup-now ──▶ monitor ◀─────────────┘
                    │       k cancel
                    └── x exit (backup continues)
```

Keys work immediately, without Enter.

## 🕑 Schedule

| Command | Effect |
|---|---|
| `./tzmutil.py schedule` | Show the current schedule |
| `./tzmutil.py schedule 02:00` | Request a daily backup at 02:00 local time |
| `./tzmutil.py schedule disable` | Restore the previous macOS setting |

Custom schedules use system-wide `launchd` and pause native scheduling. A sleeping Mac can run the job on wake.

## 🔍 Find large items

```sh
./tzmutil.py recommend           # Top 10 included files and folders
./tzmutil.py recommend --top 25  # Top 25 of each
```

Sizes estimate local disk usage. Folders can overlap, so adding them up won’t predict backup savings.

## 🚫 Exclusions

```sh
./tzmutil.py exclusions                       # List fixed paths
./tzmutil.py exclusions check "$HOME/Downloads"
./tzmutil.py exclusions add "$HOME/Downloads"
./tzmutil.py exclusions remove "$HOME/Downloads"
./tzmutil.py exclusions remove-all            # Review and confirm all fixed paths
```

Both `add` and `import` skip paths missing on this Mac. Permission errors count as failures.

`remove-all` lists the configured fixed paths and asks once before removing them, including paths that no longer exist. Sticky, volume and system exclusions remain in place. Run `exclusions export` first if you want a copy of the list.

Use `--sticky` to follow an item or `--volume` for a mounted disk. Remove rules using the same flag. Changes affect future backups.

After an add or remove, `tzmutil` retries an `[UNKNOWN]` verification after 0.5 seconds and again after another second. Only the check is repeated.

If `tmutil` still returns `[UNKNOWN]`, check that the path exists on this Mac and belongs to the intended account. After a fixed-path change, `tzmutil` also checks for the exact path in preferences. A listed rule alone cannot confirm effective exclusion, so verification still exits with code 1.

### Transfer fixed exclusions between Macs

```sh
./tzmutil.py exclusions export
# Copy tzmutil.exclusions to the other Mac and review the paths there.
./tzmutil.py exclusions import
```

Export creates `tzmutil.exclusions` in the current directory if missing. Otherwise,
it keeps existing paths in order and appends each new fixed path once. Export
records paths even if they no longer exist. It never creates the listed files
or directories.
It drops blank lines and exact duplicates. Use one absolute path per line
(UTF-8, no quotes). Invalid entries stop the export and leave the file unchanged.

Sticky and volume rules are outside this list. Edit home directory names if needed.

Import reports an error if the list is missing. It adds each distinct path once and leaves existing rules in place. Blank lines
are ignored. Invalid paths stop the import before any changes. If an individual
add or verification fails, import continues and exits with code 1 after the summary.

## 🗑️ Delete a backup

**Deletion is permanent.** Copy the 12-character ID from `status` or `delete`.

```sh
./tzmutil.py delete     # List completed backups
./tzmutil.py delete ID  # Replace ID with the selected backup ID
```

Check the date and destination. Press **y** to confirm or **Enter** to cancel.

## 🔐 Permissions

Some commands need `sudo`, a reachable backup disk or **Full Disk Access** for your terminal. If a scan is incomplete, check permissions before relying on the results.

## Maintaining the Homebrew formula

Open **Actions → Bump Homebrew version → Run workflow** in GitHub and select
the default branch. This manual workflow fails without making changes if the
SHA-256 checksum of `tzmutil.py` matches the one in `Formula/tzmutil.rb`.
Otherwise, it increments the patch version and commits the new version and
checksum directly to the default branch.

After the workflow succeeds, run `brew update` followed by
`brew upgrade teamzuzu/tzmutil/tzmutil`.
