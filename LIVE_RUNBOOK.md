# Live run runbook

How to run the live poll described in [LIVE_PLAN.md](LIVE_PLAN.md) on a Mac.
The rules are in that file and in `config.toml`. This file is only the
operating steps.

All commands run from the repo with its virtual environment active:

```bash
cd ~/projects/feedhealth && source .venv/bin/activate
```

## Times in the log are UTC

Every call writes a first line like
`fh poll --live at 2026-12-24T06:00:04+00:00`. That time is UTC, not local
time. To see each round's planned local time next to its UTC time:

```bash
python -c "from datetime import datetime; from fh import live; from fh.config import load_config; tz = datetime.now().astimezone().tzinfo; [print(n, t.astimezone(tz).strftime('%a %d %b %H:%M local'), t.strftime('%H:%M UTC')) for n, t in enumerate(live.planned_times(load_config().live, tz), 1)]"
```

## Before the run

The sample must already be drawn, so `data/live/sample.json` exists.

0. **Record the sample, before the freeze.** This adds the dump date, the
   dump's SHA-256, the pool counts and the SHA-256 of `sample.json` to
   LIVE_PLAN.md. Review the diff, then commit and push it:
   ```bash
   python -m fh record-sample
   git diff LIVE_PLAN.md
   ```
   `sample.json` must not change after this. `fh metrics --live` checks it
   against the recorded hash and writes nothing if it differs.
1. **Freeze the checkout.** From the moment the job is loaded until it is
   removed, make no changes to this repo or its `.venv`: no `git pull`, no
   commits, no `pip install`, no edits to `config.toml` or the code. The job
   runs this checkout's code at each planned time, so a change would apply to
   some rounds and not others. Note the commit it runs:
   ```bash
   git rev-parse HEAD && git status --short   # status should print nothing
   ```
2. **Turn off automatic macOS updates.** System Settings, General, Software
   Update, then the (i) next to Automatic Updates. Turn off every switch there,
   including downloading updates, installing macOS updates, and installing
   Security Responses and system files. An update can restart the Mac in the
   middle of the run. Turn them back on after removal.
3. **Load the job by 11:00 local on December 23.**
   ```bash
   python tools/live/make_plist.py > ~/Library/LaunchAgents/local.feedhealth.poll.plist
   plutil -lint ~/Library/LaunchAgents/local.feedhealth.poll.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.feedhealth.poll.plist
   launchctl print gui/$(id -u)/local.feedhealth.poll | head -20
   ```
   Until round 1, every scheduled call writes `before round 1` to
   `data/live/launchd.log` and sends nothing. Check that the 12:00 and 18:00
   local calls on December 23 each wrote that pair of lines (times shown in
   UTC).
4. **Sleep test across 12:00 on December 23.** This checks that a planned
   time the Mac sleeps through still runs on wake, which the rehearsal could
   not test.
   - Use the 12:00 local planned time. Make sure `caffeinate` is not
     running and no `pmset` wake is set for that time (`pmset -g sched`).
   - About 10 minutes before, put the Mac to sleep (Apple menu, Sleep, or
     close the lid with no external display). Leave it asleep until at least
     15 minutes after the planned time.
   - Wake it, wait a minute, then check:
     ```bash
     tail -n 4 data/live/launchd.log
     pmset -g log | grep -E " (Sleep|Wake) " | tail -n 4
     ```
   - Pass: a new `fh poll --live at ...` line with a UTC time after you woke
     the Mac, followed by `before round 1`, and the pmset log shows a real
     Sleep then Wake around the planned time.
   - If the job wasn't loaded by 11:00, or no line appears: boot the job out
     (`launchctl bootout gui/$(id -u)/local.feedhealth.poll`) so round 1
     never runs, and report it. The run is not started late or moved.

## During the run (December 23 to 26)

- Keep the Mac plugged in. In System Settings, Battery, Options, turn on
  "Prevent automatic sleeping on power adapter when the display is off".
  Keep the lid open, or closed only with an external display attached.
- By 23:00 local on December 23, start this in a Terminal window and leave the
  window open:
  ```bash
  caffeinate -is -t 262800
  ```
  262800 seconds is 73 hours. Started at 23:00 on December 23, it runs to
  00:00 on December 27, past round 12's late limit (21:00 on December 26).
- Optional backup: wake the Mac 5 minutes before each round.
  ```bash
  for t in "12/23/26 23:55:00" "12/24/26 05:55:00" "12/24/26 11:55:00" "12/24/26 17:55:00" \
           "12/24/26 23:55:00" "12/25/26 05:55:00" "12/25/26 11:55:00" "12/25/26 17:55:00" \
           "12/25/26 23:55:00" "12/26/26 05:55:00" "12/26/26 11:55:00" "12/26/26 17:55:00"; do
    sudo pmset schedule wake "$t"
  done
  pmset -g sched
  ```
- After each planned time, `tail -n 3 data/live/launchd.log` should show
  `round N done`.
- Don't run `fh metrics --live` or `fh dashboard --live` during the run. They
  open the live database, and a poll that starts while it is open can fail to
  open it, which would lose that round.
- The checkout freeze still holds.

## Removal

Boot the job out only after the log shows round 12 is settled: either
`round 12 done`, or `round 12 recorded as missed`. If neither has appeared
by 00:15 local on December 27, leave the job loaded and report what the log
shows. Running `python -m fh poll --live` by hand is safe after 21:00 on
December 26: past round 12's late limit it sends no requests and only records
the miss.

```bash
grep -E "round 12 (done|recorded as missed)" data/live/launchd.log
launchctl bootout gui/$(id -u)/local.feedhealth.poll
rm ~/Library/LaunchAgents/local.feedhealth.poll.plist
pmset -g sched    # cancel each wake you set, one at a time:
sudo pmset schedule cancel wake "12/26/26 17:55:00"   # and so on for each listed
python -m fh metrics --live   # refuses if sample.json no longer matches its recorded hash
```

Keep the dump file in `~/projects/feedhealth-data/` and everything in
`data/live/` (the database, `sample.json`, the log) until the live metrics
are published and the owner has reviewed them. Don't delete, move or edit
any of it before then: the metrics check `sample.json` against its recorded
hash and the database against `sample.json`.

Cancel wakes one at a time: `pmset schedule cancelall` would also remove
scheduled events you set for other reasons. Then stop `caffeinate` (Ctrl-C in
its window, if it is still running), turn automatic updates back on, and the
checkout freeze ends.
