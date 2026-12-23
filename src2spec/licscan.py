"""Per-file license scanning with scancode, run inside a mock chroot.

scancode reads the files without executing them, but it is a large
dependency and the tree is untrusted input, so it runs in a dedicated mock
chroot (kept between runs) rather than on the host.

The raw results need interpretation before they're useful for a License:
tag:

- scancode follows "see the COPYING file" references and adds the license
  text it finds there to every file that mentions it. A "GPLv2+, see
  COPYING" header then reads as "GPL-2.0-or-later AND GPL-2.0-only". Only
  matches found in the file itself count here.
- Small partial matches (a quarter of a bzip2 notice) are noise.
- The License: tag covers what ends up in the binary packages, so tests,
  CI, build machinery, license texts, docs and code for other operating
  systems are left out. That's a heuristic; the user makes the decision.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from .detect.license import LICENSE_FILE_RE

SCAN_ROOT_EXT = "src2spec-scan"   # mock --uniqueext for the scanning chroot
MIN_COVERAGE = 80.0               # percent of a license rule that must match

# Directories whose contents aren't installed.
_SKIP_DIRS = {
    "test", "tests", "testing", "testsuite", "t", "unittests", "fuzz", "fuzzing",
    "bench", "benches", "benchmark", "benchmarks", "example", "examples", "samples",
    "ci", ".github", ".gitlab", ".circleci", ".ci", ".git", "licenses", "license",
    "autom4te.cache", "build-aux", "m4", "cmake", "doc", "docs", "documentation",
    "debian", "rpm", "packaging",
}
# Directories with code for other operating systems.
_OTHER_OS = {
    "openbsd", "freebsd", "netbsd", "dragonflybsd", "darwin", "macos", "macosx", "osx",
    "solaris", "sunos", "aix", "hpux", "win", "win32", "win64", "windows", "msvc",
    "mingw", "cygwin", "android", "ios", "haiku", "wasm", "emscripten",
}
# Build machinery and project files (generated or build-time only).
_BUILD_FILE_RE = re.compile(
    r"^(configure(\.ac|\.in)?|aclocal\.m4|Makefile(\.am|\.in)?|GNUmakefile|"
    r"config\.(guess|sub|rpath|h\.in)|install-sh|missing|depcomp|compile|ltmain\.sh|"
    r"ar-lib|test-driver|mkinstalldirs|ylwrap|autogen\.sh|bootstrap(\.sh)?|"
    r"meson\.build|meson_options\.txt|meson\.options|CMakeLists\.txt|"
    r"Dockerfile|Containerfile|Vagrantfile|.*\.(m4|cmake|pro|pri|spec|am)|\..*)$")
# Documentation that talks about the license rather than carrying one.
_DOC_FILE_RE = re.compile(
    r"^(README|CHANGELOG|ChangeLog|CHANGES|NEWS|AUTHORS|CONTRIBUTORS|CONTRIBUTING|"
    r"INSTALL|HACKING|CODE_OF_CONDUCT|SECURITY|THANKS|TODO|MAINTAINERS)([-._].*)?$",
    re.IGNORECASE)
# scancode-specific terms that are notices, not licenses.
_NOTICE_TERMS = {"LicenseRef-scancode-warranty-disclaimer", "LicenseRef-scancode-fsf-notice",
                 "LicenseRef-scancode-free-unknown", "LicenseRef-scancode-unknown-license-reference"}


def excluded_reason(path: str) -> str | None:
    """Why a file probably isn't shipped, or None if it probably is."""
    p = PurePosixPath(path)
    dirs = [d.lower() for d in p.parts[:-1]]
    if any(d in _OTHER_OS for d in dirs):
        return "other operating systems"
    if any(d in _SKIP_DIRS or d.startswith("test") for d in dirs):
        return "tests, docs, CI and build machinery"
    if LICENSE_FILE_RE.match(p.name):
        return "license texts"
    if _BUILD_FILE_RE.match(p.name):
        return "tests, docs, CI and build machinery"
    if _DOC_FILE_RE.match(p.name) or (p.suffix.lower() in {".md", ".rst"} and len(dirs) == 0):
        return "tests, docs, CI and build machinery"
    if re.match(r"^(test_|.*_test\.)", p.name):
        return "tests, docs, CI and build machinery"
    return None


# --------------------------------------------------------------------------
# Parsing scancode JSON

@dataclass
class FileLicense:
    path: str
    terms: tuple[str, ...]          # SPDX expressions found in the file itself


def _strip_root(path: str) -> str:
    return path.split("/", 1)[1] if "/" in path else path


def parse_scancode(data: dict[str, Any]) -> list[FileLicense]:
    """Per-file license terms from scancode --license JSON (format of 32.x).

    Paths are relative to the scanned tree. Matches that come from a
    referenced file (from_file differs) and partial matches are dropped.
    """
    out = []
    for f in data.get("files") or []:
        if f.get("type") != "file":
            continue
        path = f.get("path", "")
        terms = set()
        for det in f.get("license_detections") or []:
            for m in det.get("matches") or []:
                src = m.get("from_file")
                if src and _strip_root(src) != path and src != path:
                    continue
                if float(m.get("match_coverage") or 0) < MIN_COVERAGE:
                    continue
                expr = m.get("license_expression_spdx")
                if expr:
                    terms.add(expr)
        out.append(FileLicense(path, tuple(sorted(terms))))
    return out


# --------------------------------------------------------------------------
# Summary

def split_and(expr: str) -> list[str]:
    """Split an expression on top-level AND (parenthesized parts stay whole)."""
    parts, depth, start = [], 0, 0
    for m in re.finditer(r"\(|\)|\s+AND\s+", expr):
        tok = m.group()
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
        elif depth == 0:
            parts.append(expr[start:m.start()])
            start = m.end()
    parts.append(expr[start:])
    out = []
    for p in (p.strip() for p in parts):
        if p.startswith("(") and p.endswith(")") and _balanced(p[1:-1]):
            inner = p[1:-1]
            if not re.search(r"\s(OR|WITH)\s", _depth0(inner)):
                out += split_and(inner)
                continue
        out.append(p)
    return [p for p in out if p]


def _balanced(s: str) -> bool:
    depth = 0
    for ch in s:
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth < 0:
            return False
    return depth == 0


def _depth0(s: str) -> str:
    """The parts of s outside parentheses."""
    out, depth = [], 0
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def wrap_term(term: str) -> str:
    """Parenthesize a term that contains OR, for use inside an AND list."""
    return f"({term})" if re.search(r"\sOR\s", _depth0(term)) else term


@dataclass
class LicenseGroup:
    expression: str                 # the files' combined terms
    files: list[str]

    def where(self, limit: int = 3) -> str:
        """Directories (or single files) the group covers, for a spec comment."""
        dirs = Counter(str(PurePosixPath(f).parent) for f in self.files)
        places = []
        for d, n in sorted(dirs.items(), key=lambda kv: (-kv[1], kv[0])):
            if n == 1:
                places.append(next(f for f in self.files
                                   if str(PurePosixPath(f).parent) == d))
            else:
                places.append("top directory" if d == "." else f"{d}/")
        shown = ", ".join(places[:limit])
        return shown + (f" and {len(places) - limit} more" if len(places) > limit else "")


@dataclass
class ScanSummary:
    groups: list[LicenseGroup]                      # largest first
    unlicensed: list[str]                           # shipped files with no license info
    excluded: dict[str, int]                        # reason -> file count
    notices: dict[str, list[str]] = field(default_factory=dict)   # scancode-only terms
    total: int = 0
    texts: list[tuple[str, str]] = field(default_factory=list)   # (SPDX, file) of
                                                                 # license texts

    @property
    def terms(self) -> list[str]:
        """Distinct license terms, in order of first appearance (largest group first)."""
        out: list[str] = []
        for g in self.groups:
            for t in split_and(g.expression):
                if t not in out:
                    out.append(t)
        return out

    @property
    def expression(self) -> str | None:
        terms = self.terms
        if not terms:
            return None
        return " AND ".join(wrap_term(t) if len(terms) > 1 else t for t in terms)

    def comment_lines(self) -> list[str]:
        """'EXPR: where' lines for the spec, when more than one license applies.

        The largest group comes first; later lines name only the terms it
        doesn't already cover, and groups adding the same terms are merged.
        """
        if len(self.terms) < 2:
            return []
        first = self.groups[0]
        total = sum(len(g.files) for g in self.groups)
        main = "most of the source" if len(first.files) * 2 > total else first.where()
        lines = [f"{first.expression}: {main}"]
        covered = set(split_and(first.expression))
        extra: dict[str, list[str]] = {}
        for g in self.groups[1:]:
            new = [t for t in split_and(g.expression) if t not in covered]
            label = " AND ".join(wrap_term(t) if len(new) > 1 else t for t in new) or g.expression
            extra.setdefault(label, []).extend(g.files)
        for label, files in extra.items():
            lines.append(f"{label}: {LicenseGroup(label, files).where()}")
        return lines

    def to_json(self) -> dict[str, Any]:
        return {"expression": self.expression,
                "groups": {g.expression: len(g.files) for g in self.groups},
                "unlicensed": len(self.unlicensed), "excluded": self.excluded,
                "scancode_terms": {t: len(f) for t, f in self.notices.items()}}


def summarize(files: list[FileLicense]) -> ScanSummary:
    groups: dict[str, list[str]] = defaultdict(list)
    unlicensed, notices = [], defaultdict(list)
    excluded: Counter[str] = Counter()
    for f in files:
        reason = excluded_reason(f.path)
        if reason:
            excluded[reason] += 1
            continue
        terms = []
        for expr in f.terms:
            for t in split_and(expr):
                if t in _NOTICE_TERMS:
                    continue
                if "LicenseRef-scancode-" in t:
                    notices[t].append(f.path)
                    continue
                if t not in terms:
                    terms.append(t)
        if not terms:
            unlicensed.append(f.path)
            continue
        terms.sort()
        groups[" AND ".join(wrap_term(t) if len(terms) > 1 else t for t in terms)].append(f.path)
    ordered = [LicenseGroup(e, sorted(p)) for e, p in
               sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    return ScanSummary(ordered, sorted(unlicensed), dict(excluded), dict(notices),
                       total=len(files))


def findings(summary: ScanSummary, texts: list[tuple[str, str]],
             check: Callable[[str], list] | None = None) -> list[str]:
    """Things worth the packager's attention, as plain sentences.

    `texts` are (SPDX id, file) for the license texts identified in the tree.
    """
    out = []
    terms = summary.terms
    for spdx, fname in texts:
        if not spdx.endswith("-only"):
            continue
        later = spdx.removesuffix("-only") + "-or-later"
        if later in terms:
            out.append(f"{fname} is the {spdx.removesuffix('-only')} text, which doesn't say "
                       f"whether later versions apply; the file headers say \"or later\", "
                       f"so that part is {later}")
        if spdx in terms and later in terms:
            g = next(g for g in summary.groups if spdx in split_and(g.expression))
            out.append(f"{g.where()}: {spdx} without \"or later\"; if that's right, "
                       f"License: needs both terms")
    for t, paths in sorted(summary.notices.items()):
        out.append(f"scancode-specific term {t} in {len(paths)} file(s) "
                   f"({', '.join(paths[:3])}): check these by hand")
    if summary.unlicensed:
        out.append(f"{len(summary.unlicensed)} shipped file(s) have no license notice "
                   f"(e.g. {', '.join(summary.unlicensed[:3])}); that's common, and they "
                   "fall under the project license")
    if check is not None and summary.expression:
        for problem in check(summary.expression):
            out.append(problem.message)
    return out


# --------------------------------------------------------------------------
# Running scancode in mock

class ScanError(Exception):
    pass


def run_scancode(tree: Path, root: str, output: Path, log: Callable[[str], None],
                 run: Callable = subprocess.run) -> dict[str, Any]:
    """Scan `tree` in a dedicated mock chroot; write and return the JSON."""
    if run is subprocess.run and shutil.which("mock") is None:
        raise ScanError("mock is not installed")
    base = ["mock", "-r", root, "--uniqueext", SCAN_ROOT_EXT, "-q"]
    jobs = str(max(1, min(os.cpu_count() or 1, 16)))
    steps = [
        (["--install", "scancode-toolkit"], "installing scancode-toolkit in the chroot"),
        (["--chroot", "rm -rf /builddir/scan-src /builddir/scan.json"], None),
        (["--copyin", str(tree), "/builddir/scan-src"], "copying the sources in"),
        (["--unpriv", "--chroot",
          f"cd /builddir && scancode --license --strip-root --quiet -n {jobs} "
          "--ignore '.git' --json /builddir/scan.json scan-src"],
         "scanning (this can take a few minutes for large projects)"),
        (["--copyout", "/builddir/scan.json", str(output)], None),
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    logfile = output.with_suffix(".log")
    with logfile.open("w") as lf:
        for args, msg in steps:
            if msg:
                log(f"  {msg}")
            proc = run(base + args, stdout=lf, stderr=subprocess.STDOUT)
            if proc.returncode != 0:
                raise ScanError(f"{' '.join(args[:2])} failed; see {logfile}")
    try:
        return json.loads(output.read_text())
    except (OSError, ValueError) as e:
        raise ScanError(f"can't read {output}: {e}") from e
