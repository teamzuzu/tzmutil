<p align="center">
  <img src="docs/tzmutil.svg" width="96" alt="Terminal prompt inside a backup clock">
</p>

<h1 align="center">tzmutil</h1>

<p align="center">Control macOS Time Machine from the terminal. Python 3 · No extra packages.</p>

## 🚀 Quick start

```sh
./tzmutil.py             # Help
./tzmutil.py status      # Destinations, quotas, schedule and backup IDs
./tzmutil.py backup-now  # Start a backup and open the monitor
./tzmutil.py monitor     # Watch without starting a backup
```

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
```

Use `--sticky` to follow an item or `--volume` for a mounted disk. Remove rules using the same flag. Changes affect future backups.

## 🗑️ Delete a backup

**Deletion is permanent.** Copy the 12-character ID from `status` or `delete`.

```sh
./tzmutil.py delete     # List completed backups
./tzmutil.py delete ID  # Replace ID with the selected backup ID
```

Check the date and destination. Press **y** to confirm or **Enter** to cancel.

## 🔐 Permissions

Some commands need `sudo`, a reachable backup disk or **Full Disk Access** for your terminal. If a scan is incomplete, check permissions before relying on the results.
