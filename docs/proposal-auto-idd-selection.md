# Proposal: Automatic IDD schema selection for any IDF

**Status:** proposal (not implemented)
**Scope:** `idfgraph/idd.py`, `idfgraph/server.py`, `idfgraph/__main__.py`
**Goal:** Given *any* IDF, automatically locate (and if needed fetch) the
matching `Energy+.idd` so the graph builds in precise schema mode instead of
falling back to the heuristic.

---

## Background: what already exists

Version-based selection is already wired up. On load
(`server.AppState.load_text`):

```
parser.extract_version(objects)   # Version object -> "26.1" / "8.9.0.001"
parser.version_major_minor(...)   # -> "26.1" / "8.9"
idd.discover_idd("26.1")          # search order below
idd.load_idd(path)                # parse, or heuristic if no path
```

`discover_idd` search order:

1. `$EPLUS_IDD` — explicit file-path override
2. project `./idd/` folder — `*<version>*.idd`
3. installed EnergyPlus — `/Applications/EnergyPlus-{maj}-{min}-*/Energy+.idd`,
   `/usr/local/...`, `C:\EnergyPlusV{maj}-{min}-*\...`

**Gap:** this only finds an IDD that is *already on disk*. For an IDF whose
version is neither installed nor dropped into `idd/`, the tool silently
degrades to the heuristic — even though the correct schema is publicly
available.

> Note: depends on the `load_idd` parser fix (line-based state machine).
> Before that fix the IDD parse was broken regardless of selection.

---

## Proposal: fetch the schema on demand

EnergyPlus ships every version's IDD in its GitHub repo. Verified reachable:

```
https://raw.githubusercontent.com/NREL/EnergyPlus/v{MAJ}.{MIN}.0/idd/Energy+.idd.in
```

Verification (2026-06-25):

- `v26.1.0`, `v9.4.0`, `v8.3.0` → all HTTP 200.
- The `.in` template is the full IDD: 6572 `\reference` / `\object-list`
  markers.
- The only placeholders (`!IDD_Version ${CMAKE_VERSION_MAJOR}...`) live in
  `!`-comment lines, which `load_idd` strips. So the template parses directly —
  no CMake substitution needed for our purposes (we read field structure, not
  the version header).
- EnergyPlus is permissively licensed; downloading/caching the IDD is fine.
- Uses stdlib `urllib` → **no new dependency**.

### Sketch

```python
import urllib.request

def fetch_idd(major_minor: str, dest_dir: Path = PROJECT_IDD_DIR) -> str | None:
    """Download the matching Energy+.idd from NREL's GitHub, cache locally."""
    maj, minor = major_minor.split(".")
    url = (f"https://raw.githubusercontent.com/NREL/EnergyPlus/"
           f"v{maj}.{minor}.0/idd/Energy+.idd.in")
    dest = Path(dest_dir) / f"{major_minor}.idd"
    if dest.is_file():
        return str(dest)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "idfgraph"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = r.read()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)          # placeholders live only in comments
        return str(dest)
    except Exception:
        return None                     # offline / no such tag -> caller falls back

def ensure_idd(major_minor: str | None, allow_download: bool = True) -> str | None:
    """Local discovery first; download-and-cache on miss; else nearest local."""
    p = discover_idd(major_minor)
    if p:
        return p
    if major_minor and allow_download:
        p = fetch_idd(major_minor)
        if p:
            return p
    return _nearest_local_idd(major_minor)   # optional graceful degrade
```

`server.load_text` then calls `ensure_idd(mm)` instead of `discover_idd(mm)`.
First load of a new version hits the network once and caches to
`idd/<version>.idd`; every later load is local.

---

## Robustness points

1. **Nearest-version fallback** (`_nearest_local_idd`) — IDD object/field
   structure is mostly stable across minor versions. If exact
   `v{maj}.{min}.0` 404s (odd/unreleased versions), pick the closest available
   IDD (local or known) rather than dropping to heuristic. Schema of a near
   version still beats pure name-matching.
2. **Cache + offline-safe** — write to `idd/<version>.idd`; never block or fail
   the load if the fetch fails. The existing heuristic fallback already covers
   the offline case.
3. **DesignBuilder versions** — e.g. `8.9.0.001` → `version_major_minor` →
   `8.9` → tag `v8.9.0`. Patch/build suffix ignored. Already handled.

---

## Open decisions

- **Toggle + default.** Add `--auto-fetch-idd` flag and/or
  `$IDFGRAPH_FETCH_IDD` env var. Default **off** keeps the tool fully offline
  (network only on explicit opt-in); default **on** maximizes precise mode with
  silent heuristic fallback. *Decision pending.*
- **Cache location.** `idd/` (committed-adjacent, visible) vs a user cache dir
  (`~/.cache/idfgraph/idd/`). `idd/` is simplest and matches current convention.
- **Expose mode in UI.** `/api/meta` already reports `schema (precise)` vs
  `heuristic`; could also surface "fetched", "nearest-version (X.Y)", or
  "download failed" so the user knows what happened.

---

## Suggested implementation order

1. `fetch_idd` + cache.
2. `ensure_idd` wrapper; switch `server.load_text` to it.
3. `_nearest_local_idd` fallback.
4. CLI/env toggle.
5. Test: pin parse counts on a fetched IDD; mock the network for the fetch path.
