"""Static HTML table of the latest calls. No server, no JavaScript.

Feed titles and anything else that came from a feed are untrusted, so every
value goes through html.escape. The page carries no timestamps of its own, so
the same database always renders the same file.
"""

import html
import json
from pathlib import Path

from fh.db import from_db

MEANINGS = [
    ("PROMOTE", "Dependable enough to put promotion behind. Reliability, not audience."),
    ("RENEW", "No reliability reason to drop. Not an endorsement: read the WATCH flags."),
    ("DROP", "A candidate to drop. A person confirms with the producer first."),
    ("NOT_RATED", "What we have can't support a call. A previous call is shown as previous, never current."),
]


def e(value):
    return html.escape("" if value is None else str(value))


def _date(dt):
    return f"{dt:%Y-%m-%d}" if dt is not None else ""


def latest_run(con):
    row = con.execute("SELECT run_id, as_of FROM decisions ORDER BY as_of DESC, run_id DESC LIMIT 1").fetchone()
    return None if row is None else (row[0], from_db(row[1]))


def load_rows(con, run_id):
    return con.execute("""
        SELECT d.feed_id, f.title, d.outcome, d.label, d.previous_label, d.previous_as_of, d.evidence,
               h.freshness, h.history_basis, h.last_accepted_at, h.open_gap_days, h.stale_limit_days,
               h.dead_limit_days
        FROM decisions d
        JOIN health h USING (run_id, feed_id)
        LEFT JOIN feeds f USING (feed_id)
        WHERE d.run_id = ?
        ORDER BY d.feed_id
    """, [run_id]).fetchall()


def freshness_cell(freshness, basis, accepted_at):
    if freshness is None:
        return ""
    if basis == "last_known":
        # Data from before a quarantine or a failed fetch. Never let it read as current.
        return f"{e(freshness)}<br><small>last known, from payload of {e(_date(from_db(accepted_at)))}</small>"
    return e(freshness)


def gap_cell(gap, stale, dead):
    if gap is None:
        return ""
    return f"{gap:.1f} d<br><small>stale over {stale:.1f}, dead over {dead:.1f}</small>"


def evidence_cell(evidence_json):
    items = []
    for r in json.loads(evidence_json):
        basis = ""
        if r.get("basis") == "last known":
            basis = f" (last known, payload of {r['payload_accepted_at'][:10]})"
        items.append(
            f"<li><b>{e(r['check'])}</b>{e(basis)}: observed {e(json.dumps(r['observed']))}; "
            f"threshold {e(json.dumps(r['threshold']))}; dates {e(json.dumps(r['dates']))}</li>"
        )
    return f"<details><summary>{len(items)} checks</summary><ul>{''.join(items)}</ul></details>"


def render(con, title_note):
    found = latest_run(con)
    if found is None:
        raise ValueError("no decisions in this database; run the pipeline first")
    run_id, as_of = found
    rows = load_rows(con, run_id)
    body = []
    for (feed_id, title, outcome, label, prev, prev_at, evidence, fresh, basis, accepted_at, gap, stale,
         dead) in rows:
        prev_cell = f"previous: {e(prev)}<br><small>as of {e(_date(from_db(prev_at)))}</small>" if prev else ""
        body.append(
            f'<tr class="{e(outcome.lower())}"><td>{e(title)}<br><small>{e(feed_id)}</small></td>'
            f"<td><b>{e(label)}</b></td><td>{prev_cell}</td>"
            f"<td>{freshness_cell(fresh, basis, accepted_at)}</td><td>{gap_cell(gap, stale, dead)}</td>"
            f"<td>{evidence_cell(evidence)}</td></tr>"
        )
    meanings = "".join(f"<li><b>{e(k)}</b>: {e(v)}</li>" for k, v in MEANINGS)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>FeedHealth calls</title>
<style>
body {{ font: 14px/1.45 system-ui, sans-serif; margin: 2rem; color: #1d1d1f; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ border-bottom: 1px solid #ddd; padding: .5rem; text-align: left; vertical-align: top; }}
th {{ background: #f4f4f4; }}
small {{ color: #555; }}
tr.promote td:nth-child(2) {{ color: #17643a; }}
tr.renew td:nth-child(2) {{ color: #8a5a00; }}
tr.drop td:nth-child(2) {{ color: #a1251b; }}
tr.not_rated td:nth-child(2) {{ color: #555; }}
details ul {{ margin: .3rem 0 0 1rem; padding: 0; }}
</style>
</head>
<body>
<h1>FeedHealth calls</h1>
<p>{e(title_note)} Run {e(run_id)}, as of {e(as_of.isoformat())}. Feed health measures reliability, not audience.</p>
<ul>{meanings}</ul>
<table>
<thead><tr><th>Feed</th><th>Call</th><th>Previous call</th><th>Freshness</th><th>Open gap</th><th>Evidence</th></tr></thead>
<tbody>
{chr(10).join(body)}
</tbody>
</table>
</body>
</html>
"""


def write(con, path, title_note):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(con, title_note), encoding="utf-8")
    return path
