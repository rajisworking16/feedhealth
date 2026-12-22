"""Rewrite every marked number in README.md from the metrics files and config.toml.

Only the text between markers changes. Numbers are never typed by hand;
tests/test_readme.py checks the result.
"""

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fh import metrics  # noqa: E402


def main():
    readme = ROOT / "README.md"
    text = readme.read_text()
    sources = {"demo": json.loads(metrics.DEMO_METRICS.read_text())}
    if metrics.LIVE_METRICS.exists():
        sources["live"] = json.loads(metrics.LIVE_METRICS.read_text())
    cfg = tomllib.loads((ROOT / "config.toml").read_text())

    def metric(m):
        key = m[1]
        value = metrics.lookup(sources[key.split(".")[0]], key)
        return f"<!-- m:{key} -->{metrics.fmt(key, value)}<!-- /m -->"

    def config(m):
        value = cfg
        for part in m[1].split("."):
            value = value[part]
        return f"<!-- c:{m[1]} -->{value}<!-- /c -->"

    text = re.sub(r"<!-- m:([\w.]+) -->.*?<!-- /m -->", metric, text)
    text = re.sub(r"<!-- c:([\w.]+) -->.*?<!-- /c -->", config, text)
    readme.write_text(text)


if __name__ == "__main__":
    main()
