# Live run plan

Written and committed before the Podcast Index dump is downloaded and before
the sample is drawn. The numbers below live in `config.toml` under `[live]`;
this file explains them. If a rule has to change after this commit, the run
stops and the change is agreed and committed first.

## What the sample is

A random sample of feeds from the Podcast Index, not a real network's
catalogue. Results describe that sample only.

## Sampling rules

Applied to the dump in this order. The count left after each step is
reported.

1. **Dump date.** The UTC date in the download's `Last-Modified` header. If
   the header is missing, the UTC date of the download. Recorded with the
   file's SHA-256.
2. **Pool.** Keep entries with an `http` or `https` feed URL, at least one
   episode, and a newest enclosure URL that is not empty. This removes
   directories, blogs and empty feeds.
3. **Dead.** Drop entries the index flags as dead. Shows that only stopped
   publishing are not dropped: they can still come out STALE, DEAD or DROP.
4. **Duplicates.** Two entries are the same feed if their URLs match after
   lowercasing the scheme and host and removing the fragment and any trailing
   slash, or if they share a non-empty podcast GUID. The lowest id is kept.
   A URL that can't be parsed is compared as written, after stripping
   spaces. How many were seen and how many were kept is reported; a drawn
   one stays in the sample and is logged as FETCH_FAILED with INVALID_URL.
5. **Split.** Active: newest episode on or after the dump date minus
   `active_days` (90), and no more than `active_future_days` (1) after the
   dump date. In UTC, with dump date D: from D minus 90 days at 00:00, up to
   but not including D + 2 days at 00:00, so an episode dated any time on the
   day after D is active. How many active feeds have a newest episode after
   D is reported. Dormant: everything else, including entries with no
   readable newest episode date and entries dated further ahead; both counts
   are reported.

   *Corrected before the draw.* The first version of this rule counted every
   newest episode after the dump date as active, however far ahead. A date
   years in the future is more likely a broken date than a maintained feed,
   so the allowance is now 1 day. No dump had been downloaded and no sample
   drawn when this changed.
6. **Draw.** Each group sorted by id. One `random.Random(seed)` with seed
   20270104 draws `active_count` (80) from active, then `dormant_count` (20)
   from dormant.
7. **No replacements.** A drawn feed that fails, 404s, or turns out not to be
   a podcast stays in the sample and is reported as FETCH_FAILED or
   quarantined.

Column names are matched to the dump's schema after the download and shown
for approval before the draw. The rules above do not change to fit them.

## Schedule

- Round 1 at 2027-01-11 00:00 in the polling machine's local time, then every
  6 hours: 12 rounds, ending 2027-01-13 18:00 local.
- *First schedule change, before the draw.* The run was planned to start on
  2027-01-11. The owner moved it to 2026-12-24 to finish sooner, before any
  dump was downloaded or any sample drawn.
- *Second schedule change, after the draw and before any request.* The
  owner moved the run back to 2027-01-11. The checks the day before the
  December start failed: the Mac was shut down overnight, so the planned
  sleep test never ran, and after the restart macOS did not load the job at
  login. Starting the next day would have meant a run that could not survive
  a sleep or a restart. The new date leaves time for a real sleep test and a
  restart test first, with the job changed to check every 5 minutes and at
  login (below). No request had been sent to any feed: the job had only run
  before round 1, which sends nothing.
- *What did not change.* The sample was not redrawn and `sample.json` was not
  touched. Active and dormant were set from the 2026-12-19 dump, so by
  round 1 that split is more than three weeks old: active means a newest
  episode within 90 days before December 19, 2026. Some active feeds will
  have gone quiet since and some dormant ones may have started again. The
  interval, number of rounds, seed, sample sizes and measurement rules are
  unchanged. The run falls about two weeks after the Christmas and New Year
  holidays, when some shows may still be on a break; that can raise the
  savings, and every published live number says so.
- *A later run.* If the run is repeated later, it uses its own live database
  and both runs are reported, each on its own. They are never combined.
- Each round runs both arms. The arm that goes first alternates: odd rounds
  conditional first, even rounds naive first. For each feed, its two requests
  are sent back to back. Odd rounds fall at 00:00 and 12:00 local and even
  rounds at 06:00 and 18:00, so arm order and time of day can't be
  separated. The order follows the round number even after a missed round.
- **Late and missed rounds.** A round may start up to `late_tolerance_hours`
  (3) after its planned time; it then runs with its real start time as
  `as_of`, and the delay is recorded. A round not started by then is recorded
  as missed and never run. Starting a later round marks any earlier unrun
  rounds as missed. Nothing runs before round 1 or after round 12.
- **How rounds are started.** launchd starts `fh poll --live` every
  `launch_check_seconds` (300) and once when the job is loaded, which after a
  restart is at login. Each call runs the round that is due, if any, under
  the rule above; most calls do nothing. While the Mac is awake a round
  starts within 5 minutes of its planned time. After a sleep it starts at
  the first check after waking, and after a restart when the owner logs in,
  if that is within the late limit. While the Mac is off, or nobody is
  logged in, nothing runs.

  *Changed after the draw, before any request.* The job first used a
  calendar trigger that fired once at each planned time. If the Mac was off
  at that moment, or the job wasn't loaded, the round was lost even when the
  Mac was back well inside the late limit.

## Measurement rules

- **Pairs.** Bytes are compared only for feed-rounds where both arms got a
  complete, valid response: 200 or 304 in the conditional arm, 200 in the
  naive arm. Every excluded pair is counted by arm and reason (timeout, HTTP
  status, over the 10 MB cap, over the 120 s total time limit, invalid URL,
  connection error, unexpected error).
- **Groups.** Every live measure is reported for active and dormant
  separately. They are never pooled. The headline savings number comes from
  the active group only.
- **Completeness.** A headline is published only if at least
  `min_complete_rounds` (9) of 12 rounds complete. Otherwise the run is
  reported as incomplete, with no headline, and a full rerun is a decision for
  the owner. Rounds from two runs are never combined: one run is one database.
- **Sample record.** After the draw and before the job is loaded, the dump
  date, the dump's SHA-256, the count left after each step and the SHA-256
  of `data/live/sample.json` are added to the end of this file by
  `python -m fh record-sample` and committed. No show names, feed URLs or
  feed ids. `fh metrics --live` refuses to write anything unless
  `sample.json` still matches the recorded hash and the live database holds
  the same feed ids, URLs and groups as `sample.json`.
- **What is published.** Counts and rates only. No show names, feed URLs or
  per-feed results go in the repo. The live database, the sample list and raw
  payloads stay in `data/live/`, which is git-ignored. Run dates are published
  as dates, without times.

## Dump findings

Found when the dump was checked, before the draw. None of them changed a
rule; the sample was drawn with the rules above as written.

- **The dead step removed 0 feeds.** The `dead` column is 0 on every one of
  the 4,795,513 rows, so step 3 drops nothing. Dead and broken feeds stay in
  the pools, mostly in dormant, and will show up as FETCH_FAILED.
- **No newest date is later than the dump.** The latest `newestItemPubdate`
  is 2026-12-19 23:22 UTC, so the dump appears to cap dates at its build
  time. The 1-day allowance in step 5 never applied: both future-date counts
  are 0.
- **The index flags duplicates our rule doesn't read.** 5,000 rows carry the
  id of another row in `duplicateOf`. Step 4 matches on URL and GUID only,
  and 4,453 of those 5,000 rows pass every rule (1,624 active, 2,829
  dormant). For 261 of them the row they point to is also in a pool.
  Counted with a read-only query on the dump, not by `fh sample`.

<!-- sample-record -->
## Sample record

Written by `python -m fh record-sample` from `data/live/sample.json` after
the draw, and committed before the job was loaded. Counts only: no show
names, feed URLs or feed ids.

- Dump date: 2026-12-19
- Dump SHA-256: `e85ce893734602f87e54238a693f7827c31d1031daf7a1364bbb21bbe7b84b57`
- Sample file SHA-256: `6adc1c2df107102def1f33ba4bc6800d28e432da8d86f57f4fd5a7f92bd5b0cf`
- Seed: 20270104
- Drawn: 80 active, 20 dormant

| Step | Count |
|---|---:|
| `active_pool` | 434,147 |
| `active_with_newest_after_dump_date` | 0 |
| `dead` | 0 |
| `dormant_pool` | 4,095,801 |
| `dormant_with_newest_too_far_ahead` | 0 |
| `dormant_with_no_newest_date` | 29,462 |
| `duplicates` | 26,424 |
| `left_out_by_pool_rules` | 239,141 |
| `rows_in_dump` | 4,795,513 |
| `unparseable_urls_kept` | 0 |
| `unparseable_urls_seen` | 0 |

<!-- /sample-record -->
