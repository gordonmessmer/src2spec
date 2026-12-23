"""In-place spec edits via packit's `specfile`, preserving user changes."""

from __future__ import annotations

import re
from pathlib import Path

from specfile import Specfile
from specfile.options import Options, Token, TokenType
from specfile.sections import Section

from ..files import Harvest, Listed

TODO_MARK = "harvested from the mock build"


def _opts(*words: str) -> Options:
    tokens: list[Token] = []
    for i, w in enumerate(words):
        if i:
            tokens.append(Token(TokenType.WHITESPACE, " "))
        tokens.append(Token(TokenType.DEFAULT, w))
    return Options(tokens)


def _section(name: str, options: Options | None, data: list[str]) -> Section:
    has_opts = options is not None and str(options).strip()
    return Section(name, options=options, delimiter=" " if has_opts else "", data=data)


def _parse_id(section: Section) -> tuple[str, str | None, list[str]]:
    """Return (name, subpackage, -f files) from a section id like 'files -f x.lang devel'."""
    words = section.id.split()
    name, rest = words[0], words[1:]
    sub, fs = None, []
    i = 0
    while i < len(rest):
        if rest[i] in ("-f", "-n") and i + 1 < len(rest):
            if rest[i] == "-f":
                fs.append(rest[i + 1])
            else:
                sub = sub or f"-n {rest[i + 1]}"
            i += 2
            continue
        if not rest[i].startswith("-") and sub is None:
            sub = rest[i]
        i += 1
    return name, sub, fs


def _find(secs, name: str, sub: str | None = None) -> int | None:
    for i, s in enumerate(secs):
        n, sp, _ = _parse_id(s)
        if n == name and sp == sub:
            return i
    return None


def _body(section: Section) -> list[str]:
    lines = list(section)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _with_entries(section: Section, entries: list[str]) -> tuple[list[str], list[str]]:
    lines = [ln for ln in _body(section) if TODO_MARK not in ln]
    added = [e for e in entries if e not in lines]
    return lines + added, added


def apply_harvest(spec_path: Path, h: Harvest, name: str,
                  files_sub: str | None = None) -> list[str]:
    """Merge harvested entries into the spec; return human-readable changes.

    files_sub selects the %files section that receives main-package entries,
    e.g. "-n python3-foo" for Python libraries.
    """
    changes: list[str] = []
    spec = Specfile(str(spec_path), autosave=False)
    with spec.sections() as secs:
        # %install additions (cleanup and %find_lang)
        install_lines = list(h.install_extra)
        lang_files = []
        for domain in h.lang_domains:
            macro = "%{name}" if domain == name else domain
            gnome = " --with-gnome" if domain in h.gnome_help else ""
            install_lines.append(f"%find_lang {macro}{gnome}")
            lang_files.append(f"{macro}.lang")
        if install_lines:
            idx = _find(secs, "install")
            if idx is None:
                raise ValueError("spec has no %install section")
            body = _body(secs[idx])
            for i, ln in enumerate(body):
                if ln + " --with-gnome" in install_lines:
                    body[i] = ln + " --with-gnome"
            new = [ln for ln in install_lines if ln not in body]
            if new or body != _body(secs[idx]):
                secs[idx] = _section("install", secs[idx].options,
                                     body + new + [""])
                changes += [f"%install: {ln}" for ln in new]

        if h.header_only and _ships_binaries(secs, files_sub):
            from ..files import undo_header_only
            from dataclasses import replace
            h = replace(h, notes=list(h.notes), requires=dict(h.requires))
            undo_header_only(h)
        if h.header_only or _is_header_only_spec(secs):
            changes += _apply_header_only(secs, h, files_sub)
            h = _merged_into_devel(h)

        # main %files
        idx = _find(secs, "files", files_sub)
        if idx is None and h.header_only:
            pass        # no base package: everything went to -devel above
        elif idx is None:
            raise ValueError(f"spec has no %files {files_sub or ''} section")
        else:
            changes += _merge_main_files(secs, idx, h, lang_files, files_sub)

        # -devel subpackage
        if h.devel:
            changes += _merge_devel(secs, h, files_sub)
        devel_requires = h.requires.get("devel", [])
        if h.header_only:
            devel_requires = sorted(set(devel_requires) | set(h.requires.get("main", [])))
        if devel_requires:
            changes += _add_subpackage_requires(secs, "devel", devel_requires)

        # %check validation (desktop files, AppStream metadata)
        if h.check_lines:
            idx = _find(secs, "check")
            if idx is None:
                first_files = min(i for i, x in enumerate(secs) if _parse_id(x)[0] == "files")
                pos = next((i for i in range(first_files) if _parse_id(secs[i])[0]
                            in ("post", "preun", "postun")), first_files)
                secs.insert(pos, _section("check", None, []))
                idx = pos
            body = _body(secs[idx])
            new = [ln for ln in h.check_lines if ln not in body]
            if new:
                secs[idx] = _section("check", secs[idx].options, body + new + [""])
                changes += [f"%check: {ln}" for ln in new]

        # Scriptlets, placed before the first %files section in Fedora's usual order.
        for name_ in ("post", "preun", "postun"):
            lines = h.scriptlets.get(name_)
            if not lines:
                continue
            idx = _find(secs, name_)
            if idx is None:
                first_files = min(i for i, x in enumerate(secs) if _parse_id(x)[0] == "files")
                secs.insert(first_files, _section(name_, None, []))
                idx = first_files
            body = _body(secs[idx])
            new = [ln for ln in lines if ln not in body]
            if new:
                secs[idx] = _section(name_, secs[idx].options, body + new + [""])
                changes += [f"%{name_}: {ln}" for ln in new]
    spec.save()
    if h.header_only:
        changes += _header_only_preamble(spec_path)
    if h.buildrequires:
        changes += [f"BuildRequires: {b}" for b in add_buildrequires(spec_path,
                                                                     h.buildrequires)]
    if h.requires.get("main") and not h.header_only:
        changes += [f"Requires: {r}" for r in add_requires(spec_path, h.requires["main"])]
    return changes


def _add_subpackage_requires(secs, sub: str, reqs: list[str]) -> list[str]:
    idx = _find(secs, "package", sub)
    if idx is None:
        return []
    body = _body(secs[idx])
    have = {ln.split(None, 1)[1].strip() for ln in body
            if ln.startswith("Requires:") and len(ln.split(None, 1)) == 2}
    new = [r for r in reqs if r not in have]
    if not new:
        return []
    last = max((i for i, ln in enumerate(body) if ln.startswith("Requires:")),
               default=len(body) - 1)
    body[last + 1:last + 1] = [f"Requires:       {r}" for r in new]
    secs[idx] = _section("package", secs[idx].options, body + [""])
    return [f"%package {sub}: Requires: {r}" for r in new]


def add_requires(spec_path: Path, reqs: list[str]) -> list[str]:
    """Add Requires to the main package's preamble; return those added."""
    import re
    text = spec_path.read_text()
    head, sep, rest = text.partition("\n%description")
    have = set(re.findall(r"(?m)^Requires:\s*(.+?)\s*$", head))
    new = [r for r in dict.fromkeys(reqs) if r not in have]
    if not new:
        return []
    lines = head.splitlines(keepends=True)
    anchor = max((i for i, ln in enumerate(lines) if ln.startswith("Requires:")), default=None)
    if anchor is None:
        anchor = max((i for i, ln in enumerate(lines)
                      if re.match(r"^(BuildRequires|Source\d*|URL|License):", ln)), default=None)
        if anchor is None:
            return []
        insert = ["\n"] + [f"Requires:       {r}\n" for r in new]
    else:
        insert = [f"Requires:       {r}\n" for r in new]
    lines[anchor + 1:anchor + 1] = insert
    spec_path.write_text("".join(lines) + sep + rest)
    return new


def _ships_binaries(secs, files_sub: str | None) -> bool:
    """The spec already packages more than license/doc files in its base package."""
    idx = _find(secs, "files", files_sub)
    if idx is None:
        return False
    return any(ln.strip() and not ln.lstrip().startswith(("%license", "%doc", "#"))
               for ln in _body(secs[idx]))


_DIRECTIVE_RE = re.compile(r"^%(\w+)(\([^)]*\))?\s*")
_BRACE_RE = re.compile(r"\{([^{}]*,[^{}]*)\}")


def _braces(pattern: str) -> list[str]:
    """Expand rpm glob braces: lib{,.*} -> lib, lib.*"""
    m = _BRACE_RE.search(pattern)
    if not m:
        return [pattern]
    return [x for alt in m[1].split(",")
            for x in _braces(pattern[:m.start()] + alt + pattern[m.end():])]


def listed_paths(spec_path: Path) -> Listed:
    """The paths the spec's %files sections package, with macros expanded.

    Both branches of conditionals count, and %exclude lines don't; entries
    that aren't absolute paths (%doc README) are skipped. A spec rpm can't
    parse yields nothing (the build reports the error)."""
    try:
        return _listed_paths(Specfile(str(spec_path), autosave=False))
    except Exception:       # specfile raises RPMException and others
        return Listed()


def _listed_paths(spec: Specfile) -> Listed:
    listed = Listed()
    dir_lines: set[str] = set()
    whole: set[str] = set()
    with spec.sections() as secs:
        for sec in secs:
            if _parse_id(sec)[0] != "files":
                continue
            for line in sec:
                line = line.strip()
                directives = []
                while (m := _DIRECTIVE_RE.match(line)) and not line.startswith("%{"):
                    directives.append(m[1])
                    line = line[m.end():]
                if not line or line.startswith("#") or "exclude" in directives \
                        or {"if", "ifarch", "ifnarch", "else", "elif", "endif",
                            "defattr"} & set(directives):
                    continue
                for word in spec.expand(line).split():
                    if not word.startswith("/"):
                        continue
                    for path in _braces(word):
                        path = path.rstrip("/") or "/"
                        listed.entries.append(path)
                        (dir_lines if "dir" in directives else whole).add(path)
    listed.dirs_only = dir_lines - whole
    return listed


def spec_ships_binaries(spec_path: Path, files_sub: str | None = None) -> bool:
    spec = Specfile(str(spec_path), autosave=False)
    with spec.sections() as secs:
        return _ships_binaries(secs, files_sub)


def _merge_main_files(secs, idx: int, h: Harvest, lang_files: list[str],
                      files_sub: str | None) -> list[str]:
    changes = []
    data, added = _with_entries(secs[idx], h.main)
    _, _, existing_fs = _parse_id(secs[idx])
    fs = existing_fs + [f for f in lang_files if f not in existing_fs]
    if fs != existing_fs:
        words = files_sub.split() if files_sub else []
        opts = _opts(*words, *[w for f in fs for w in ("-f", f)])
    else:
        opts = secs[idx].options
    secs[idx] = _section("files", opts, data + [""])
    changes += [f"%files: {e}" for e in added]
    changes += [f"%files: -f {f}" for f in fs if f not in existing_fs]
    return changes


def _merge_devel(secs, h: Harvest, files_sub: str | None) -> list[str]:
    changes = []
    if _find(secs, "package", "devel") is None:
        desc_idx = _find(secs, "description")
        insert_at = (desc_idx + 1) if desc_idx is not None else 1
        secs.insert(insert_at, _section("package", _opts("devel"), data=[
            "Summary:        Development files for %{name}",
            "Requires:       %{name}%{?_isa} = %{version}-%{release}",
            "",
        ]))
        secs.insert(insert_at + 1, _section("description", _opts("devel"), data=[
            "The %{name}-devel package contains libraries and header files for",
            "developing applications that use %{name}.",
            "",
        ]))
        changes.append("added %package devel")
    didx = _find(secs, "files", "devel")
    if didx is None:
        main_idx = _find(secs, "files", files_sub)
        if main_idx is None:
            main_idx = max(i for i, x in enumerate(secs) if _parse_id(x)[0] != "changelog")
        secs.insert(main_idx + 1, _section("files", _opts("devel"), data=h.devel + [""]))
        changes += [f"%files devel: {e}" for e in h.devel]
    else:
        data, added = _with_entries(secs[didx], h.devel)
        secs[didx] = _section("files", secs[didx].options, data=data + [""])
        changes += [f"%files devel: {e}" for e in added]
    return changes


_STATIC_PROVIDES = "Provides:       %{name}-static = %{version}-%{release}"


def _is_header_only_spec(secs) -> bool:
    """A spec already converted to the header-only layout."""
    idx = _find(secs, "package", "devel")
    return idx is not None and any(ln.strip() == _STATIC_PROVIDES for ln in secs[idx]) \
        and _find(secs, "files") is None


def _merged_into_devel(h: Harvest) -> Harvest:
    from dataclasses import replace
    devel = h.devel + [e for e in h.main if e not in h.devel]
    return replace(h, main=[], devel=devel, header_only=True)


def _header_only_preamble(spec_path: Path) -> list[str]:
    """No debuginfo (nothing compiled is installed) and an arched base package."""
    import re
    text = spec_path.read_text()
    changes = []
    head, sep, rest = text.partition("\n%description")
    # The base package must not be noarch (tests run on every architecture).
    new_head = re.sub(r"(?m)^BuildArch:\s*noarch\s*\n(\n(?=\n))?", "", head)
    if new_head != head:
        changes.append("removed BuildArch: noarch from the base package")
    if changes:
        spec_path.write_text(new_head + sep + rest)
    if disable_debuginfo(spec_path):
        changes.append("%global debug_package %{nil}")
    return changes


def disable_debuginfo(spec_path: Path) -> bool:
    """Add `%global debug_package %{nil}` at the top; True if added."""
    import re
    text = spec_path.read_text()
    if re.search(r"(?m)^%(global|define)\s+debug_package\s+%\{nil\}", text):
        return False
    spec_path.write_text("%global debug_package %{nil}\n\n" + text)
    return True


def _apply_header_only(secs, h: Harvest, files_sub: str | None) -> list[str]:
    """Convert to the header-only layout: -devel only, Provides -static."""
    changes: list[str] = []
    # -devel package: Provides -static, no Requires on the (absent) base package.
    pidx = _find(secs, "package", "devel")
    if pidx is None:
        desc_idx = _find(secs, "description")
        insert_at = (desc_idx + 1) if desc_idx is not None else 1
        secs.insert(insert_at, _section("package", _opts("devel"), data=[
            "Summary:        Development files for %{name}", ""]))
        secs.insert(insert_at + 1, _section("description", _opts("devel"), data=[
            "The %{name}-devel package contains the %{name} header-only library.", ""]))
        pidx = insert_at
        changes.append("added %package devel")
    body = [ln for ln in _body(secs[pidx]) if not ln.startswith("Requires:       %{name}")]
    if _STATIC_PROVIDES not in body:
        body.append(_STATIC_PROVIDES)
        changes.append("%package devel: Provides: %{name}-static = %{version}-%{release}")
    if h.devel_noarch and not any(ln.startswith("BuildArch:") for ln in body):
        body.append("BuildArch:      noarch")
        changes.append("%package devel: BuildArch: noarch")
    secs[pidx] = _section("package", secs[pidx].options, body + [""])

    # The base package's %license/%doc lines move to %files devel; the base
    # %files section goes away so no (empty) base package is built.
    midx = _find(secs, "files", files_sub)
    if midx is not None:
        moved = [ln for ln in _body(secs[midx]) if ln.strip() and TODO_MARK not in ln]
        del secs[midx]
        didx = _find(secs, "files", "devel")
        if didx is None:
            secs.insert(midx, _section("files", _opts("devel"), data=moved + [""]))
        else:
            data, _ = _with_entries(secs[didx], moved)
            secs[didx] = _section("files", secs[didx].options, data=data + [""])
        changes.append("removed the base package's %files (header-only library)")
    return changes


def has_check(spec_path: Path) -> bool:
    spec = Specfile(str(spec_path), autosave=False)
    with spec.sections() as secs:
        idx = _find(secs, "check")
        return idx is not None and any(ln.strip() for ln in secs[idx])


def remove_todo(spec_path: Path) -> bool:
    """Drop the %files placeholder comment once the file list is complete."""
    text = spec_path.read_text()
    lines = [ln for ln in text.splitlines(keepends=True) if TODO_MARK not in ln]
    new = "".join(lines)
    if new != text:
        spec_path.write_text(new)
        return True
    return False


def remove_buildrequires(spec_path: Path, brs: list[str]) -> list[str]:
    """Remove 'BuildRequires: X' lines naming exactly one of brs; return removed."""
    import re
    wanted = set(brs)
    removed, out = [], []
    for line in spec_path.read_text().splitlines(keepends=True):
        m = re.match(r"^BuildRequires:\s*(\S+)\s*$", line)
        if m and m[1] in wanted:
            removed.append(m[1])
            continue
        out.append(line)
    if removed:
        spec_path.write_text("".join(out))
    return removed


def buildrequires(spec_path: Path) -> list[str]:
    import re
    return re.findall(r"(?m)^BuildRequires:\s*(\S+)\s*$", spec_path.read_text())


def add_buildrequires(spec_path: Path, brs: list[str]) -> list[str]:
    """Append BuildRequires after the last existing one; return those added."""
    import re
    existing = set(buildrequires(spec_path))
    new = [b for b in dict.fromkeys(brs) if b not in existing]
    if not new:
        return []
    lines = spec_path.read_text().splitlines(keepends=True)
    last = max((i for i, ln in enumerate(lines) if ln.startswith("BuildRequires:")),
               default=None)
    if last is None:
        # After Source/URL lines in the preamble.
        last = max(i for i, ln in enumerate(lines)
                   if re.match(r"^(Source\d*|URL|License):", ln))
    insert = [f"BuildRequires:  {b}\n" for b in new]
    lines[last + 1:last + 1] = insert
    spec_path.write_text("".join(lines))
    return new


def add_macro_args(spec_path: Path, macro: str, args: list[str]) -> list[str]:
    """Append arguments to the `%<macro>` line in %build; return those added."""
    import re
    lines = spec_path.read_text().splitlines(keepends=True)
    for i, ln in enumerate(lines):
        if re.match(rf"^%{re.escape(macro)}(\s|$)", ln):
            # Join a backslash-continued invocation to see existing arguments.
            j = i
            while lines[j].rstrip("\n").endswith("\\") and j + 1 < len(lines):
                j += 1
            current = "".join(lines[i:j + 1])
            new = [a for a in args if a not in current]
            if not new:
                return []
            last = lines[j].rstrip("\n")
            lines[j] = last + "".join(f" {a}" for a in new) + "\n"
            spec_path.write_text("".join(lines))
            return new
    return []


def add_meson_args(spec_path: Path, args: list[str]) -> list[str]:
    return add_macro_args(spec_path, "meson", args)


def _rewrite_check(spec_path: Path, transform) -> bool:
    """Apply transform(lines) -> lines to the %check body; True if changed."""
    spec = Specfile(str(spec_path), autosave=False)
    changed = False
    with spec.sections() as secs:
        idx = _find(secs, "check")
        if idx is None:
            return False
        body = _body(secs[idx])
        new = transform(list(body))
        if new != body:
            secs[idx] = _section("check", secs[idx].options, new + [""])
            changed = True
    if changed:
        spec.save()
    return changed


def _comment(reason: str) -> list[str]:
    import textwrap
    return ["# " + ln for ln in textwrap.wrap(reason, 76)]


def _ere_escape(s: str) -> str:
    import re
    return re.sub(r"([.\\\[\]()*+?^$|{}])", r"\\\1", s)


def skip_tests(spec_path: Path, framework: str, names: list[str], reason: str) -> bool:
    """Exclude specific tests (ctest/pytest), with a justification comment."""
    import re
    if framework == "ctest":
        regex = "^(" + "|".join(_ere_escape(n) for n in names) + ")$"
        def t(lines):
            out = []
            for ln in lines:
                if re.match(r"^%ctest\b", ln) and "--exclude-regex" not in ln:
                    out += _comment(reason)
                    ln = f"{ln} --exclude-regex '{regex}'"
                out.append(ln)
            return out
    elif framework == "pytest":
        funcs = list(dict.fromkeys(re.sub(r"\[.*\]$", "", n.rsplit("::", 1)[-1])
                                   for n in names))
        expr = " and ".join(f"not {f}" for f in funcs)
        def t(lines):
            out = []
            for ln in lines:
                if re.match(r"^%pytest\b", ln) and " -k " not in ln:
                    out += _comment(reason)
                    ln = f"{ln} -k '{expr}'"
                out.append(ln)
            return out
    else:
        return False
    return _rewrite_check(spec_path, t)


_TEST_CMD = (r"^(%meson_test|%ctest|%pytest|"
             r"(%make_build|%\{make_build\}|make)(\s+\S+=\S+)*\s+(check|test|tests))(\s|$)")


def ignore_test_failures(spec_path: Path, reason: str) -> bool:
    """Append '|| :' to the test command, with a justification comment."""
    import re
    def t(lines):
        out = []
        for ln in lines:
            if re.match(_TEST_CMD, ln) and not ln.rstrip().endswith("|| :"):
                out += _comment(reason)
                ln = f"{ln} || :"
            out.append(ln)
        return out
    return _rewrite_check(spec_path, t)


def disable_tests(spec_path: Path, reason: str) -> bool:
    """Turn %check off with the `%bcond check 0` convention.

    The justification goes above the bcond; `rpmbuild --with check` (or
    `mock --with check`) still runs the tests. Commenting the command out
    instead would leave macros in comments, which rpmlint flags.
    """
    import re
    text = spec_path.read_text()
    if re.search(r"(?m)^%bcond\s+check\b", text):
        return False
    changed = _rewrite_check(spec_path, lambda lines: (
        lines if any(ln.strip() == "%if %{with check}" for ln in lines)
        else ["%if %{with check}", *lines, "%endif"]))
    if not changed:
        return False
    text = spec_path.read_text()
    m = re.search(r"(?m)^Name:", text)
    pos = m.start() if m else 0
    block = "\n".join([*_comment(reason), "%bcond check 0", "", ""])
    spec_path.write_text(text[:pos] + block + text[pos:])
    return True


def relative_docs(spec_path: Path) -> list[str]:
    """Files named in relative `%doc` lines (not absolute or macro paths)."""
    out = []
    for ln in spec_path.read_text().splitlines():
        if ln.startswith("%doc "):
            out += [w for w in ln.split()[1:] if not w.startswith(("/", "%"))]
    return out


def move_docs_to_install(spec_path: Path, keep: list[str]) -> bool:
    """Replace relative %doc lines with an install into %{_pkgdocdir}.

    A relative %doc makes rpmbuild wipe %{_pkgdocdir} first, which silently
    discards documentation installed by the upstream build system.
    """
    import re
    text = spec_path.read_text()
    lines = text.splitlines(keepends=True)
    lines = [ln for ln in lines
             if not (ln.startswith("%doc ") and
                     all(not w.startswith(("/", "%")) for w in ln.split()[1:]))]
    new = "".join(lines)
    if keep:
        cmd = f"install -Dpm 0644 -t %{{buildroot}}%{{_pkgdocdir}} {' '.join(keep)}\n"
        new = re.sub(r"(?ms)(^%install\n.*?)(\n(?=%\w))", lambda m: m[1] + cmd + m[2],
                     new, count=1)
    if new == text:
        return False
    spec_path.write_text(new)
    return True
