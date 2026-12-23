"""Autotools detector (static parsing of configure.ac and Makefile.am)."""

from __future__ import annotations

import re
from pathlib import Path

from . import Detection, Detector
from ...resolve import Want
from .common import pick_options, read, walk_files

_OPS = {">=", "<=", "=", ">", "<", "!="}


def m4_calls(text: str, macro: str) -> list[list[str]]:
    """Arguments of every MACRO(...) call, m4 quotes ([ ]) removed."""
    return [args for _, _, args in m4_call_ranges(text, macro)]


def m4_call_ranges(text: str, macro: str) -> list[tuple[int, int, list[str]]]:
    """(start, end, args) for every MACRO(...) call, m4 quotes ([ ]) removed."""
    out = []
    for m in re.finditer(rf"(?<!\w){macro}\s*\(", text):
        depth, bracket, i = 1, 0, m.end()
        args, buf = [], []
        while i < len(text) and depth:
            ch = text[i]
            if ch == "[":
                bracket += 1
                if bracket == 1:
                    i += 1
                    continue
            elif ch == "]":
                bracket -= 1
                if bracket == 0:
                    i += 1
                    continue
            elif not bracket:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        break
                elif ch == "," and depth == 1:
                    args.append("".join(buf).strip())
                    buf = []
                    i += 1
                    continue
            buf.append(ch)
            i += 1
        args.append("".join(buf).strip())
        out.append((m.start(), i + 1, args))
    return out


def m4_call_spans(text: str, macro: str) -> list[tuple[int, list[str]]]:
    """(start offset, args) for each MACRO(...) call."""
    return [(start, args) for start, _, args in m4_call_ranges(text, macro)]


def conditional_ranges(text: str) -> list[tuple[int, int]]:
    """Offsets covered by shell if/case blocks and AS_IF/AS_CASE arguments."""
    ranges = []
    stack = []
    for m in re.finditer(r"(?m)(?:^|[;\s])(if|case|fi|esac)(?=[\s;])", text):
        word = m[1]
        if word in ("if", "case"):
            stack.append((word, m.start(1)))
        else:
            want = "if" if word == "fi" else "case"
            while stack:
                opener, start = stack.pop()
                if opener == want:
                    ranges.append((start, m.end(1)))
                    break
    for macro in ("AS_IF", "AS_CASE"):
        for m in re.finditer(rf"(?<!\w){macro}\s*\(", text):
            depth, i = 1, m.end()
            while i < len(text) and depth:
                depth += text[i] == "("
                depth -= text[i] == ")"
                i += 1
            ranges.append((m.end(), i))
    return ranges


def _in_ranges(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in ranges)


def feature_options(text: str) -> dict[str, str]:
    """Dependency -> the AC_ARG_WITH/AC_ARG_ENABLE option that gates it
    ("pkgconfig(foo)", "lib:foo" or "header:foo.h" -> "with-foo"/"enable-foo").

    A check is gated when it sits in the option's action arguments, or in an
    if/case/AS_IF block whose condition tests the option's variable
    ($with_foo, $enable_foo, or a variable the action sets from $withval or
    $enableval). The innermost such block wins. Options that don't select
    features (--enable-static, --enable-debug, ...) don't count."""
    variables: dict[str, str] = {}      # shell variable -> option
    spans: list[tuple[int, int, str]] = []
    for macro, kind in (("AC_ARG_WITH", "with"), ("AC_ARG_ENABLE", "enable")):
        for start, end, args in m4_call_ranges(text, macro):
            if not args or not re.fullmatch(r"[\w-]+", args[0]) or \
                    args[0] in _GENERIC_OPTIONS:
                continue
            option = f"{kind}-{args[0]}"
            variables[f"{kind}_{args[0].replace('-', '_')}"] = option
            for m in re.finditer(r"(\w+)=\"?\$\{?(?:withval|enableval)\b", " ".join(args[2:])):
                variables[m[1]] = option
            spans.append((start, end, option))
    if not variables:
        return {}
    for a, b in conditional_ranges(text):
        nl = text.find("\n", a)
        condition = text[a:nl if nl != -1 else len(text)]
        for m in re.finditer(r"\$\{?(\w+)", condition):
            if m[1] in variables:
                spans.append((a, b, variables[m[1]]))
                break

    def option_at(pos: int) -> str | None:
        around = [(b - a, opt) for a, b, opt in spans if a <= pos < b]
        return min(around)[1] if around else None

    candidates: dict[str, list[str | None]] = {}
    for macro, idx in (("PKG_CHECK_MODULES", 1), ("PKG_CHECK_EXISTS", 0),
                       ("PKG_CHECK_MODULES_STATIC", 1)):
        for pos, args in m4_call_spans(text, macro):
            if len(args) > idx:
                for mod in pkg_modules(args[idx]):
                    candidates.setdefault(f"pkgconfig({mod})", []).append(option_at(pos))
    for macro, idx, kind in (("AC_CHECK_LIB", 0, "lib"), ("AC_SEARCH_LIBS", 1, "lib"),
                             ("AC_CHECK_HEADER", 0, "header"),
                             ("AC_CHECK_HEADERS", 0, "header")):
        for pos, args in m4_call_spans(text, macro):
            if len(args) > idx:
                for name in args[idx].split():
                    if re.fullmatch(r"[\w./+-]+", name):
                        candidates.setdefault(f"{kind}:{name}", []).append(option_at(pos))
    return pick_options(candidates)


# Options that change how things are built, not which features are: a
# dependency checked under them can't be dropped by disabling them.
_GENERIC_OPTIONS = {"static", "shared", "debug", "werror", "maintainer-mode",
                    "silent-rules", "dependency-tracking", "option-checking",
                    "fast-install", "libtool-lock", "pic", "largefile", "rpath",
                    "asan", "ubsan", "sanitizers", "coverage", "profiling"}


def disable_arg(option: str) -> str:
    """with-foo -> --without-foo, enable-foo -> --disable-foo"""
    kind, _, name = option.partition("-")
    return f"--without-{name}" if kind == "with" else f"--disable-{name}"


def pkg_modules(spec: str) -> list[str]:
    """'glib-2.0 >= 2.40 gio-2.0 >= $REQ' -> ['glib-2.0', 'gio-2.0']"""
    mods, skip = [], False
    for tok in spec.split():
        if skip:
            skip = False
            continue
        if tok in _OPS:
            skip = True
            continue
        if "$" in tok or tok.startswith("@"):
            continue
        name = re.split(r"[<>=]", tok, maxsplit=1)[0]
        if name:
            mods.append(name)
    return mods


class AutotoolsDetector(Detector):
    name = "autotools"

    def detect(self, tree: Path) -> Detection | None:
        ac = next((tree / n for n in ("configure.ac", "configure.in")
                   if (tree / n).is_file()), None)
        configure = tree / "configure"
        head = read(configure, limit=4096) if configure.is_file() else ""
        has_configure = "Generated by GNU Autoconf" in head
        # A hand-written configure script (chrony, ffmpeg, ...): run it like a
        # generated one, but less confidently, since it may not take every
        # option %configure passes.
        handwritten = ac is None and not has_configure and \
            bool(re.match(r"#!\s*/\S*/(env\s+)?(ba|da)?sh\b", head))
        if ac is None and not has_configure and not handwritten:
            return None
        if handwritten:
            # With a ready Makefile beside it, configure is often optional: plain
            # make stays first (score 40) and this is the alternative.
            has_makefile = any((tree / n).is_file()
                               for n in ("GNUmakefile", "Makefile", "makefile"))
            det = Detection(name="autotools", score=35 if has_makefile else 50,
                            reason="hand-written configure script in top directory")
            det.notes.append("configure is hand-written, not generated by Autoconf: it may "
                             "not recognise every option %configure passes; check the "
                             "build log, and call ./configure directly if it rejects one")
        else:
            det = Detection(name="autotools", score=80 if ac else 70,
                            reason=f"{ac.name if ac else 'configure'} in top directory")
        det.extra["autoreconf"] = not has_configure and not handwritten
        text = re.sub(r"(?m)^\s*dnl\b.*$", "", read(ac)) if ac else ""

        init = m4_calls(text, "AC_INIT")
        if init:
            args = init[0]
            if args and "$" not in args[0] and "m4_" not in args[0]:
                det.metadata["name"] = args[0]
            if len(args) > 1 and re.fullmatch(r"\d[\w.+~-]*", args[1]):
                det.metadata["version"] = args[1]
            if len(args) > 4 and args[4].startswith("http"):
                det.metadata["url"] = args[4]

        brs = ["make"]
        if re.search(r"\bAC_PROG_CC(_C99|_STDC)?\b", text) or not text:
            brs.append("gcc")
        if re.search(r"\bAC_PROG_CXX\b", text):
            brs.append("gcc-c++")
        if re.search(r"\bAC_PROG_FC|AC_PROG_F77\b", text):
            brs.append("gcc-gfortran")
        if re.search(r"\bAC_PROG_YACC\b", text):
            brs.append("byacc")
        if re.search(r"\b(AC|AM)_PROG_LEX\b", text):
            brs.append("flex")
        libtool = bool(re.search(r"\b(LT_INIT|AC_PROG_LIBTOOL|AM_PROG_LIBTOOL)\b", text))
        det.extra["libtool"] = libtool
        if det.extra["autoreconf"]:
            brs += ["autoconf", "automake"]
            if libtool:
                brs.append("libtool")
            if re.search(r"\bAX_\w+", text):
                brs.append("autoconf-archive")
            if re.search(r"\bAM_GNU_GETTEXT\b", text):
                brs.append("gettext-devel")
            if re.search(r"\bGTK_DOC_CHECK\b", text):
                brs.append("gtk-doc")
                det.notes.append("GTK_DOC_CHECK: autoreconf may need gtkdocize first")
            if re.search(r"\bIT_PROG_INTLTOOL\b", text):
                brs.append("intltool")
        if re.search(r"\bPKG_(CHECK_MODULES|CHECK_EXISTS|PROG_PKG_CONFIG)\b", text):
            brs.append("pkgconfig")
        for macro, idx in (("PKG_CHECK_MODULES", 1), ("PKG_CHECK_EXISTS", 0),
                           ("PKG_CHECK_MODULES_STATIC", 1)):
            for args in m4_calls(text, macro):
                if len(args) > idx:
                    mods = [f"pkgconfig({m})" for m in pkg_modules(args[idx])]
                    brs += mods
                    # An ACTION-IF-NOT-FOUND argument means the check may fail.
                    if mods and macro != "PKG_CHECK_EXISTS" and len(args) > 3 \
                            and args[3].strip():
                        det.notes.append(f"optional/alternative: {', '.join(mods)}")
        if re.search(r"\bAM_GNU_GETTEXT\b|\bIT_PROG_INTLTOOL\b", text):
            brs.append("gettext")

        # Library and header checks whose failure is fatal (AC_MSG_ERROR) and that
        # run unconditionally. Checks inside if/case blocks are usually for other
        # platforms or opt-in features; the build-log loop catches any that matter.
        cond = conditional_ranges(text)

        def fatal(args, idx):
            return len(args) > idx and "AC_MSG_ERROR" in args[idx]

        def words(arg):
            return tuple(dict.fromkeys(x for x in arg.split()
                                       if "$" not in x and x != "\\"))
        wants = []
        for pos, args in m4_call_spans(text, "AC_CHECK_LIB"):
            if args and fatal(args, 3) and words(args[0]) and not _in_ranges(pos, cond):
                wants.append(Want("lib", words(args[0])[:1], "configure.ac AC_CHECK_LIB"))
        for pos, args in m4_call_spans(text, "AC_SEARCH_LIBS"):
            if len(args) > 1 and fatal(args, 3) and words(args[1]) and \
                    not _in_ranges(pos, cond):
                wants.append(Want("lib", words(args[1]), "configure.ac AC_SEARCH_LIBS"))
        for macro in ("AC_CHECK_HEADER", "AC_CHECK_HEADERS"):
            for pos, args in m4_call_spans(text, macro):
                if args and fatal(args, 2) and not _in_ranges(pos, cond):
                    for h in words(args[0]):
                        wants.append(Want("header", (h,), f"configure.ac {macro}"))
        det.wants = list(dict.fromkeys(wants))
        det.extra["feature_options"] = feature_options(text)
        det.extra["configure_args"] = []

        for am in walk_files(tree, names={"Makefile.am"}):
            amt = read(am)
            if re.search(r"(?m)^\s*(TESTS|check_PROGRAMS|check_SCRIPTS)\s*\+?=|^check-local\s*:",
                         amt):
                det.has_tests = True
                break
        if re.search(r"\bAC_CONFIG_TESTDIR\b", text):
            det.has_tests = True
        if not ac:
            # configure without configure.ac: check the generated Makefile.in
            for mi in walk_files(tree, names={"Makefile.in"}):
                if re.search(r"(?m)^check-am:|^check:", read(mi)):
                    det.has_tests = True
                    break

        det.buildrequires = list(dict.fromkeys(brs))
        det.arch_independent = not any(b.startswith("gcc") for b in brs)
        if det.extra["autoreconf"]:
            det.notes.append("no generated configure script: running autoreconf")
        return det
