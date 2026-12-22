# Data sources and terms

This file covers the data FeedHealth reads, not the code. The code is MIT
licensed (see `LICENSE`); that license does not extend to any data below.

## Demo data

Everything in `data/sample_feeds/` and the two `data/catalogue_sample_*.json`
files is synthetic, written by `tools/make_fixtures.py`. Show names and
domains are invented, and every URL uses an `.example` domain. No real feed
was copied. It is covered by the repo's MIT license like the code.

## Podcast Index (planned, for the live run)

The live run will sample feed URLs from the Podcast Index public database
download. No live run has happened yet, and no Podcast Index data is in this
repo.

### What was read, and what could not be

Checked on 2026-12-22, by an automated fetch.

- podcastindex.org, its about page, and api.podcastindex.org all returned
  HTTP 403 to the automated fetch, so the live site's own terms and datasets
  pages were **not** read.
- The API docs at <https://podcastindex-org.github.io/docs-api/> returned no
  readable content.
- The terms were read from the copy Podcast Index publishes on GitHub:
  [terms of service v2.0](https://github.com/Podcastindex-org/terms-of-service/blob/main/v2.0/tos_v2.0.html),
  marked "Version 2.0 - Effective: October 4, 2026". The live site may differ.
  Check it before relying on anything here.

### What the v2.0 terms say

Quotes are from the GitHub copy linked above.

- Use: "The Podcast Index API and public data downloads are free to use for
  any purpose, including commercial."
- The data dumps: you may "Download, store, and redistribute our public data
  dumps" and "Build your own podcast index or database from our data and run
  your own public API from it."
- Where the dumps are: "our full feed catalog is published weekly as a SQLite
  database, and numerous other data exports are available at
  podcastindex.org/datasets." That page was not readable, so the file name and
  size are not confirmed here.
- Bulk use of the API: "You may not systematically crawl or scrape the API to
  pull bulk podcast or episode data." and "For bulk data needs, use the public
  data downloads rather than making large numbers of API calls." FeedHealth
  samples from the download for this reason.
- API identification: "All API requests must include a User-Agent string that
  specifically identifies your application." Rate limits: "These limits are
  not published."
- API keys: "Access to the API requires registering for credentials (an API
  key and secret). Keep these confidential." FeedHealth needs no key. If one is
  added for the optional API mode, it goes in `.env`, which is never committed.
- Not allowed: "a public-facing service that simply proxies, re-serves, or
  routes requests to the Podcast Index API." FeedHealth does not do this.

### Not found

- **A named license on the database dump** (such as a Creative Commons
  license). The terms grant use and redistribution in the words above, but no
  separate license statement was found. The terms document itself is CC0-1.0,
  per its GitHub repo; that covers the document, not the data.
- **An attribution requirement.** None in the text read. Not confirmed
  against the live site.

## Feed contents

During a live run, each feed is fetched directly from its own host. The
Podcast Index terms do not cover those feeds: they belong to their
publishers. FeedHealth:

- identifies itself with the User-Agent
  `FeedHealth/0.1 (+https://github.com/rajisworking16/feedhealth)`,
- sends one request at a time per host, with a delay, timeouts and backoff,
  and respects `Retry-After` on 429 and 503,
- uses conditional GET so unchanged feeds cost the host a 304,
- never commits raw live payloads or the live database (`data/live/` and
  `*.duckdb` are git-ignored). Only aggregate numbers in
  `reports/metrics_live.json` are published.
