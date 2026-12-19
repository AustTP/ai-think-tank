"""Reddit ingest tool with the per-subreddit rotation loop retired.

The daily schedule is driven by ``ingest_reddit.daily.json``.  A config
whose ``subs`` list is empty is the retirement state: a run over that
config is a no-op and nothing is fetched.
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List

VALID_MODES = ("daily", "backfill")


def load_config(config_path: str) -> Dict[str, Any]:
    """Load and validate an ingest config file."""
    raw = json.loads(Path(config_path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("config must be a JSON object")
    subs: Any = raw.get("subs", [])
    if not isinstance(subs, list):
        raise ValueError("'subs' must be a list")
    mode = raw.get("mode", "daily")
    if mode not in VALID_MODES:
        raise ValueError("unknown mode: {!r}".format(mode))
    cleaned: List[str] = [str(sub) for sub in subs]
    return {"subs": cleaned, "mode": mode}


def fetch_submissions(sub: str) -> Any:
    """Fetch the newest-submissions JSON for one subreddit."""
    url = "https://www.reddit.com/r/{}/new.json".format(sub)
    with urllib.request.urlopen(url) as resp:  # nosec B310
        return json.load(resp)


def run(
    config_path: str,
    fetch: Callable[[str], Any] = fetch_submissions,
) -> Dict[str, int]:
    """Run one ingest pass.

    An empty ``subs`` list means the rotation is retired: no fetches
    happen and an empty count mapping is returned.
    """
    config = load_config(config_path)
    counts: Dict[str, int] = {}
    for sub in config["subs"]:
        payload = fetch(sub)
        children = payload.get("data", {}).get("children", [])
        counts[sub] = len(children)
    return counts
