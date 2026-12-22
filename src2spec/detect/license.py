"""Heuristic license detection from license files.

This is deliberately conservative: it recognises common license texts and
reports MEDIUM confidence at best. Validation against fedora-license-data
comes in M2.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

LICENSE_FILE_RE = re.compile(
    r"^(LICEN[CS]E|COPYING|COPYRIGHT|UNLICENSE|NOTICE)([-._].*)?$", re.IGNORECASE)
# NOTICE files are shipped with %license for Apache-2.0 but don't identify a license.
_NON_IDENTIFYING = re.compile(r"^(NOTICE|COPYRIGHT)", re.IGNORECASE)


@dataclass(frozen=True)
class LicenseMatch:
    spdx: str
    file: str
    ambiguous: bool = False   # e.g. GPL text without "or later" information


def find_license_files(tree: Path) -> list[str]:
    """License files in the top-level directory, relative paths, sorted.

    A symlink (REUSE layouts link LICENSE -> LICENSES/GPL-3.0-or-later.txt) is
    replaced by its target, since %license would package a dangling link.
    """
    out = set()
    root = tree.resolve()
    for p in tree.iterdir():
        if not (p.is_file() and LICENSE_FILE_RE.match(p.name)):
            continue
        if p.is_symlink():
            target = p.resolve()
            if target.is_relative_to(root):
                out.add(str(target.relative_to(root)))
            continue
        out.add(p.name)
    return sorted(out)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).lower()


def identify_text(text: str) -> tuple[str, bool] | None:
    """Return (SPDX id, ambiguous) for a license text, or None."""
    t = _norm(text)
    if "apache license" in t and "version 2.0" in t:
        return "Apache-2.0", False
    if "mozilla public license" in t and ("version 2.0" in t or "v. 2.0" in t):
        return "MPL-2.0", False
    # The GPL family mention each other in their bodies (GPLv2 suggests the
    # Library GPL in its last paragraph), so classify by the title at the top.
    head = t[:600]
    if "gnu affero general public license" in head:
        t = head + " " + t   # fall through to the AGPL check below
    elif "gnu general public license" in head and "lesser" not in head and \
            "library" not in head:
        return ("GPL-3.0-only", True) if "version 3" in head else ("GPL-2.0-only", True)
    if "gnu lesser general public license" in head or "gnu library general public license" in head:
        if "version 3" in t:
            return "LGPL-3.0-only", True
        if "version 2.1" in t:
            return "LGPL-2.1-only", True
        if "version 2" in t:
            return "LGPL-2.0-only", True
    if "gnu affero general public license" in t and "version 3" in t:
        return "AGPL-3.0-only", True
    if "gnu general public license" in t:
        if "version 3" in t:
            return "GPL-3.0-only", True
        if "version 2" in t:
            return "GPL-2.0-only", True
    if "this is free and unencumbered software released into the public domain" in t:
        return "Unlicense", False
    if "permission to use, copy, modify, and/or distribute this software for any purpose" in t:
        return ("0BSD", False) if "provided that the above copyright" not in t else ("ISC", False)
    if "permission to use, copy, modify, and distribute this software for any purpose" in t:
        return "ISC", False
    if "permission is hereby granted, free of charge, to any person obtaining a copy" in t:
        return "MIT", False
    if "redistribution and use in source and binary forms" in t:
        if "neither the name" in t or "may not be used to endorse" in t:
            return "BSD-3-Clause", False
        return "BSD-2-Clause", False
    if "boost software license" in t:
        return "BSL-1.0", False
    if "zlib" in t and "altered source versions must be plainly marked" in t:
        return "Zlib", False
    return None


def detect_licenses(tree: Path) -> list[LicenseMatch]:
    matches = []
    for name in find_license_files(tree):
        if _NON_IDENTIFYING.match(Path(name).name):
            continue
        try:
            text = (tree / name).read_text(errors="replace")[:20000]
        except OSError:
            continue
        ident = identify_text(text)
        if ident:
            matches.append(LicenseMatch(ident[0], name, ident[1]))
    return matches


def or_later_hint(tree: Path) -> bool:
    """Look for 'or (at your option) any later version' in README/source headers."""
    candidates = [p for p in tree.iterdir() if p.is_file()
                  and p.name.lower().startswith("readme")]
    for sub in ("src", "lib", "."):
        d = tree / sub
        if d.is_dir():
            candidates += sorted(p for p in d.iterdir()
                                 if p.suffix in {".c", ".h", ".cc", ".cpp", ".py", ".rs", ".vala"})[:10]
    for p in candidates:
        try:
            head = _norm(p.read_text(errors="replace")[:4000])
        except OSError:
            continue
        if "any later version" in head:
            return True
    return False
