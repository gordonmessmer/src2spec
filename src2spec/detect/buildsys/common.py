"""Helpers shared by build-system detectors."""

from __future__ import annotations

import os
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


def read(path: Path, limit: int = 2_000_000) -> str:
    try:
        return path.read_text(errors="replace")[:limit]
    except OSError:
        return ""
