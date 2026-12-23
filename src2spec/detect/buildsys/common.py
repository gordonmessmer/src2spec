"""Helpers shared by build-system detectors."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterator

# Directories that hold bundled third-party code or build output; their build
# files don't describe the package's own dependencies.
SKIP_DIRS = {".git", "subprojects", "third_party", "third-party", "thirdparty",
             "vendor", "vendored", "external", "extern", "deps", "3rdparty",
             "build", "_build", "node_modules", ".tox", ".venv", "venv"}

TOOLCHAIN_BR = {"c": "gcc", "cxx": "gcc-c++", "fortran": "gcc-gfortran",
                "objc": "gcc-objc", "objcxx": "gcc-objc++"}

C_SUFFIXES = {".c"}
CXX_SUFFIXES = {".cc", ".cpp", ".cxx", ".c++", ".C"}
FORTRAN_SUFFIXES = {".f", ".f90", ".f95", ".f03", ".F", ".F90"}


def walk_files(tree: Path, names: set[str] | None = None,
               suffixes: set[str] | None = None) -> Iterator[Path]:
    """Yield files under tree matching names or suffixes, skipping SKIP_DIRS."""
    for root, dirs, files in os.walk(tree):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for f in sorted(files):
            if (names and f in names) or (suffixes and Path(f).suffix in suffixes):
                yield Path(root) / f


def languages_from_sources(tree: Path) -> list[str]:
    """Guess compiled languages from source file suffixes."""
    langs = []
    found = {p.suffix for p in walk_files(tree, suffixes=C_SUFFIXES | CXX_SUFFIXES
                                          | FORTRAN_SUFFIXES)}
    if found & C_SUFFIXES:
        langs.append("c")
    if found & CXX_SUFFIXES:
        langs.append("cxx")
    if found & FORTRAN_SUFFIXES:
        langs.append("fortran")
    return langs


def pick_options(candidates: dict[str, list[str | None]]) -> dict[str, str]:
    """Dependency -> the one build option that gates it.

    `candidates` lists, for each dependency, the option gating each place
    it's checked (None where nothing gates it). A dependency that's also
    checked unconditionally has no option that removes it; one gated by
    several options keeps the option named after it, if exactly one is
    (curl: openssl -> CURL_USE_OPENSSL, not CURL_USE_SCHANNEL), else none."""
    out = {}
    for key, opts in candidates.items():
        if None in opts:
            continue
        opts = list(dict.fromkeys(opts))
        if len(opts) == 1:
            out[key] = opts[0]
            continue
        dep = _norm(re.sub(r"^\w+[(:]|\)$", "", key).split("/")[0].split(".")[0])
        named = [o for o in opts if dep and dep in _norm(o)]
        if len(named) == 1:
            out[key] = named[0]
    return out


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower()).removeprefix("lib")


def read(path: Path, limit: int = 2_000_000) -> str:
    try:
        return path.read_text(errors="replace")[:limit]
    except OSError:
        return ""
