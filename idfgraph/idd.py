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
    """Parse an Energy+.idd into IDDInfo (best-effort)."""
    info = IDDInfo()
    with open(path, "r", errors="replace") as fh:
        text = fh.read()

    # Strip comments (IDD comments also start with '!').
    cleaned_lines = []
    for line in text.splitlines():
        idx = line.find("!")
        cleaned_lines.append(line if idx == -1 else line[:idx])
    body = "\n".join(cleaned_lines)

    # IDD objects are separated by ';'. Each starts with the object type,
    # then alternating field markers (A1, N1, ...) and metadata lines like
    # "\field", "\object-list", "\reference".
    for chunk in body.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        # First token before the first comma is the object type.
        head, _, rest = chunk.partition(",")
        obj_type = head.strip().split("\\")[0].strip()
        if not obj_type:
            continue
        key = obj_type.lower()

        ref_idx: set[int] = set()
        name_idx: int | None = None
        field_counter = -1
        # Walk lines; field markers look like "A1 ,", "N2 ;" optionally
        # followed by inline metadata. Metadata lines start with '\'.
        for line in rest.splitlines():
            s = line.strip()
            if not s:
                continue
            # A field marker begins a new field.
            token = s.split(",")[0].split(";")[0].strip()
            if token and (token[0] in "AN") and token[1:].split()[0:1] and _is_field_marker(token):
                field_counter += 1
            low = s.lower()
            if "\\reference" in low and field_counter >= 0 and name_idx is None:
                name_idx = field_counter
            if "\\object-list" in low and field_counter >= 0:
                ref_idx.add(field_counter)

        if ref_idx:
            info.ref_fields[key] = ref_idx
        if name_idx is not None:
            info.name_field[key] = name_idx
    return info


def _is_field_marker(token: str) -> bool:
    if len(token) < 2 or token[0] not in "AN":
        return False
    return token[1:].isdigit()
