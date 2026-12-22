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
