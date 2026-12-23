# Live run runbook

How to run the live poll described in [LIVE_PLAN.md](LIVE_PLAN.md) on a Mac.
The rules are in that file and in `config.toml`. This file is only the
operating steps.

All commands run from the repo with its virtual environment active:

```bash
cd ~/projects/feedhealth && source .venv/bin/activate
```

## How the job works

launchd starts `python -m fh poll --live` every 5 minutes
(`launch_check_seconds` in `config.toml`), and once as soon as the job is
loaded, which after a restart is at login. Each call writes two lines to
`data/live/launchd.log`: the time, then what it did. Before round 1 that is
`before round 1`; between rounds it is `round N already done`. A call runs a
round only when one is due and no more than 3 hours late, and runs it once.

## Times in the log are UTC

Every call writes a first line like
`fh poll --live at 2027-01-08T17:25:04+00:00`. That time is UTC, not local
time. To see each round's planned local time next to its UTC time:

```bash
python -c "from datetime import datetime; from fh import live; from fh.config import load_config; tz = datetime.now().astimezone().tzinfo; [print(n, t.astimezone(tz).strftime('%a %d %b %H:%M local'), t.strftime('%H:%M UTC')) for n, t in enumerate(live.planned_times(load_config().live, tz), 1)]"
```

To list real sleeps, wakes and restarts (a plain `grep Wake` also matches
apps' "Wake Lock" lines):

```bash
pmset -g log | grep -E "^[0-9-]+ [0-9:]+ [-+][0-9]+ (Sleep|Wake|DarkWake) " | tail -n 10
last reboot | head -3
```

## Before the run

The sample is drawn and recorded in LIVE_PLAN.md. `data/live/sample.json`
must not change: `fh metrics --live` checks it against the recorded hash and
writes nothing if it differs.

1. **Freeze the checkout.** From the moment the job is loaded until it is
   removed, make no changes to this repo or its `.venv`: no `git pull`, no
   commits, no `pip install`, no edits to `config.toml` or the code. The job
   runs this checkout's code every 5 minutes, so a change would apply to
   some rounds and not others. Note the commit it runs:
   ```bash
   git rev-parse HEAD && git status --short   # status should print nothing
   ```
2. **Turn off automatic macOS updates.** System Settings, General, Software
   Update, then the (i) next to Automatic Updates. Turn off every switch
   there, including downloading updates, installing macOS updates, and
   installing Security Responses and system files. An update can restart the
   Mac in the middle of the run. Turn them back on after removal.
3. **Load the job by 12:00 local on January 8.**
   ```bash
   python tools/live/make_plist.py > ~/Library/LaunchAgents/local.feedhealth.poll.plist
   plutil -lint ~/Library/LaunchAgents/local.feedhealth.poll.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.feedhealth.poll.plist
   launchctl print gui/$(id -u)/local.feedhealth.poll | grep -E "state|runs|last exit"
   tail -n 2 data/live/launchd.log
   ```
   Loading runs the first check at once, so the log shows a new
   `before round 1` without a kickstart. Don't kickstart the job. A new pair
   of lines should then appear every 5 minutes.
4. **Sleep test, passed by the end of January 9.** This checks that the job
   comes back on its own after a real sleep.
   - Make sure `caffeinate` is not running (`pgrep -l caffeinate` prints
     nothing) and no `pmset` wake is set in the next hour (`pmset -g sched`).
   - Put the Mac to sleep: Apple menu, Sleep, or close the lid with no
     external display. Don't shut it down. Leave it asleep for at least 30
     minutes.
   - Wake it, wait 6 minutes, then check:
     ```bash
     tail -n 4 data/live/launchd.log
     pmset -g log | grep -E "^[0-9-]+ [0-9:]+ [-+][0-9]+ (Sleep|Wake|DarkWake) " | tail -n 10
     last reboot | head -1
     ```
   - Pass: the power log shows a Sleep, then a Wake at least 30 minutes
     later, with no restart in between (`last reboot` shows an earlier
     boot); and the job log has a new `fh poll --live at ...` line with a
     UTC time after the Wake, followed by `before round 1`. Lines stamped
     while the Mac was asleep, from a dark wake, are fine.
5. **Restart test, passed by the end of January 9.** This checks that the
   job loads by itself at login, which failed before the December start.
   - Restart the Mac: Apple menu, Restart. Log in. Don't run any command
     that loads the job.
   - Wait 2 minutes, then check:
     ```bash
     last reboot | head -1
     launchctl print gui/$(id -u)/local.feedhealth.poll | grep -E "state|runs|last exit"
     tail -n 2 data/live/launchd.log
     ```
   - Pass: `last reboot` shows the restart; `launchctl print` finds the job
     (it does not say `Could not find service`); and the log has a new
     `fh poll --live at ...` line with a UTC time after you logged in,
     followed by `before round 1`.
   - If the job is missing, the test has failed: don't bootstrap it to make
     it pass. Check System Settings, General, Login Items & Extensions,
     Allow in the Background. macOS lists the job under the developer of the
     Python it runs (for a python.org install, Python Software Foundation),
     and if that entry is off it won't load the job at login, even though
     `launchctl bootstrap` works by hand. Turning it on also allows every
     other item under the same entry, so check what else is there first.
     Report it either way.
6. **If either test fails or isn't passed by the end of January 9,** boot
   the job out so round 1 never runs, and report it. The run is not started
   late or moved.
   ```bash
   launchctl bootout gui/$(id -u)/local.feedhealth.poll
   ```

## During the run (January 10 to 13)

- **No shutdown or restart during the run,** from 23:00 local on January 10
  until the job is removed. Don't use Shut Down or Restart, don't install
  updates, and don't let the battery run out.
- **If the Mac does shut down or restart anyway,** turn it on and log in as
  soon as you can. The job only runs while you are logged in. Then:
  ```bash
  launchctl print gui/$(id -u)/local.feedhealth.poll | grep -E "state|runs|last exit"
  tail -n 4 data/live/launchd.log
  ```
  If `launchctl print` says `Could not find service`, load it again:
  ```bash
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.feedhealth.poll.plist
  ```
  Loading runs a check at once. A round still within 3 hours of its planned
  time runs then; one past that is recorded as missed. A round that was
  running when the Mac went down stays recorded as started, is not run
  again, and counts as not finished. Note what happened and when, for the
  report.
- Keep the Mac plugged in. In System Settings, Battery, Options, turn on
  "Prevent automatic sleeping on power adapter when the display is off".
  Keep the lid open, or closed only with an external display attached.
- By 23:00 local on January 10, start `caffeinate` in the background and
  check that it holds the Mac awake:
  ```bash
  nohup caffeinate -is -t 302400 >/dev/null 2>&1 &
  pmset -g assertions | grep -i caffeinate
  ```
  302400 seconds is 84 hours. Started at 23:00 on January 10, it runs to
  11:00 on January 14, well past round 12's late limit (21:00 on
  January 13).
- Optional backup: wake the Mac 5 minutes before each round.
  ```bash
  for t in "01/10/27 23:55:00" "01/11/27 05:55:00" "01/11/27 11:55:00" "01/11/27 17:55:00" \
           "01/11/27 23:55:00" "01/12/27 05:55:00" "01/12/27 11:55:00" "01/12/27 17:55:00" \
           "01/12/27 23:55:00" "01/13/27 05:55:00" "01/13/27 11:55:00" "01/13/27 17:55:00"; do
    sudo pmset schedule wake "$t"
  done
  pmset -g sched
  ```
- Within a few minutes of each planned time, `grep "done" data/live/launchd.log | tail -n 1`
  should show `round N done`.
- Don't run `fh metrics --live` or `fh dashboard --live` during the run. They
  open the live database, and a check that starts while it is open can fail
  to open it. A failed check is retried 5 minutes later, but a round could
  still lose time.
- The checkout freeze still holds.

## Removal

Boot the job out only after the log shows round 12 is settled: either
`round 12 done`, or `round 12 recorded as missed`. A miss is recorded by the
first check after 21:00 local on January 13. If neither line has appeared by
21:30 on January 13, leave the job loaded and report what the log shows.

```bash
grep -E "round 12 (done|recorded as missed)" data/live/launchd.log
launchctl bootout gui/$(id -u)/local.feedhealth.poll
rm ~/Library/LaunchAgents/local.feedhealth.poll.plist
pmset -g sched    # cancel each wake you set, one at a time:
sudo pmset schedule cancel wake "01/13/27 17:55:00"   # and so on for each listed
pgrep -lf "caffeinate -is -t 302400"   # then: kill <that pid>
python -m fh metrics --live   # refuses if sample.json no longer matches its recorded hash
```

Keep the dump file in `~/projects/feedhealth-data/` and everything in
`data/live/` (the database, `sample.json`, the log) until the live metrics
are published and the owner has reviewed them. Don't delete, move or edit
any of it before then: the metrics check `sample.json` against its recorded
hash and the database against `sample.json`.

Cancel wakes one at a time: `pmset schedule cancelall` would also remove
scheduled events you set for other reasons. Stop only the `caffeinate`
started for the run, by its pid. Then turn automatic updates back on, and
the checkout freeze ends.
