r"""IDD (Energy+.idd) loader — hybrid edge mode + full-schema validation.

When an IDD file matching the model's EnergyPlus version is available, we
can know *exactly* which fields are object references (`\object-list`) and
which field defines an object's name (`\reference`). This removes the
guesswork of pure name-matching, and — since we now capture per-field type,
range and choice-enum metadata too — lets `validate.py` check a field's
value against the schema instead of eyeballing raw text.

If no IDD is supplied, the graph builder falls back to the heuristic.

Line-based state machine. The IDD layout is:
    ObjectType,                 <- object class, at column 0
        \memo ...               <- class metadata (indented, '\'-prefixed)
        \min-fields 18           <- class-level: minimum populated fields
      A1 , \field Name          <- field marker, then inline metadata
           \required-field
           \type alpha
           \reference SomeList   <- this field defines a referenceable name
      A2 ; \field Other
           \type object-list
           \object-list SomeList <- this field points at a referenced object

Note the terminator (',' / ';') comes BEFORE the inline metadata, and the
object's LAST field ends with ';'. Splitting the file on ';' therefore cuts
through field definitions, so we walk lines instead: object-class lines
start at column 0 (no leading whitespace, not '\'-prefixed); field markers
(A1, N2, ...) are indented, and their directives (\field, \type, \minimum,
...) are one-per-line on the marker's line or the lines that follow it,
until the next marker or object.
"""

from __future__ import annotations

import glob
import os
import re
import urllib.request
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Optional


# Project-local folder where users can drop IDD files named with the version,
# e.g. idd/9.4.idd, idd/V9-4-0-Energy+.idd, idd/Energy+_8.9.idd. Prefer a
# package-bundled copy (installed wheel: idfgraph/idd); fall back to the
# repo-checkout layout (sibling of idfgraph/, dev/editable install) — both
# are populated by pyproject.toml's force-include.
_here = Path(__file__).resolve().parent
PROJECT_IDD_DIR = _here / "idd" if (_here / "idd").is_dir() else _here.parent / "idd"


def discover_idd(major_minor: str | None) -> str | None:
    """Find an Energy+.idd matching version 'maj.min' (e.g. '9.4').

    Search order:
      1. $EPLUS_IDD  (explicit file path override)
      2. project ./idd/ folder, file name containing the version
      3. installed EnergyPlus directories (mac/linux/win conventions)
    Returns the first matching path, or None.
    """
    if not major_minor:
        # Still honor an explicit override even without a known version.
        env = os.environ.get("EPLUS_IDD")
        return env if env and os.path.isfile(env) else None

    maj, minor = major_minor.split(".")
    dash = f"{maj}-{minor}"        # 9-4   (install dirs)
    dot = f"{maj}.{minor}"         # 9.4   (project files)

    # 1. explicit override
    env = os.environ.get("EPLUS_IDD")
    if env and os.path.isfile(env):
        return env

    # 2. project idd/ folder
    if PROJECT_IDD_DIR.is_dir():
        for pat in (f"*{dot}*.idd", f"*{dash}*.idd", "Energy+.idd"):
            hits = sorted(glob.glob(str(PROJECT_IDD_DIR / pat)))
            if hits:
                return hits[0]

    # 3. installed EnergyPlus
    candidates = [
        f"/Applications/EnergyPlus-{dash}-*/Energy+.idd",          # macOS
        f"/usr/local/EnergyPlus-{dash}-*/Energy+.idd",             # linux
        f"/opt/EnergyPlus-{dash}-*/Energy+.idd",
        f"C:\\EnergyPlusV{dash}-*\\Energy+.idd",                   # windows
        f"C:\\EnergyPlus*{dash}*\\Energy+.idd",
    ]
    for pat in candidates:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[0]
    return None


def fetch_idd(major_minor: str, dest_dir: Path = PROJECT_IDD_DIR,
              timeout: float = 15.0) -> Optional[str]:
    """Download the matching Energy+.idd from NREL's EnergyPlus GitHub repo,
    caching it to `dest_dir/<major_minor>.idd`. Returns the cached path, or
    None on any failure (offline, no such tag, ...) — callers fall back to
    the heuristic or a nearest-version local IDD, never raise.

    The `.idd.in` template's only unresolved placeholders are in `!`-comment
    lines (a CMake version-substitution header), which `load_idd` strips —
    so the template parses directly with no substitution needed.
    """
    dest = Path(dest_dir) / f"{major_minor}.idd"
    if dest.is_file():
        return str(dest)
    try:
        maj, minor = major_minor.split(".")
    except ValueError:
        return None
    url = (f"https://raw.githubusercontent.com/NREL/EnergyPlus/"
          f"v{maj}.{minor}.0/idd/Energy+.idd.in")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "idfgraph"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return str(dest)
    except Exception:
        return None


_VERSION_IN_NAME_RE = re.compile(r"(\d+)[.\-](\d+)")


def _nearest_local_idd(major_minor: Optional[str]) -> Optional[str]:
    """Best-effort graceful degrade: of the IDDs already on disk in the
    project idd/ folder, return the one whose version is numerically
    closest to `major_minor`. None if the folder has no IDD files at all
    or `major_minor` is unknown — callers fall back to the heuristic.

    IDD object/field structure is mostly stable across minor versions, so a
    nearby version's schema still beats pure name-matching.
    """
    if not major_minor or not PROJECT_IDD_DIR.is_dir():
        return None
    try:
        target = tuple(int(p) for p in major_minor.split("."))
    except ValueError:
        return None
    best_path: Optional[str] = None
    best_dist: Optional[tuple[int, int]] = None
    for p in sorted(PROJECT_IDD_DIR.glob("*.idd")):
        m = _VERSION_IN_NAME_RE.search(p.name)
        if not m:
            continue
        cand = (int(m.group(1)), int(m.group(2)))
        dist = (abs(cand[0] - target[0]), abs(cand[1] - target[1]))
        if best_dist is None or dist < best_dist:
            best_dist = dist
            best_path = str(p)
    return best_path


@dataclass
class FieldSpec:
    index: int                              # 0-based position among fields
    name: str = ""                          # \field
    ftype: str = ""                         # real | integer | alpha | choice | node | object-list | ...
    minimum: Optional[float] = None         # \minimum / \minimum>
    maximum: Optional[float] = None         # \maximum / \maximum<
    min_exclusive: bool = False
    max_exclusive: bool = False
    choices: set[str] = dc_field(default_factory=set)     # \key values (lowercased)
    required: bool = False                  # \required-field
    is_reference: bool = False              # \object-list present (points at a name)
    is_name: bool = False                   # \reference present (defines a name)
    object_lists: set[str] = dc_field(default_factory=set)  # \object-list target list name(s)


@dataclass
class IDDInfo:
    # object_type(lower) -> set of field indices that are object references
    ref_fields: dict[str, set[int]] = dc_field(default_factory=dict)
    # object_type(lower) -> field index that defines the object's name
    name_field: dict[str, int] = dc_field(default_factory=dict)
    # object_type(lower) -> ordered field specs (full schema)
    fields: dict[str, list[FieldSpec]] = dc_field(default_factory=dict)
    # object_type(lower) -> \min-fields
    min_fields: dict[str, int] = dc_field(default_factory=dict)
    # \reference list name -> set of object_type(lower) whose name field
    # declares membership in that list (i.e. valid targets for an
    # \object-list field pointing at this list name)
    reference_lists: dict[str, set[str]] = dc_field(default_factory=dict)
    # \reference-class-name list name -> set of object_type(lower) whose
    # CLASS itself (not an instance name) is a member — e.g. Branch's
    # "Component Object Type" field points at validBranchEquipmentTypes,
    # whose members are type keywords like "Fan:VariableVolume", not
    # instance names. Distinct from reference_lists above.
    class_reference_lists: dict[str, set[str]] = dc_field(default_factory=dict)

    @property
    def loaded(self) -> bool:
        return bool(self.ref_fields or self.name_field)


def _is_field_marker(token: str) -> bool:
    if len(token) < 2 or token[0] not in "AN":
        return False
    return token[1:].isdigit()


def _to_float(s: str) -> Optional[float]:
    try:
        return float(s.strip())
    except ValueError:
        return None


def load_idd(path: str) -> IDDInfo:
    """Parse an Energy+.idd into IDDInfo (best-effort, not a validator itself)."""
    info = IDDInfo()
    with open(path, "r", errors="replace") as fh:
        text = fh.read()

    key: str | None = None
    field_list: list[FieldSpec] = []
    cur_field: Optional[FieldSpec] = None
    field_counter = -1
    min_fields_val: Optional[int] = None

    def flush():
        if key is None:
            return
        if field_list:
            info.fields[key] = field_list
        ref_idx = {fs.index for fs in field_list if fs.is_reference}
        if ref_idx:
            info.ref_fields[key] = ref_idx
        # First field (in file order) carrying \reference defines the name —
        # matches the original heuristic's "first definition wins".
        name_fs = next((fs for fs in field_list if fs.is_name), None)
        if name_fs is not None:
            info.name_field[key] = name_fs.index
        if min_fields_val is not None:
            info.min_fields[key] = min_fields_val

    for raw in text.splitlines():
        # Strip inline '!' comments (IDD comments start with '!').
        i = raw.find("!")
        line = raw if i == -1 else raw[:i]
        s = line.strip()
        if not s:
            continue

        # Object-class line: column 0, not metadata, type token ends with ','.
        if not line[:1].isspace() and not s.startswith("\\") and "," in s:
            head = s.split(",")[0].strip()
            if head and all(c.isalnum() or c == ":" for c in head):
                flush()
                key = head.lower()
                field_list = []
                cur_field = None
                field_counter = -1
                min_fields_val = None
                continue

        if key is None:
            continue

        # Field marker (A1, N2, ...) begins a new field; the rest of this
        # same line typically carries its '\field <name>' directive.
        token = s.split(",")[0].split(";")[0].strip()
        if _is_field_marker(token):
            field_counter += 1
            cur_field = FieldSpec(index=field_counter)
            field_list.append(cur_field)

        bs = s.find("\\")
        if bs == -1:
            continue
        directive = s[bs:]
        low = directive.lower()

        if low.startswith("\\min-fields"):
            val = _to_float(directive[len("\\min-fields"):])
            if val is not None:
                min_fields_val = int(val)
            continue

        if low.startswith("\\reference-class-name"):
            # Object-level fact (this object's CLASS is a list member), not
            # field-level — keyed by `key` regardless of which field it's
            # attached to syntactically.
            val = directive[len("\\reference-class-name"):].strip()
            if val:
                info.class_reference_lists.setdefault(val, set()).add(key)
            continue

        if cur_field is None:
            continue

        if low.startswith("\\field "):
            cur_field.name = directive[len("\\field "):].strip()
        elif low.startswith("\\type "):
            cur_field.ftype = directive[len("\\type "):].strip().lower()
        elif low.startswith("\\required-field"):
            cur_field.required = True
        elif low.startswith("\\key "):
            cur_field.choices.add(directive[len("\\key "):].strip().lower())
        elif low.startswith("\\minimum>"):
            cur_field.minimum = _to_float(directive[len("\\minimum>"):])
            cur_field.min_exclusive = True
        elif low.startswith("\\minimum"):
            cur_field.minimum = _to_float(directive[len("\\minimum"):])
            cur_field.min_exclusive = False
        elif low.startswith("\\maximum<"):
            cur_field.maximum = _to_float(directive[len("\\maximum<"):])
            cur_field.max_exclusive = True
        elif low.startswith("\\maximum"):
            cur_field.maximum = _to_float(directive[len("\\maximum"):])
            cur_field.max_exclusive = False
        elif low.startswith("\\object-list"):
            cur_field.is_reference = True
            val = directive[len("\\object-list"):].strip()
            if val:
                cur_field.object_lists.add(val)
        elif low.startswith("\\reference"):
            # \reference-class-name is handled earlier (object-level,
            # unconditional `continue`) so anything reaching here is a
            # plain \reference — a genuine name-defining directive.
            cur_field.is_name = True
            val = directive[len("\\reference"):].strip()
            if val and key is not None:
                info.reference_lists.setdefault(val, set()).add(key)

    flush()
    return info
