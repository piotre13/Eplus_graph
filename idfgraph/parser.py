"""IDF parser.

Parses an EnergyPlus IDF file into a list of objects. Designed to be
round-trippable so a later edit/save feature can regenerate the .idf.

IDF grammar (informal):
    ObjectType, field1, field2, ... , fieldN;
- '!' starts a comment that runs to end of line. DesignBuilder writes a
  '!- <Label>' after each field, which we capture as the field label.
- Whitespace around fields is insignificant; internal whitespace matters.
- Object/field references in EnergyPlus are case-insensitive.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field
from typing import Optional


def normalize_key(value: str) -> str:
    """Normalize a name/value for case-insensitive reference matching."""
    return value.strip().lower()


@dataclass
class IDFField:
    value: str
    label: Optional[str] = None  # from the trailing '!-' comment, if any


@dataclass
class IDFObject:
    index: int                       # stable order in the file
    obj_type: str                    # e.g. "BuildingSurface:Detailed"
    fields: list[IDFField] = dc_field(default_factory=list)
    raw_text: str = ""               # original text block (incl. comments)
    start_line: int = 0
    end_line: int = 0
    category: str = "Other"          # filled in by categories.categorize

    @property
    def id(self) -> str:
        return f"{self.obj_type}#{self.index}"

    @property
    def name(self) -> Optional[str]:
        """First field value, which is the Name for most named objects."""
        if self.fields and self.fields[0].value.strip():
            return self.fields[0].value.strip()
        return None

    @property
    def display_label(self) -> str:
        n = self.name
        # If the first field is purely numeric it is almost certainly a value,
        # not a name (e.g. Version, Timestep), so fall back to the type.
        if n and not _is_number(n):
            return n
        return self.obj_type

    def to_idf(self) -> str:
        """Regenerate an IDF text block (for future edit/save)."""
        if not self.fields:
            return f"{self.obj_type};\n"
        lines = [f"{self.obj_type},"]
        for i, f in enumerate(self.fields):
            term = ";" if i == len(self.fields) - 1 else ","
            label = f"  !- {f.label}" if f.label else ""
            lines.append(f"    {f.value}{term}{label}")
        return "\n".join(lines) + "\n"


_NUMBER_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def _is_number(s: str) -> bool:
    return bool(_NUMBER_RE.match(s.strip()))


def _strip_comment(line: str) -> tuple[str, Optional[str]]:
    """Split a line into (code, comment). Comment starts at first '!'."""
    idx = line.find("!")
    if idx == -1:
        return line, None
    code = line[:idx]
    # DesignBuilder writes field labels as '!- Label' or '! - Label'.
    # Strip the comment marker tail and any leading dashes/space.
    comment = line[idx + 1:].strip().lstrip("-").strip()
    return code, comment or None


def extract_version(objects: list[IDFObject]) -> Optional[str]:
    """Return the EnergyPlus version string from the Version object.

    e.g. '9.4.0' or DesignBuilder's '8.9.0.001'. None if absent.
    """
    for o in objects:
        if o.obj_type.strip().lower() == "version" and o.fields:
            v = o.fields[0].value.strip()
            if v:
                return v
    return None


def version_major_minor(version: Optional[str]) -> Optional[str]:
    """'8.9.0.001' -> '8.9'. None if unparseable."""
    if not version:
        return None
    parts = version.split(".")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return f"{parts[0]}.{parts[1]}"
    return None


def parse_idf(text: str) -> list[IDFObject]:
    """Parse IDF text into a list of IDFObject, preserving order."""
    lines = text.splitlines()

    objects: list[IDFObject] = []
    # Accumulators for the current statement (object) being built.
    cur_tokens: list[str] = []          # comma-separated code tokens so far
    cur_labels: list[Optional[str]] = []  # label aligned to each token
    cur_raw: list[str] = []
    cur_start: int = 0
    pending = ""  # partial token carried across lines (rare)

    def flush():
        nonlocal cur_tokens, cur_labels, cur_raw, cur_start, pending
        if not cur_tokens:
            cur_tokens, cur_labels, cur_raw, pending = [], [], [], ""
            return
        obj_type = cur_tokens[0].strip()
        if not obj_type:
            cur_tokens, cur_labels, cur_raw, pending = [], [], [], ""
            return
        flds = [
            IDFField(value=v.strip(), label=lbl)
            for v, lbl in zip(cur_tokens[1:], cur_labels[1:])
        ]
        obj = IDFObject(
            index=len(objects),
            obj_type=obj_type,
            fields=flds,
            raw_text="\n".join(cur_raw).strip("\n"),
            start_line=cur_start,
            end_line=cur_start + len(cur_raw) - 1,
        )
        objects.append(obj)
        cur_tokens, cur_labels, cur_raw, pending = [], [], [], ""

    for lineno, raw_line in enumerate(lines, start=1):
        code, comment = _strip_comment(raw_line)

        # Track raw text for the current statement. `pending` can hold pure
        # column-alignment whitespace (the padding before a trailing '!-
        # Label' comment, left over after the char-walk below consumes a
        # terminator mid-line) — check .strip() here, not just truthiness,
        # or a stale `pending` freezes cur_start for every object after.
        if not cur_tokens and not pending.strip() and not code.strip():
            # blank / comment-only line outside any object: ignore for raw
            continue
        if not cur_tokens and not pending.strip():
            cur_start = lineno
        cur_raw.append(raw_line)

        # Walk the code char-by-char splitting on ',' and ';'.
        buf = pending
        pending = ""
        last_label_target = None
        for ch in code:
            if ch == ",":
                cur_tokens.append(buf)
                cur_labels.append(None)
                last_label_target = len(cur_tokens) - 1
                buf = ""
            elif ch == ";":
                cur_tokens.append(buf)
                cur_labels.append(None)
                last_label_target = len(cur_tokens) - 1
                buf = ""
                # Attach this line's comment to the just-closed token.
                if comment is not None and last_label_target is not None:
                    cur_labels[last_label_target] = comment
                    comment = None
                flush()
                buf = ""
            else:
                buf += ch
        # carry partial token to next line
        pending = buf
        # Attach the line's trailing comment to the last completed token on
        # this line (the common one-field-per-line DesignBuilder layout).
        if comment is not None and last_label_target is not None and cur_tokens:
            if cur_labels[last_label_target] is None:
                cur_labels[last_label_target] = comment

    # Trailing token without ';' (malformed but be lenient).
    if pending.strip() or cur_tokens:
        if pending.strip():
            cur_tokens.append(pending)
            cur_labels.append(None)
        flush()

    return objects
