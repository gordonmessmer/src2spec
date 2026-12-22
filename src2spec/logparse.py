"""Turn build failures in build.log into missing-dependency guesses."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .detect.buildsys.cmake import FIND_MODULES
from .resolve import Want


@dataclass(frozen=True)
class Finding:
    want: Want
    evidence: str    # the log line that triggered it


def _cap(name: str, origin: str) -> Want:
    return Want("capability", (name,), origin)


def _cmake_package(name: str) -> str:
    return FIND_MODULES.get(name, f"cmake({name})")


# autoreconf "possibly undefined macro" prefixes -> package providing the m4 file
_M4_MACROS = [
    (r"^AX_", "autoconf-archive"), (r"^PKG_", "pkgconfig"),
    (r"^(LT_|AC_PROG_LIBTOOL|AM_PROG_LIBTOOL)", "libtool"),
    (r"^AM_GNU_GETTEXT", "gettext-devel"), (r"^AM_PATH_GLIB", "glib2-devel"),
    (r"^GTK_DOC", "gtk-doc"), (r"^GOBJECT_INTROSPECTION", "gobject-introspection-devel"),
    (r"^IT_PROG_INTLTOOL", "intltool"), (r"^YELP_", "yelp-tools"),
    (r"^AM_", "automake"),
]
# Programs whose package name differs from the command and that commonly fail
# during autoreconf/bootstrap.
_PROGRAM_PACKAGES = {"aclocal": "automake", "automake": "automake",
                     "autoconf": "autoconf", "autoreconf": "autoconf",
                     "libtoolize": "libtool", "autopoint": "gettext-devel",
                     "gtkdocize": "gtk-doc", "intltoolize": "intltool",
                     "makeinfo": "texinfo", "pkg-config": "pkgconfig",
                     "ninja": "ninja-build", "yacc": "byacc", "lex": "flex"}

# (regex, function(match) -> Want | None)
_RULES: list[tuple[re.Pattern, callable]] = []


def rule(pattern: str, flags: int = 0):
    def deco(fn):
        _RULES.append((re.compile(pattern, flags), fn))
        return fn
    return deco


# pkg-config
@rule(r"Package '([^']+)', required by '[^']*', not found")
@rule(r"No package '([^']+)' found")
@rule(r"^Package '([^']+)' not found$", re.M)
def _pkgconfig(m):
    return _cap(f"pkgconfig({m[1]})", "pkg-config")


# Meson
@rule(r"ERROR: Dependency \"?([^\"\s]+)\"? not found")
@rule(r"ERROR: Dependency lookup for (\S+) with method")
def _meson_dep(m):
    return _cap(f"pkgconfig({m[1]})", "meson dependency()")


@rule(r"ERROR: Program '?([^'\s]+)'? not found")
def _meson_prog(m):
    return Want("program", (m[1],), "meson find_program()")


@rule(r"ERROR: (?:C|C\+\+|Objective-C) header '([^']+)' not found")
def _meson_header(m):
    return Want("header", (m[1],), "meson header check")


@rule(r"ERROR: (?:C|C\+\+) (?:shared or static )?library '([^']+)' not found")
def _meson_lib(m):
    return Want("lib", (m[1],), "meson find_library()")


# CMake
@rule(r"Could NOT find (\w+)")
@rule(r"Could not find a package configuration file provided by \"([^\"]+)\"")
@rule(r"By not providing \"Find(\w+)\.cmake\"")
def _cmake(m):
    return _cap(_cmake_package(m[1]), "cmake find_package()")


@rule(r"CMake was unable to find a build program corresponding to \"Ninja\"")
def _ninja(m):
    return _cap("ninja-build", "cmake generator")


# Compiler and linker
@rule(r"fatal error: ([\w/.+-]+\.(?:h|hh|hpp|hxx|H)): No such file or directory")
def _header(m):
    return Want("header", (m[1],), "compiler")


@rule(r"cannot find -l([\w.+-]+)")
def _ldlib(m):
    return Want("lib", (m[1],), "linker")


# Shell / tools
@rule(r"(?:^|\s|/)([\w.+-]+): command not found$", re.M)
@rule(r"(?:^|/)(?:sh|dash): \d+: ([\w.+-]+): not found$", re.M)
@rule(r"env: '([^']+)': No such file or directory")
@rule(r"Can't exec \"([\w.+-]+)\"")
@rule(r"autoreconf: failed to run ([\w.+-]+)")
def _program(m):
    prog = m[1].rsplit("/", 1)[-1]
    if prog in _PROGRAM_PACKAGES:
        return _cap(_PROGRAM_PACKAGES[prog], "missing tool")
    return Want("program", (prog,), "missing tool")


@rule(r"possibly undefined macro: (\w+)")
def _m4(m):
    for pat, pkg in _M4_MACROS:
        if re.match(pat, m[1]):
            return _cap(pkg, f"autoconf macro {m[1]}")
    return None


# configure: error: "libevent not found" / "yacc not found" / foo is required
@rule(r"configure: error: [\"']?(?:the )?([\w.+-]+)[\"']? (?:library )?(?:not found|"
      r"is required|is needed|was not found)", re.I)
def _configure(m):
    name = m[1]
    if name in _PROGRAM_PACKAGES:
        return _cap(_PROGRAM_PACKAGES[name], "configure")
    # Could be a program, a library, or a pkg-config module: try in that order.
    bare = name.removeprefix("lib")
    return Want("any", (name, bare), "configure")


_CHECKING_LIB = re.compile(r"^checking for \S+ in -l([\w.+-]+)(?: -l\S+)*\.\.\. no$")
_CHECKING_HDR = re.compile(r"^checking for ([\w/.+-]+\.h)\.\.\. no$")


def _configure_context(log: str) -> list[tuple[int, Finding]]:
    """Libraries/headers configure tried (and failed) right before a fatal error.

    Custom configure macros (htop's curses search) don't produce recognisable
    error text, but the preceding 'checking for X in -lY... no' lines do.
    """
    out = []
    lines = log.splitlines(keepends=True)
    offset = 0
    offsets = []
    for ln in lines:
        offsets.append(offset)
        offset += len(ln)
    for i, ln in enumerate(lines):
        if not ln.startswith("configure: error:"):
            continue
        libs, headers = [], []
        for prev in reversed(lines[max(0, i - 80):i]):
            prev = prev.strip()
            if not prev.startswith("checking "):
                break
            if (m := _CHECKING_LIB.match(prev)):
                libs.insert(0, m[1])
            elif (m := _CHECKING_HDR.match(prev)):
                headers.insert(0, m[1])
        if libs:
            out.append((offsets[i], Finding(Want("lib", tuple(dict.fromkeys(libs)),
                                                 "configure library search"),
                                            ln.strip())))
        for h in dict.fromkeys(headers):
            out.append((offsets[i], Finding(Want("header", (h,), "configure header check"),
                                            ln.strip())))
    return out


def analyze(log: str) -> list[Finding]:
    """Findings in order of appearance, de-duplicated by Want."""
    found: dict[Want, Finding] = {}
    positioned = _configure_context(log)
    for regex, fn in _RULES:
        for m in regex.finditer(log):
            want = fn(m)
            if want is None:
                continue
            line = log[log.rfind("\n", 0, m.start()) + 1: log.find("\n", m.end())
                       if log.find("\n", m.end()) != -1 else len(log)]
            positioned.append((m.start(), Finding(want, line.strip())))
    for _, finding in sorted(positioned, key=lambda x: x[0]):
        found.setdefault(finding.want, finding)
    return list(found.values())
