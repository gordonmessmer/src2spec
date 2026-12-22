"""Projects without a build system: executable scripts, man pages, completions.

Only used when the tree has no build files at all, so helper scripts in
ordinary C projects don't compete with the real build system. Which scripts
to install is a guess; the CLI asks the user to confirm or edit the list.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import Detection, Detector
from .common import read

# Any of these means a real build system is present.
BUILD_FILES = {"meson.build", "CMakeLists.txt", "configure", "configure.ac", "configure.in",
               "Makefile", "GNUmakefile", "makefile", "Makefile.am", "setup.py",
               "pyproject.toml", "setup.cfg", "Cargo.toml", "go.mod", "Makefile.PL",
               "Build.PL", "package.json", "SConstruct", "wscript", "build.zig"}
SCRIPT_DIRS = ("", "bin", "scripts", "src")
# Helper scripts that aren't the program itself.
_HELPER_RE = re.compile(r"^(install|uninstall|setup|autogen|bootstrap|build|release|"
                        r"test|tests|run[-_]tests?|ci|lint|format|update|deploy)"
                        r"([-_.].*)?$|_test\.\w+$|^test_", re.IGNORECASE)
_SHEBANG_RE = re.compile(r"^#!\s*(\S+)(?:\s+(\S+))?")
_MAN_RE = re.compile(r"^[\w.+-]+\.([1-8])$")


def _interpreter(path: Path) -> str | None:
    try:
        with path.open("rb") as f:
            first = f.readline(200).decode("utf-8", "replace")
    except OSError:
        return None
    m = _SHEBANG_RE.match(first)
    if not m:
        return None
    prog = m[2] if m[1].endswith("/env") and m[2] else m[1]
    return prog.rsplit("/", 1)[-1]


class ScriptsDetector(Detector):
    name = "scripts"

    def detect(self, tree: Path) -> Detection | None:
        if any((tree / f).exists() for f in BUILD_FILES) or any(tree.glob("*.pro")):
            return None
        scripts, python = [], []
        for sub in SCRIPT_DIRS:
            d = tree / sub if sub else tree
            if not d.is_dir():
                continue
            for p in sorted(d.iterdir()):
                if not p.is_file() or _HELPER_RE.search(p.name):
                    continue
                interp = _interpreter(p)
                if interp is None:
                    continue
                rel = str(p.relative_to(tree))
                scripts.append(rel)
                if interp.startswith("python"):
                    python.append(rel)
        if not scripts:
            return None

        det = Detection(name="scripts", score=30,
                        reason=f"no build system; {len(scripts)} executable script(s)")
        det.arch_independent = True
        det.extra["scripts"] = scripts
        det.extra["python_scripts"] = python

        man = []
        for d in (tree, tree / "man", tree / "doc", tree / "docs"):
            if d.is_dir():
                man += [(str(p.relative_to(tree)), _MAN_RE.match(p.name)[1])
                        for p in sorted(d.iterdir()) if p.is_file() and _MAN_RE.match(p.name)]
        det.extra["man_pages"] = man

        completions = []
        for d in (tree / "completions", tree / "completion", tree / "contrib",
                  tree / "shell-completion"):
            if not d.is_dir():
                continue
            for p in sorted(d.rglob("*")):
                if not p.is_file():
                    continue
                rel = str(p.relative_to(tree))
                if p.suffix == ".bash" or "bash" in p.parent.name:
                    completions.append((rel, "%{bash_completions_dir}", p.stem))
                elif p.name.startswith("_") or "zsh" in p.parent.name:
                    completions.append((rel, "%{zsh_completions_dir}",
                                        p.name if p.name.startswith("_") else f"_{p.stem}"))
                elif p.suffix == ".fish":
                    completions.append((rel, "%{fish_completions_dir}", p.name))
        det.extra["completions"] = completions

        bats = sorted(str(p.relative_to(tree)) for p in tree.rglob("*.bats"))
        det.extra["bats_dir"] = str(Path(bats[0]).parent) if bats else None
        det.has_tests = bool(bats)

        det.buildrequires = []
        if python:
            det.buildrequires.append("python3-devel")      # for %py3_shebang_fix
        if bats:
            det.buildrequires.append("bats")
        det.notes.append("rpm adds Requires for script interpreters automatically, but not "
                         "for commands the scripts run (curl, jq, ...); add those by hand")
        return det
