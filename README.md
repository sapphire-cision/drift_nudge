# Drift Nudge

A small macOS focus and attention tool. It watches your local browsing and app-usage history for
runs of time on sites and apps you have marked as distracting, and nudges you when a run goes on
too long. It also asks for a daily intention, writes a weekly summary, and can check whether you
have kept up blocking sessions in the Freedom app.

Everything runs on your Mac from launchd, using the system Python. There is no server and no
account, and the scripts make no network calls; the one outbound action is an optional text to an
accountability partner, sent through Messages.

## What it does

`drift_nudge.py` runs every 5 minutes:

- **Collects** new rows from Safari history, Chrome and Brave history, Screen Time app usage, and
  the app-focus records your iPhone or other devices sync to the Mac, plus a sample of the front
  app and front browser tab.
- **Classifies** each event into a bucket you define (for example "video", "social", "news",
  "work") by domain, URL substring, or app bundle id. Buckets marked `"drift": true` count as drift.
- **Detects drift streaks**: drift activity with gaps of no more than `streak_gap_min` minutes.
  Switching the front app to something that is not drift ends a streak at once.
- **Escalates**: at `level1_min` minutes a notification; at `level2_min` a dialog that shows the
  streak, your intention for the day, and whether a blocking session is running, offers to open
  the Freedom app, and then asks what you were looking for. The dialog repeats every `repeat_min`
  minutes while the streak continues. Thresholds are multiplied by `late_night_factor` between
  `late_night_start_hour` and `late_night_end_hour`.
- **Spots patterns**: a burst of distinct URLs matching a binge pattern (for example clip
  pages on a video site), and a search spiral (many different search queries in a short window).
- **Morning prompt**: once a day within `morning_prompt_hours`, if you are at the Mac and have not
  set one, it asks for 1-3 intentions and shows them in later nudges.
- **Weekly summary**: Sunday at 20:00 it saves a 7-day report to `weekly/`, compares the total with
  the previous week, and opens it in TextEdit.

`session_check.py` integrates with [Freedom](https://freedom.to), a commercial site and app
blocker. It reads Freedom's preferences and checks for its session process:

- **sample** (hourly) appends whether a session is active to `samples.csv`, since Freedom itself
  only keeps the latest session. The drift report uses this for its "focus" column.
- **check** (daily at 21:00) notifies you if there has been no session for `no_session_days`
  days and, if you turn it on, sends one iMessage per gap to an accountability partner, then confirms the
  message reached the Messages database.

## Data flow

```
Safari, Chrome, Brave history     ┐
Screen Time (knowledgeC.db)       │  copy to temp folder,
Biome App.InFocus (synced devices)├─ read the copy ────────> drift.db
Front app and tab (AppleScript)   ┘                          (events, nudges, intentions,
                                                              source status)
drift.db + drift_config.json ─> buckets ─> streaks, patterns ─> notification or dialog
                                                             ─> report, weekly summary

Freedom preferences + process ─> samples.csv, state.json ─> daily check ─> notification,
                                                                          optional iMessage
```

Source databases are copied (with their WAL files) and read from the copy, so they are never
opened in place or written. Buckets are applied when events are read, so editing
`drift_config.json` re-classifies all stored history.

## Requirements and permissions

Written against macOS 27 with the system Python at `/usr/bin/python3` (3.9). No third-party
packages. Building the launcher needs `clang` from the Xcode command line tools.

- **Full Disk Access** for `drift_nudge_launcher`. Safari history, Screen Time, Biome, and the
  Messages database are protected by macOS privacy controls. launchd runs the small compiled
  launcher, which starts Python; macOS treats the launcher as the responsible process, so granting
  it Full Disk Access covers the scripts without granting it to Python as a whole. Rebuilding the
  launcher loses the grant, so `install.sh` only rebuilds it when its source changes.
- **Automation** (Apple Events): to read the front tab from Safari, Chrome, or Brave, to show
  notifications and dialogs through System Events, and, if partner texting is on, to send through
  Messages. macOS asks the first time each is used.
- **Messages** signed in to iMessage, only if partner texting is enabled.
- Phone and watch records appear only when those devices sync their usage to this Mac (the
  "Share across devices" Screen Time setting).

## Install

```sh
cp drift_config.example.json drift_config.json   # then edit buckets, devices, thresholds
cp config.example.json config.json               # then edit; partner texting is off by default
./install.sh
```

`install.sh` copies the scripts and configs to `~/Library/Application Support/drift_nudge`
(background jobs cannot read `~/Documents`), builds the launcher, and loads four launchd agents:

| label suffix | runs | schedule |
| --- | --- | --- |
| `session_sample` | `session_check.py sample` | hourly |
| `session_check` | `session_check.py check` | daily 21:00 |
| `drift_tick` | `drift_nudge.py tick` | every 5 minutes |
| `drift_weekly` | `drift_nudge.py weekly` | Sunday 20:00 |

Labels are `local.drift_nudge.<suffix>`; change `LABEL_PREFIX` (and the install folder `DEST`) at
the top of `install.sh`. After the first install, open System Settings > Privacy & Security >
Full Disk Access and add `~/Library/Application Support/drift_nudge/drift_nudge_launcher`.

Re-run `./install.sh` after any config or code change; it copies the files again and reloads the
agents.

## Uninstall

```sh
./install.sh uninstall
```

This unloads the agents and removes their plists. Your data stays in
`~/Library/Application Support/drift_nudge`; delete that folder to remove it, and remove the
launcher from the Full Disk Access list.

## Manual use

Run these from the install folder so they use the same data:

```sh
cd ~/Library/Application\ Support/drift_nudge
/usr/bin/python3 drift_nudge.py status       # per-source status, devices seen, current streak
/usr/bin/python3 drift_nudge.py report 14    # daily drift minutes and patterns for 14 days
/usr/bin/python3 drift_nudge.py intend "finish the draft"
/usr/bin/python3 session_check.py status
```

Other modes: `collect`, `check`, `tick`, `weekly` (`drift_nudge.py`) and `sample`, `check`
(`session_check.py`). Every run is appended to `invocations.log`; collector errors also go to the
`source_status` table and produce at most one combined notification per day.

## Configuration

`drift_config.json` (see `drift_config.example.json`):

- `buckets`: tried top to bottom, first match wins. Each has `name`, `drift`, and any of
  `domains` (matches the domain and its subdomains), `url_contains` (substrings), and `apps`
  (bundle ids, used only for events without a URL, such as Screen Time and phone app usage).
  Unmatched events are "other" and do not count as drift.
- `device_names`: labels for `status`. Phone and watch ids appear as `remote:XXXXXXXX`; run
  `status` once and copy the ids it lists as unnamed.
- `streak_gap_min`, `level1_min`, `level2_min`, `repeat_min`, `late_night_*`: streak and
  escalation rules described above.
- `binge_patterns`: `{name, url_contains, count, window_min}`.
- `search_spiral_queries`, `search_spiral_window_min`: how many distinct queries in what window.
- `idle_skip_min`: skip the front-tab sample when the Mac has been idle this long.
- `morning_prompt_hours`: `[start, end)` local hours for the intention prompt.
- `dialog_timeout_sec`: dialogs give up after this long.

`config.json` (see `config.example.json`): `no_session_days` and the `partner` block. The message may
use `{name}` and `{days}`. With `enabled` true, the check refuses to run while `name` or `handle`
still hold the `PARTNER_` placeholders.

The scripts exit with a clear message naming the example file if a config is missing.

## Privacy

All data stays on your Mac in the install folder: `drift.db`, `samples.csv`, `state.json`,
`invocations.log`, `launchd_*.err`, and `weekly/`. Nothing is uploaded. The only outbound action
is the optional partner iMessage, which you enable and write yourself. These files, and your
real `config.json` and `drift_config.json`, are listed in `.gitignore`; keep them out of any
fork you publish, since they describe your browsing.

## Limits

- macOS only, and tied to private, undocumented formats: Safari, Chromium, and Screen Time
  database schemas, and Apple's Biome SEGB files, whose layout was worked out from files on disk.
  A macOS or browser update can break a collector; a read failure is recorded as a source error
  and shown in `status` and in a notification.
- Minutes are estimates. A single page visit counts as one minute; Chromium visit durations,
  Screen Time intervals, and phone focus intervals (capped at one hour) are used where present.
- Nudges (streaks, binge patterns, and search spirals) use Mac activity only. Phone activity and
  Safari visits synced from other devices appear in reports and never trigger a nudge.
- Synced rows arrive late, so each run re-reads the last three days of history.
- The Freedom integration reads its preferences domain and process names. If Freedom changes
  them, `session_check.py` fails with an error, and drift nudges show the session state as
  unknown. Without Freedom installed, the session agents log a failure each run.
- Firefox and other browsers are not read.

## Development

The tests need `pytest` (any recent version), which the scripts themselves do not:

```sh
python3 -m pytest
```

The tests cover the pure logic (classification, streaks, escalation, pattern detection, date
handling, and the SEGB parser) with synthetic data. They do not touch real history or send
anything.

## License

MIT. See [LICENSE](LICENSE).
