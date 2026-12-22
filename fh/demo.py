"""The keyless, offline demo: the full pipeline on the sample feeds.

Starts from a new database every time. Reusing one would send saved ETags in
round 1, get more 304s, and report different numbers for the same demo.
"""

from pathlib import Path

from fh import catalogue, db, health, pipeline, poller
from fh.config import load_config
from fh.db import parse_utc
from fh.fixture_server import FixtureServer, load_manifest, routes_for_round

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
FEEDS_DIR = DATA / "sample_feeds"
DEMO_DB = DATA / "demo.duckdb"
CATALOGUES = [DATA / "catalogue_sample_1.json", DATA / "catalogue_sample_2.json"]


def fresh_database(path):
    path = Path(path)
    for p in (path, path.with_name(path.name + ".wal")):
        if p.exists():
            p.unlink()
    return db.connect(path)


def run_demo(db_path=DEMO_DB, cfg=None):
    """Run every demo round. Returns (connection, manifest)."""
    cfg = cfg or load_config()
    con = fresh_database(db_path)
    for path in CATALOGUES:
        catalogue.ingest_snapshot(con, catalogue.load_snapshot(path))
    manifest = load_manifest(FEEDS_DIR)
    feed_ids = [feed_id for feed_id, _ in catalogue.active_feeds(con)]

    with FixtureServer() as server, poller.make_client(cfg.poller) as client:
        # The only demo-specific part: URLs point at the local server, and no delay.
        feeds = [(feed_id, server.url(f"/feeds/{feed_id}")) for feed_id in feed_ids]
        pacer = poller.HostPacer(cfg.host_delay_seconds["demo"])
        for r in manifest["rounds"]:
            server.set_routes(routes_for_round(manifest, FEEDS_DIR, r["round"]))
            as_of = parse_utc(r["as_of"])
            pipeline.poll_round(con, cfg, feeds, r["run_id"], r["round"], as_of, client, pacer)
            health.evaluate_run(con, cfg, r["run_id"], as_of, feed_ids)
    return con, manifest


def health_table(con, run_id):
    return con.execute("""
        SELECT feed_id, checks_tripped, freshness, cadence_days, open_gap_days, episode_count
        FROM health WHERE run_id = ? ORDER BY feed_id
    """, [run_id]).fetchall()
