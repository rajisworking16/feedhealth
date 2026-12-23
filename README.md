# FeedHealth

Status: built, awaiting audit.

A Python and DuckDB pipeline that checks podcast feed health (freshness,
cadence breaks, dead feeds, GUID churn) and turns it into one call per feed:
PROMOTE, DROP, NOT_RATED, or RENEW with WATCH flags. Each call carries its evidence.

## What it does

- Polls RSS feeds with conditional GET (ETag and Last-Modified), and runs a
  naive arm (a full GET every time) over the same feeds to measure what
  conditional GET saves.
- Parses each feed strictly and sends anything malformed or drifted to
  quarantine with a reason code and the raw payload. Nothing is dropped
  silently.
- Tracks episodes by an internal id, so a host that changes every GUID does
  not create a duplicate of every episode. GUID changes are recorded as churn.
- Checks freshness against a cadence learned from each feed, finds cadence
  breaks, and records GUID churn.
- Makes one call per feed, by fixed rules in `config.toml`. No model or LLM
  is in the decision path.

Feed health measures reliability, not audience. There is no download data
here. Whether feed health moves before downloads do is a hypothesis this
project does not test.

## Run the demo

The demo needs no keys and no internet. It serves synthetic feeds from a local
server on 127.0.0.1 and runs the full pipeline over three rounds.

Needs Python 3.11 or newer.

```bash
git clone https://github.com/rajisworking16/feedhealth.git
cd feedhealth
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

python -m fh demo        # full pipeline on the sample feeds
python -m fh dashboard   # writes reports/dashboard.html from the demo run
python -m fh metrics     # reruns the demo and writes reports/metrics.json
pytest -q
```

Each `demo` starts from a new database (`data/demo.duckdb`), so reruns give
the same tables and the same `metrics.json`.

## Sample output

`python -m fh demo` prints the last round's calls:

<!-- demo-output -->
```
Demo finished: 3 rounds. Calls as of 2026-12-03T12:00:00Z (demo-r3).
Demo data is synthetic. These calls show the rules working, not a result.

feed                 call                                   freshness                open gap d
bad_episodes         RENEW, WATCH: EPISODES_QUARANTINED     FRESH                           3.1
cadence_break        RENEW, WATCH: CADENCE_BREAK            FRESH                           3.1
completed            NOT_RATED: SHOW_COMPLETE               FRESH                           3.1
dead                 DROP: DEAD                             DEAD                           93.1
fetch_fails          NOT_RATED: FETCH_FAILED                                                   
guid_churn           RENEW, WATCH: GUID_CHURN               FRESH                           3.1
healthy_daily        PROMOTE                                FRESH                           0.2
healthy_weekly       PROMOTE                                FRESH                           3.1
ignores_conditional  PROMOTE                                FRESH                           4.1
no_validators        PROMOTE                                FRESH                           3.1
short_history        NOT_RATED: SHORT_HISTORY                                                  
stale                RENEW, WATCH: STALE                    STALE                          21.1
structure_changed    NOT_RATED: QUARANTINED                 FRESH (last known)              3.1
                       previous: PROMOTE as of 2026-12-01
unparseable          NOT_RATED: QUARANTINED                                                    
```
<!-- /demo-output -->

## How it works

1. **Catalogue.** Two catalogue snapshots are loaded and diffed (new,
   vanished, URL changed). Feeds in the latest snapshot are active.
2. **Poll.** One request per feed per round with the saved validators, sent
   back exactly as received (weak `W/` ETags included). A 304 skips parsing
   but not the health checks, since a feed can go stale without changing.
   New validators are saved in the same transaction as the payload's result,
   so a failed store can never leave a validator that hides an update. Hosts
   get one request at a time with a delay, timeouts, backoff, and
   `Retry-After` respected on 429 and 503.
3. **Parse and quarantine.** lxml in strict mode, with entity resolution,
   DTDs and network access turned off and a size cap. Feed-level problems
   quarantine the whole payload; episode-level problems quarantine only that
   episode.
4. **Episodes.** Matched by GUID, then by enclosure URL without its query
   string, then by title plus publish day. A match by the fallbacks is GUID
   churn. Episodes that drop out of a feed are kept.
5. **Health.** Every check takes an `as_of` time; nothing reads the clock.
   Cadence is the median gap between recent episodes. Freshness looks at the
   open gap (last episode to `as_of`) and gives exactly one of FRESH, STALE or
   DEAD. Cadence breaks look only at closed gaps between past episodes.
6. **Decide.** One call per feed, with an evidence list.
7. **Report.** `metrics.json` and a static HTML dashboard.

Two details that carry state across rounds:

- An episode dated after `as_of` is quarantined as BAD_DATE. The last
  accepted payload is kept, and once `as_of` passes that date the episode is
  judged again, even if the feed only ever returns 304.
- When a feed is quarantined or its fetch fails, its freshness, breaks and
  churn come from the last accepted payload. They are labelled "last known"
  with that payload's date, never shown as current.

### Quarantine reason codes

| Code | Level | Trigger |
|---|---|---|
| `UNPARSEABLE` | feed | Not well-formed XML, or not an RSS feed (for example an HTML page with status 200) |
| `STRUCTURE_CHANGED` | feed | Format changed, or a required field the last accepted payload had is missing from most items |
| `MISSING_GUID` | episode | No GUID, or an empty one |
| `BAD_DATE` | episode | Publish date missing, unreadable, or later than `as_of` |
| `MISSING_ENCLOSURE` | episode | No enclosure URL |
| `DUPLICATE_GUID` | episode | Two different episodes in one payload share a GUID |

An episode that fails several checks keeps the first in this order as its
primary code and lists the rest. New optional tags are not a structure change.
A feed leaves quarantine when a later payload matches the last accepted
structure.

## Decisions

First matching rule wins:

1. **NOT_RATED** if the fetch failed, the feed is quarantined, the show is
   marked complete, or the history is too short. Every reason that applies
   is listed, in that order.
2. **DROP** if freshness is DEAD.
3. **PROMOTE** if freshness is FRESH, with no cadence break and no GUID
   churn in the recent window, and no more quarantined episodes in the last
   accepted payload than `max_quarantined_episodes`.
4. **RENEW, WATCH:** otherwise, with every problem found named as a flag:
   STALE, CADENCE_BREAK, GUID_CHURN, EPISODES_QUARANTINED.

One GUID churn event blocks PROMOTE for the whole recent window:
<!-- c:health.recent_window_days -->180<!-- /c --> days from `as_of`, the same
window cadence breaks use. A cadence break that lines up with a new season
also blocks PROMOTE; the season note goes in the evidence. Both are judgement
calls: a host migration months ago may say little about the show today.

What the calls mean:

- **PROMOTE**: dependable enough to put promotion behind. It does not mean
  popular.
- **RENEW, WATCH: ...**: no reliability reason to drop. It is not an
  endorsement, and the call is never written without its flags.
- **DROP**: a candidate to drop. A person confirms with the producer first.
- **NOT_RATED**: what we have can't support a call. Our own failed fetch
  never makes a show look stale or dead. If the feed was rated before, that
  call is shown as previous, with its date, never as current.

Each call stores its evidence: the check, the observed value, the threshold,
the dates, and whether the history behind it is current or last known.

## Rules and thresholds

Every rule and threshold lives in `config.toml`. These are starting judgement
calls, not values learned from data.

| Setting | Value | Meaning |
|---|---|---|
| `health.min_episodes` | <!-- c:health.min_episodes -->5<!-- /c --> | Fewer accepted episodes than this is SHORT_HISTORY |
| `health.cadence_window` | <!-- c:health.cadence_window -->12<!-- /c --> | Cadence is learned from this many most recent episodes |
| `health.cadence_floor_days` | <!-- c:health.cadence_floor_days -->1.0<!-- /c --> | Cadence never goes below this, so batch releases don't give zero |
| `health.stale_multiplier` | <!-- c:health.stale_multiplier -->2.0<!-- /c --> | Open gap over this times cadence is STALE |
| `health.dead_multiplier` | <!-- c:health.dead_multiplier -->6.0<!-- /c --> | Open gap over this times cadence, and over `dead_min_days`, is DEAD |
| `health.dead_min_days` | <!-- c:health.dead_min_days -->45.0<!-- /c --> | Floor on the dead limit, so a daily show isn't dead after a quiet week |
| `health.break_multiplier` | <!-- c:health.break_multiplier -->3.0<!-- /c --> | A closed gap over this times cadence is a cadence break |
| `health.recent_window_days` | <!-- c:health.recent_window_days -->180<!-- /c --> | Breaks and GUID churn count only inside this many days before `as_of` |
| `decide.max_quarantined_episodes` | <!-- c:decide.max_quarantined_episodes -->0<!-- /c --> | PROMOTE allows at most this many quarantined episodes in the last accepted payload |
| `quarantine.structure_missing_share` | <!-- c:quarantine.structure_missing_share -->0.5<!-- /c --> | A required field missing from more than this share of items is STRUCTURE_CHANGED |
| `poller.timeout_seconds` | <!-- c:poller.timeout_seconds -->10.0<!-- /c --> | Connect, and each read or write |
| `poller.request_time_limit_seconds` | <!-- c:poller.request_time_limit_seconds -->120.0<!-- /c --> | Whole request, so a slow drip can't run on; not retried |
| `poller.max_response_bytes` | <!-- c:poller.max_response_bytes -->10000000<!-- /c --> | Larger payloads are refused |
| `poller.max_retries` | <!-- c:poller.max_retries -->2<!-- /c --> | Retries on timeouts, connection errors, 429, 500, 502, 503 and 504 |
| `poller.backoff_seconds` | <!-- c:poller.backoff_seconds -->2.0<!-- /c --> | Base backoff between retries |
| `poller.max_retry_after_seconds` | <!-- c:poller.max_retry_after_seconds -->120<!-- /c --> | A longer `Retry-After` gives up for the round |
| `pacing.live.host_delay_seconds` | <!-- c:pacing.live.host_delay_seconds -->5.0<!-- /c --> | Gap between requests to one host in live runs |
| `live.seed` | <!-- c:live.seed -->20270104<!-- /c --> | Random seed for the live sample, fixed before the draw |
| `live.active_days` | <!-- c:live.active_days -->90<!-- /c --> | Active: newest episode within this many days before the dump's date |
| `live.active_future_days` | <!-- c:live.active_future_days -->1<!-- /c --> | ...or no more than this many days after it; later is dormant |
| `live.active_count` | <!-- c:live.active_count -->80<!-- /c --> | Active feeds drawn |
| `live.dormant_count` | <!-- c:live.dormant_count -->20<!-- /c --> | Dormant feeds drawn |
| `live.interval_hours` | <!-- c:live.interval_hours -->6<!-- /c --> | Hours between live rounds |
| `live.rounds` | <!-- c:live.rounds -->12<!-- /c --> | Live rounds planned |
| `live.late_tolerance_hours` | <!-- c:live.late_tolerance_hours -->3<!-- /c --> | A round starting later than this is missed, not run |
| `live.min_complete_rounds` | <!-- c:live.min_complete_rounds -->9<!-- /c --> | Fewer finished rounds: the run is incomplete and has no headline |

All limits are exclusive: a value exactly at a limit does not trip it.

## Demo metrics

**Demo numbers are not a result.** They come from synthetic fixtures, and
they depend on which fixtures change between rounds. They show the pipeline
working. Source: `reports/metrics.json`, written by `python -m fh metrics`.

| Measure | Demo |
|---|---|
| Feeds polled | <!-- m:demo.feeds_polled -->14<!-- /m --> |
| Rounds | <!-- m:demo.rounds -->3<!-- /m --> |
| Requests, conditional arm | <!-- m:demo.requests_conditional -->42<!-- /m --> |
| Requests, naive arm | <!-- m:demo.requests_naive -->42<!-- /m --> |
| Requests that sent a validator | <!-- m:demo.requests_with_validator -->24<!-- /m --> |
| 304 responses | <!-- m:demo.not_modified_304 -->18<!-- /m --> |
| Hit rate, 304s over requests with a validator | <!-- m:demo.hit_rate_of_requests_with_validator -->75.0%<!-- /m --> |
| Hit rate, 304s over all requests | <!-- m:demo.hit_rate_of_all_requests -->42.9%<!-- /m --> |
| Parses skipped | <!-- m:demo.parses_skipped -->18<!-- /m --> |
| Feed-rounds compared for bytes | <!-- m:demo.byte_pairs_compared -->39<!-- /m --> |
| Feed-rounds left out of the byte comparison | <!-- m:demo.byte_pairs_excluded -->3<!-- /m --> |
| Body bytes, conditional arm | <!-- m:demo.bytes_conditional -->75,251<!-- /m --> |
| Body bytes, naive arm | <!-- m:demo.bytes_naive -->134,873<!-- /m --> |
| Bytes saved | <!-- m:demo.bytes_saved_share -->44.2%<!-- /m --> |
| Bytes saved, leaving out round 1 | <!-- m:demo.bytes_saved_share_after_first_round -->66.4%<!-- /m --> |
| Feeds sending no ETag or Last-Modified | <!-- m:demo.feeds_sending_no_validators -->1<!-- /m --> |
| 200 with an identical body despite a validator | <!-- m:demo.same_body_200_despite_validator -->2<!-- /m --> |
| Fetch failures | <!-- m:demo.fetch_failed -->3<!-- /m --> |
| PROMOTE | <!-- m:demo.decisions_by_outcome.PROMOTE -->4<!-- /m --> |
| RENEW, WATCH: any flag | <!-- m:demo.decisions_by_outcome.RENEW -->4<!-- /m --> |
| DROP | <!-- m:demo.decisions_by_outcome.DROP -->1<!-- /m --> |
| NOT_RATED | <!-- m:demo.decisions_by_outcome.NOT_RATED -->5<!-- /m --> |
| Kept from PROMOTE only by quarantined episodes | <!-- m:demo.kept_from_promote_only_by_quarantined_episodes -->1<!-- /m --> |

Bytes are response body bytes on the wire, before decompression. Headers are
excluded. Bytes are compared only for feed-rounds where both arms got a
complete, valid response (200, or 304 in the conditional arm); the rest are
counted by reason in `reports/metrics.json`. Conditional GET saves bytes and parsing; it does not reduce the
number of requests, since both arms send one request per feed per round.
Round 1 never has validators, so it can't save anything; the second savings
figure leaves it out. Quarantine counts by reason and SLA breaches by feed
are in `reports/metrics.json`.

## Live metrics

Not run yet. The run is planned for <!-- c:live.rounds -->12<!-- /c --> rounds, every <!-- c:live.interval_hours -->6<!-- /c --> hours,
starting <!-- c:live.start_local -->2027-01-11T00:00<!-- /c --> local time. The rules were committed before the sample was
drawn; see [LIVE_PLAN.md](LIVE_PLAN.md), which also says why the start date
moved twice.

- **What it measures.** A random sample of the Podcast Index, not a real
  network's catalogue: <!-- c:live.active_count -->80<!-- /c --> feeds whose newest episode was within
  <!-- c:live.active_days -->90<!-- /c --> days before the dump's date, or up to <!-- c:live.active_future_days -->1<!-- /c --> day after it (active), and
  <!-- c:live.dormant_count -->20<!-- /c --> others (dormant).
- **Never pooled.** Every live measure is reported for active and dormant
  separately. The headline savings number comes from the active group only.
- **Only complete runs get a headline.** If fewer than <!-- c:live.min_complete_rounds -->9<!-- /c --> of <!-- c:live.rounds -->12<!-- /c --> rounds finish,
  the run is reported as incomplete. Rounds from two runs are never combined.
- **Late and missed rounds.** launchd checks every <!-- c:live.launch_check_seconds -->300<!-- /c --> seconds, and once
  at login, whether a round is due. A round may start up to <!-- c:live.late_tolerance_hours -->3<!-- /c --> hours
  late; after that it is recorded as missed and never run.
- **Bytes over valid pairs.** Bytes are compared only where both arms got a
  complete, valid response; excluded pairs are counted by reason.
- **Arm order and time of day are tied.** Odd rounds send the conditional
  request first and even rounds the naive one. Odd rounds fall at 00:00 and
  12:00 local, even rounds at 06:00 and 18:00, so any effect of arm order
  can't be separated from time of day. `metrics_live.json` lists the first
  arm and planned time for every round.
- **Counts only.** No show names, feed URLs or per-feed results are published.
- **Two weeks after the holidays.** The run is January 11 to 13, 2027,
  about two weeks after the Christmas and New Year holidays. Some shows may
  still be on a holiday break, which means fewer new episodes and more 304s,
  and that may raise the savings. Every live number in this README sits
  next to this caveat; a test checks it.
- **A sample set in December.** Active and dormant were set from the
  December 19, 2026 dump and are not redrawn, so by round 1 they are more
  than three weeks old. Some active feeds may have gone quiet since, and
  some dormant ones may have started again.
- **Holiday gaps.** Breaks and churn count over a <!-- c:health.recent_window_days -->180<!-- /c -->-day window, so a
  holiday break can show up as a cadence break.
- **Another run.** If the run is repeated later, both runs are reported, each
  on its own, never combined.

Until `reports/metrics_live.json` exists, a test keeps live numbers out of
this README.

Commands for the live run (they read `config.toml` and keep their data in the
git-ignored `data/live/`). The operating steps, including keeping the Mac
awake, are in [LIVE_RUNBOOK.md](LIVE_RUNBOOK.md).

```bash
python -m fh sample --dump PATH --schema                 # show the dump's columns and the mapping
python -m fh sample --dump PATH --dump-date YYYY-MM-DD --counts  # pool sizes, nothing drawn
python -m fh sample --dump PATH --dump-date YYYY-MM-DD   # draw the sample
python -m fh record-sample                               # dump date, hashes, counts into LIVE_PLAN.md
python -m fh poll --live                                 # one round, if one is due (launchd runs this)
python -m fh metrics --live                              # metrics_live.json, counts only; checks the sample hash
python -m fh dashboard --live                            # per-feed table, kept in data/live/
```

## Data sources and terms

- **Demo:** synthetic feeds in `data/sample_feeds/`, modelled on real failure
  cases. Every show name and domain is invented (`.example` domains). No real
  feed was copied.
- **Live (planned):** feed URLs sampled from the
  [Podcast Index](https://podcastindex.org) public database download, then
  fetched directly from each feed's own host. Source data credit: Podcast
  Index. See [DATA_TERMS.md](DATA_TERMS.md) for the terms that apply.

## Known limits

- **Finished shows.** Only `itunes:complete` set to Yes gives NOT_RATED with
  SHOW_COMPLETE. A gap that lines up with a new `itunes:season` is noted as a
  possible season break in the evidence. Most finished shows set neither tag,
  so many will read as STALE or DEAD.
- **Permanent structure changes.** A feed that changes structure for good
  stays quarantined until a person accepts the new structure. There is no
  command for that yet.
- **Persistent fetch failures.** A feed whose host keeps returning 404 stays
  NOT_RATED with FETCH_FAILED. It is never turned into DROP, because our
  fetch failing says nothing about the show.
- **GUID churn false positives.** A deliberate re-upload under a new GUID, a
  rerun with the same title on the same day, and episodes sharing one
  enclosure URL can all look like churn. A fallback match is skipped when the
  stored episode's own GUID is still in the payload, which limits the last
  two.
- **Strict PROMOTE.** With `max_quarantined_episodes = 0`, one bad item in an
  otherwise healthy feed blocks PROMOTE. `metrics.json` counts how many feeds
  this alone keeps from PROMOTE.
- **Long memory for churn.** One GUID churn event keeps a feed out of
  PROMOTE for <!-- c:health.recent_window_days -->180<!-- /c --> days, even if
  the cause was a one-off host migration. A judgement call, set in
  `config.toml`.
- **Total time limit.** <!-- c:poller.request_time_limit_seconds -->120.0<!-- /c --> seconds per
  request, checked when headers arrive and after each body chunk. A request
  can run past it by up to one read timeout, and a server that drips its
  headers is bounded only by the read timeout per read.
- **What the dump doesn't tell us.** In the 2026-12-19 Podcast Index dump,
  no row is marked dead, so the dead step removed nothing and dead feeds
  can be drawn. No newest date is later than the dump, so the future-date
  allowance never applied. The index also flags some rows as duplicates in
  a column our duplicate rule doesn't read, and some of those pass our
  rules. The counts are in [LIVE_PLAN.md](LIVE_PLAN.md), under Dump
  findings.
- **Thresholds are judgement calls**, not learned from data.
- **RSS only.** An Atom feed is quarantined: UNPARSEABLE if it is the first
  payload seen, STRUCTURE_CHANGED if the feed was RSS before.
- **Recent episodes only.** Many feeds list only their newest episodes, so
  the learned cadence reflects recent behaviour.
- **No audience data.** Health is reliability only.

## License

MIT, for the code only. It does not cover feed contents or Podcast Index
data; see [DATA_TERMS.md](DATA_TERMS.md).

Built with an AI coding assistant; [AI_WORKFLOW.md](AI_WORKFLOW.md) records
what it got wrong and how each problem was caught.
