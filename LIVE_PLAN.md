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

- Round 1 at 2026-12-24 00:00 in the polling machine's local time, then every
  6 hours: 12 rounds, ending 2026-12-26 18:00 local.
- *Schedule change, before the draw.* The run was planned to start on
  2027-01-11. The owner moved it to 2026-12-24 to finish sooner, before any
  dump was downloaded or any sample drawn. The interval, number of rounds,
  seed, sample sizes and measurement rules did not change. The run now falls
  over Christmas, when fewer new episodes may be published; that can raise
  the savings, and every published live number says so.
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
- If the Mac is asleep at a planned time, launchd runs the job on wake, and
  the rule above decides whether that is a late round or a missed one. If it
  is off, nothing runs.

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
