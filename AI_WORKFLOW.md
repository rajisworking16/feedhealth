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
