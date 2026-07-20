r"""Optional IDD (Energy+.idd) loader for the hybrid edge mode.

When an IDD file matching the model's EnergyPlus version is available, we
can know *exactly* which fields are object references (`\object-list`) and
which field defines an object's name (`\reference`). This removes the
guesswork of pure name-matching.

If no IDD is supplied, the graph builder falls back to the heuristic.

This is a deliberately small IDD reader: it extracts, per object type, the
indices of name-defining fields and reference fields. It does not validate.
"""

from __future__ import annotations

import glob
import os
from dataclasses import dataclass, field as dc_field
from pathlib import Path


# Project-local folder where users can drop IDD files named with the version,
# e.g. idd/9.4.idd, idd/V9-4-0-Energy+.idd, idd/Energy+_8.9.idd
PROJECT_IDD_DIR = Path(__file__).resolve().parent.parent / "idd"


def discover_idd(major_minor: str | None) -> str | None:
    """Find an Energy+.idd matching version 'maj.min' (e.g. '9.4').

    Search order:
      1. $EPLUS_IDD  (explicit file path override)
      2. project ./idd/ folder, file name containing the version
      3. installed EnergyPlus directories (mac/linux/windows conventions)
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


@dataclass
class IDDInfo:
    # object_type(lower) -> set of field indices that are object references
    ref_fields: dict[str, set[int]] = dc_field(default_factory=dict)
    # object_type(lower) -> field index that defines the object's name
    name_field: dict[str, int] = dc_field(default_factory=dict)

    @property
    def loaded(self) -> bool:
        return bool(self.ref_fields or self.name_field)


def load_idd(path: str) -> IDDInfo:
    """Parse an Energy+.idd into IDDInfo (best-effort).

    Line-based state machine. The IDD layout is:
        ObjectType,                 <- object class, at column 0
            \\memo ...               <- class metadata (indented, '\\'-prefixed)
          A1 , \\field Name          <- field marker, then inline metadata
              \\reference SomeList    <- this field defines a referenceable name
          A2 ; \\field Other
              \\object-list SomeList  <- this field points at a referenced object

    Note the terminator (',' / ';') comes BEFORE the inline metadata, and the
    object's LAST field ends with ';'. Splitting the file on ';' therefore
    cuts through field definitions, so we walk lines instead: object-class
    lines start at column 0 (no leading whitespace, not '\\'-prefixed); field
    markers (A1, N2, ...) are indented.
    """
    info = IDDInfo()
    with open(path, "r", errors="replace") as fh:
        text = fh.read()

    key: str | None = None
    ref_idx: set[int] = set()
    name_idx: int | None = None
    field_counter = -1

    def flush():
        if key is None:
            return
        if ref_idx:
            info.ref_fields[key] = set(ref_idx)
        if name_idx is not None:
            info.name_field[key] = name_idx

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
                ref_idx = set()
                name_idx = None
                field_counter = -1
                continue

        if key is None:
            continue

        # Field marker (A1, N2, ...) begins a new field.
        token = s.split(",")[0].split(";")[0].strip()
        if _is_field_marker(token):
            field_counter += 1

        low = s.lower()
        # '\reference' (not '\reference-class-name') marks a name-defining field.
        if low.startswith("\\reference") and not low.startswith(
                "\\reference-class-name") and field_counter >= 0 and name_idx is None:
            name_idx = field_counter
        if low.startswith("\\object-list") and field_counter >= 0:
            ref_idx.add(field_counter)

    flush()
    return info


def _is_field_marker(token: str) -> bool:
    if len(token) < 2 or token[0] not in "AN":
        return False
    return token[1:].isdigit()
