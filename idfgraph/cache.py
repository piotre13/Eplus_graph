"""ModelCache: load-by-path cache with mtime invalidation.

The web viewer holds one global Model (server.STATE). The MCP server instead
juggles many IDFs across a repo, so it needs a Model *per path*, re-parsed
only when the file actually changes on disk. mtime is the cheap, good-enough
invalidation signal — no content hashing needed for a local single-user tool.

IDD files are shared across every Model of the same EnergyPlus version via a
single ModelCache-wide `idd_cache`, since re-parsing a multi-MB IDD per file
would dominate cost otherwise.

`ensure_idd` is the version-resolution strategy ModelCache hands to each
Model (see model.load_text's `idd_resolver`): local discovery first, then —
unlike the web viewer's plain `discover_idd` — an on-demand download and a
nearest-version local fallback, so precise/validated mode works for any
EnergyPlus version an agent throws at it, not just whatever's on disk.
"""

from __future__ import annotations

import os
from typing import Optional

from .idd import IDDInfo, discover_idd, fetch_idd, _nearest_local_idd
from .model import Model


class ModelCache:
    """Keyed by absolute path. `get()` re-parses only when mtime changed."""

    def __init__(self):
        self._entries: dict[str, tuple[float, Model]] = {}
        self.idd_cache: dict[str, IDDInfo] = {}

    def get(self, path: str, idd_path: Optional[str] = None) -> Model:
        abspath = os.path.abspath(path)
        mtime = os.path.getmtime(abspath)
        cached = self._entries.get(abspath)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        model = Model()
        model.load_path(abspath, idd_path, idd_cache=self.idd_cache,
                        idd_resolver=ensure_idd)
        self._entries[abspath] = (mtime, model)
        return model

    def invalidate(self, path: str) -> None:
        """Drop a cached Model so the next get() re-parses unconditionally."""
        self._entries.pop(os.path.abspath(path), None)

    def clear(self) -> None:
        self._entries.clear()
        self.idd_cache.clear()


def _fetch_enabled() -> bool:
    """Fetch defaults ON for the MCP path (agents want precise mode);
    $IDFGRAPH_FETCH_IDD=0 forces fully offline behavior."""
    return os.environ.get("IDFGRAPH_FETCH_IDD", "1") != "0"


def ensure_idd(major_minor: Optional[str]) -> Optional[str]:
    """Local discovery first; download-and-cache on miss; else nearest local.

    Never raises and never blocks the load — a failed/disabled fetch just
    falls through to the next option, down to None (heuristic mode).
    """
    p = discover_idd(major_minor)
    if p:
        return p
    if major_minor and _fetch_enabled():
        p = fetch_idd(major_minor)
        if p:
            return p
    return _nearest_local_idd(major_minor)
