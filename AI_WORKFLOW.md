# AI workflow log

This repo was built with Claude Code (an AI coding assistant) following a
written build prompt. The owner reviews and audits it, then rebuilds the core by
hand. This log is written during the build, phase by phase. It records what was
built, what the AI got wrong, and which test or review caught it.

## Phase 0: skeleton

Built: package skeleton, ignore rules, CI on Python 3.11 and 3.12, one import test.

Went wrong: nothing in this phase.

## Phase 1: registry and sample data

Built: config loader, DuckDB schema, fixture generator (14 synthetic feeds,
3 rounds, manifest with the expected check per feed), two catalogue snapshots,
catalogue ingest and diff, registry with active flag.

Went wrong:
- The fixture test that every URL uses a `.example` domain failed on the iTunes
  namespace URI, which is a required identifier, not a fetched host. The test
  was narrowed to skip `xmlns` declarations. Caught by the test itself.
- The AI committed the fixtures with that test failing. Its command piped
  `pytest` into `tail`, so the shell saw `tail`'s exit code (0) instead of
  pytest's. Caught by reading the test output after the commit. Fixed in a
  separate `fix:` commit rather than rewriting history. Since then pytest runs
  unpiped before every commit.
- First draft of the structure_changed fixture shifted every episode date in
  round 2 instead of keeping round 1's episodes. Caught on review of the
  generator before the first run.

## Phase 2: poller

Built: local fixture server (ETag, Last-Modified, 304, weak comparison,
If-None-Match wins over If-Modified-Since, forced status, Retry-After, delay),
conditional GET fetch with retries and Retry-After, per-host pacer, size cap,
round runner with a conditional arm that stores and a naive arm that only
measures, byte and hit-rate measurement, and a pytest guard that blocks any
connection outside loopback.

Went wrong:
- Server tests took 3.4 s because `serve_forever` polls for shutdown every
  0.5 s by default. Changed to 0.05 s. Caught by reading the test timing.
- Commit order: the fixture server test commit uses the network guard from
  `conftest.py`, which landed two commits later. Both were pushed together, so
  CI never saw the gap, but checking out that one commit alone would fail.
  Caught on review of `git log` before pushing.
- Otherwise no test failures in this phase. The tests were written against the
  rules in the build prompt, so a passing first run is only as good as those
  rules; the 304 logic follows RFC 9110 section 13.2.2.

## Phase 3: parser and quarantine

Built: strict RSS parser (no entities, no DTD, no network, size cap),
feed-level checks (UNPARSEABLE, STRUCTURE_CHANGED against the last accepted
structure), episode-level checks (MISSING_GUID, BAD_DATE, MISSING_ENCLOSURE,
DUPLICATE_GUID) with a primary code plus the rest, internal episode_id with
GUID history, churn matching by enclosure without query string and then by
title plus UTC day, and a guard against shared enclosure URLs.

Went wrong:
- The raw-payload test expected a quarantined item's XML to start with
  `<item>`. lxml serializes a lone element with its in-scope namespace
  declarations (`<item xmlns:itunes=...>`), which is correct and keeps the
  snippet parseable on its own. The test was wrong, not the code; the check
  became `startswith(b"<item")`. Caught by the test run.
- Phase 2's poller tests serve bodies like `b"x"`, which now go to quarantine
  as UNPARSEABLE. Those tests only check fetch outcomes, so they still pass and
  are still correct. Noted so nobody reads them as parser tests.
- Design call to review: when two different items share a GUID, both are
  quarantined, since we can't tell which one owns it. An exact repeat of the
  same item is treated as one item, not a conflict.

## Phase 4: health engine

Built: cadence learned as the median of recent gaps with a one-day floor,
freshness on the open gap (FRESH, STALE, DEAD with a 45-day dead floor),
cadence breaks on closed gaps inside a 180-day window with a season-change
note, recent GUID churn, a `checks_tripped` list per feed, and `fh demo`
running all three rounds offline.

Went wrong:
- The first draft of `cadence_breaks` sorted `(pub_date, season)` tuples.
  Two episodes with the same timestamp would then compare their seasons, and
  `None < 2` raises TypeError. Caught on review before the first run; fixed
  to sort on the date alone, and a test covers it.
- Planned commit split (freshness, then breaks and churn) was not followed:
  the engine was written as one file. Committed as one rather than faking the
  split.
- To check the boundary tests were not vacuous, each threshold comparison was
  flipped (`>` to `>=` and back) one at a time. All five mutations made a test
  fail. Not committed; it's a one-off check.
- Every fixture tripped exactly its own check on the first demo run.

## Gate 1 review and Phase 5: decisions and dashboard

Built: decision rules with an evidence list per call (check, observed,
threshold, dates, and whether history is current or last known), the
previous rated call shown on NOT_RATED rows, expected decisions in the
manifest written before `decide.py`, and a static, escaped HTML dashboard.

Went wrong:
- The owner's Gate 1 review asked three questions about state carried over
  a 304. Tests were written for each before any fix:
  - GUID churn after the new GUIDs are stored: already correct. Churn rows
    keep the as_of that saw them and count until the window runs out. Tests
    pin it.
  - Quarantined-episode count after a 304: already carried over.
  - An episode quarantined for a future date stayed quarantined for as long
    as the feed returned 304, because a 304 skipped every check. Under the
    zero-quarantine PROMOTE rule, a show with one pre-scheduled episode could
    never be promoted. Real bug, missed by the AI in Phase 3 and Phase 4.
    Fixed in `fix: recheck future-dated episodes after a 304`.
  - A quarantined feed's freshness came from the last accepted payload with
    nothing to say so, so structure_changed read as FRESH. Same gap for a
    failed fetch. Missed by the AI; fixed in
    `fix: label history from before quarantine as last known`.
  Caught by the owner's review, not by the AI. Each new test was run against
  the unfixed code first and failed (2 for the recheck, 3 for last known).
  The failing tests went into the same commit as their fix, so no pushed
  commit is red.
- The recheck parses the stored payload during a 304 round, which would have
  made `parses_skipped` overcount. Spotted while writing the fix; `poll_log`
  now marks rechecks and the metric leaves them out.
- Every fixture got its expected decision on the first run of `decide.py`.

## Phase 6: metrics and docs

Built: `metrics.json` (feeds polled, both hit rates, bytes for both arms
with and without round 1, parses skipped, quarantine rows by reason, SLA
breaches by feed, decisions by outcome, feeds kept from PROMOTE only by
quarantined episodes), a CI step that reruns the demo and fails if
`metrics.json` changes, README numbers and thresholds between markers that a
test checks against the metrics file and `config.toml`, a test that the
README's sample output is the real demo output, and `DATA_TERMS.md`.

Went wrong:
- The AI's first README draft wrote "PROMOTE, RENEW, DROP or NOT_RATED" in
  the intro: RENEW without its flags, against the Gate 1 rule. Caught by the
  README test written for that rule, on its first run.
- podcastindex.org returned HTTP 403 to the automated fetch, so the terms
  were read from Podcast Index's own GitHub copy (v2.0) instead. DATA_TERMS
  says so, and lists what could not be confirmed (a named license on the
  dump, attribution, the datasets page). Not written from memory.
- Commit order differs from the build prompt's list: the README went in
  before the README test, because the test needs the markers to exist and
  every pushed commit should pass.
- Clean clone: cloned, followed the README, ran demo, dashboard, metrics and
  pytest. All passed and `metrics.json` was unchanged. The offline rerun used
  a macOS `sandbox-exec` profile that denies all outbound network except
  loopback, after a control request to a public site failed inside it. That
  is not the same as turning Wi-Fi off; the owner can repeat it that way.

## Gate 3 preparation: live mode

Built: the sampling and measurement rules and the seed, committed and pushed
before anything was downloaded (`docs: fix live sampling and measurement
rules before the draw`); bytes compared only over valid pairs with exclusions
counted by reason; arm order alternating by round; `fh sample` (read-only on
the dump, stops if a mapped column is missing or a pool is too small);
`fh poll --live` (one round per call, late and missed rounds by rule, one run
per database); `fh metrics --live` (groups never pooled, headline from active
only and only after nine rounds, refuses to write if a sampled feed would be
named); and a launchd job generator.

Went wrong:
- The first draft of the live group measures dropped unfinished rounds by
  creating temp tables with the same names as the real ones. That works only
  if DuckDB resolves temp tables first, which nothing checked. Replaced with an
  explicit run scope in the metrics queries before committing. Caught on
  review of the AI's own code.
- A live test expected one UNPARSEABLE quarantine row for a feed polled four
  times. That feed sends no validator, so each round is a new 200 payload and
  is quarantined again: four rows. The test was wrong, not the code. Caught by
  the test run.
- The first README live section typed the plan's numbers by hand (80, 20,
  9 of 12, 180 days). They now sit between config markers, so the README test
  checks them. Caught on review before the commit.
- A smoke run of `fh poll --live` with no sample created an empty live
  database before checking for the sample. Reordered so nothing is created
  without one; the stray files were git-ignored and were deleted.
- Demo byte totals dropped by 15 bytes when the valid-pair rule landed: the
  three 404 bodies are now excluded. Expected, and the README was refreshed
  from the metrics file.

Rehearsal: real launchd, against the local fixture server, with a 5-round
schedule 3 minutes apart and a 90-second late limit. Sleep was simulated by
unloading the job and loading it again. Rounds 1, 2 and 5 ran on time,
round 3 ran 60 seconds late, round 4 was recorded as missed and sent no
requests. Two limits of the rehearsal: it used a 20-second `StartInterval`
trigger, not the calendar trigger the real job uses, and the arm order
follows the round number, so with round 4 missed, rounds 3 and 5 both sent
the conditional request first.

## Gate 3 review: bugs found by outside review

The owner reviewed the Gate 3 work before accepting the rehearsal. These bugs
were caught by that outside review, not by the tests or by the rehearsal.
The tests passed and the rehearsal ran clean with every one of them in the
code. Each fix went in with a test that failed first.

- **A bad URL could end a round.** `fetch()` raised on URLs that httpx or
  `urlsplit` can't handle: an unclosed `[`, an out-of-range port, IDNA
  errors, control characters. The host pacer raised on an unclosed `[`
  before `fetch()` even ran, so live pacing made it worse. One such URL in
  the sample would have stopped the round for every feed after it. Now
  FETCH_FAILED with INVALID_URL, and any other error on one feed is recorded
  as UNEXPECTED_ERROR and the round goes on. Since the round now catches
  every exception, the test network guard also fails a test at teardown if
  it blocked anything, so a swallowed block can't pass quietly.
- **An unparseable URL could stop the draw.** `normalize_url()` raised on
  the same kind of URL, which would have ended `fh sample` on one bad row
  in the dump. It now keys on the raw URL and counts these.
- **Missed rounds were undercounted.** A round counted as missed only if a
  later poll recorded it. If the Mac slept through the end of the run, the
  metrics would have reported fewer misses than happened, and could call
  the run complete while rounds were still due. Metrics now take the
  current time and give every planned round a status.
- **No total time limit.** httpx's timeout is per read, so a server sending
  a byte every few seconds could hold the round as long as it liked. Added
  a 120-second limit per request, its own failure reason, tested with a
  slow-drip server. It is checked between chunks; the README states what
  it doesn't cover.
- **A rule that let broken dates in.** Any newest episode after the dump
  date counted as active, however far ahead. Corrected before the draw to
  at most 1 day after, in its own commit, with LIVE_PLAN.md recording the
  change.
- **The runbook was wrong in five places.** It said to boot the job out
  after the last planned time rather than after round 12 was settled; its
  `caffeinate` time was too short for round 12's late limit; it implied the
  log shows local times, when it shows UTC; and it left out freezing the
  checkout and turning off automatic macOS updates. The corrected steps are
  in LIVE_RUNBOOK.md, with a real sleep test on January 9.

Found while fixing these, not by the review:
- The launchd job's output was block-buffered, so a round killed partway
  would have left nothing in the log. The job now runs `python -u`, with the
  first tests for the plist generator.
- `fh sample` printed pool sizes only after drawing, but the agreed order is
  mapping, then pool sizes, then the draw. Added `--counts`.

Why the rehearsal missed them: it used the fixture server's well-formed
URLs, fast responses, and a schedule where a poll call always ran after
each round. None of these bugs show up under those conditions.

## Live run: download, draw, and the stopped December start

These notes were kept outside the repo while the checkout was frozen and
moved here when the freeze was lifted.

- **First schedule change.** The owner moved the run to 2026-12-24 through
  2026-12-26 before any download or draw (`afb78cc`). README, LIVE_PLAN.md
  and the runbook followed, with a README test that failed if a live number
  sat without a Christmas caveat.
- **Download, 2026-12-22.** The dump was 1,863,026,562 bytes, Last-Modified
  Sat, 19 Dec 2026 23:30:21 GMT. The first attempt was cut off by an HTTP/2
  stream reset at 107 MB (curl exit 92). The resume script then stopped on
  its first check because of the AI's own bug: it compared the
  Last-Modified header case-sensitively, and HTTP/1.1 returns it
  capitalised. Fixed, then the download was resumed with byte ranges over
  HTTP/1.1, after checking each time that Last-Modified was unchanged. The
  MD5 matched the server's published value. The archive held one file and
  was listed before it was extracted.
- **Dump findings,** none of which changed a rule: dead is 0 on every row;
  no newest date is later than the dump; some rows carry the index's
  `duplicateOf` and most of those pass our rules (counts in LIVE_PLAN.md).
  These were counted with a read-only query in the scratchpad, not by repo
  code.
- **The draw.** The sample was drawn once (`bc5884f`) and record-sample was
  run. Before committing, the added text was checked against all 100 drawn
  URLs, their ids as whole words, and their dump titles: no hits.
- **Judgement calls left for review.** The record's count table is in
  alphabetical order, because `sample.json` is written with sorted keys; it
  was left as generated, not hand-edited. The dump-finding counts were first
  typed into the README from the probe output. That broke the README's
  number rule, which the marker test didn't cover; see below.

### The December start was stopped

The job was loaded the evening before the planned sleep test, running
`bc5884f`, and ran twice, both times before round 1, which sends nothing.
The next morning there were no log lines for the next two planned times.

- **Caught by outside review, then corrected by evidence.** The reviewer
  first called this a failed sleep test. The AI's evidence showed the Mac
  had been off, not asleep: the login records show a shutdown shortly after
  the last logged call and a boot the next afternoon; the power log has no
  sleep or wake in between; and the system log shows Shut Down chosen from
  the menu and confirmed two seconds later. So the sleep test never ran.
- **The job didn't come back after the restart.** It was not loaded after
  login, and nobody had booted it out. The system log shows why: at login,
  macOS Background Task Management refused it ("Legacy job is not allowed
  to launch"). Its own entry was allowed, but the effective setting came
  from the entry for the developer of the Python it runs, which was off.
  Loading it by hand with `launchctl bootstrap` had worked the evening
  before, so that path appears not to apply the same check; that part is
  inferred, not shown in the log.
- **The AI's own mistakes in the investigation.** Its first searches of the
  system log ran zsh's builtin `log` instead of `/usr/bin/log`, returned
  nothing, and it reported that the log had nothing about the shutdown.
  That was wrong, and was corrected once the real tool was used. It also
  missed in the first report that the reviewer's suggested `pmset` grep
  matches apps' "Wake Lock" lines; the runbook now uses a pattern that
  matches only real sleep and wake events.
- **What changed.** The owner moved the run to 2027-01-11 through
  2027-01-13, after the draw and before any request, without redrawing.
  The launchd job now checks every 5 minutes and at load instead of once at
  each planned time (`56c06fd`), so a sleep, a restart or a late login
  inside the late limit no longer costs a round. The Christmas caveat was
  replaced by one saying the run is two weeks after the holidays
  (`b44fa7e`). The hand-typed dump counts left the README, with a test
  against any comma-grouped count outside a marker (`9a44e5c`). The
  runbook gained a sleep test and a restart test, both to pass by
  January 9, and steps for a shutdown during the run (`3424a78`).
