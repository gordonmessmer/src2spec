"""In-place spec edits via packit's `specfile`, preserving user changes."""

from __future__ import annotations

from pathlib import Path

from specfile import Specfile
from specfile.options import Options, Token, TokenType
from specfile.sections import Section

from ..files import Harvest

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
            install_lines.append(f"%find_lang {macro}")
            lang_files.append(f"{macro}.lang")
        if install_lines:
            idx = _find(secs, "install")
            if idx is None:
                raise ValueError("spec has no %install section")
            body = _body(secs[idx])
            new = [ln for ln in install_lines if ln not in body]
            if new:
                secs[idx] = _section("install", secs[idx].options,
                                     body + new + [""])
                changes += [f"%install: {ln}" for ln in new]

        # main %files
        idx = _find(secs, "files", files_sub)
        if idx is None:
            raise ValueError(f"spec has no %files {files_sub or ''} section")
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

        # -devel subpackage
        if h.devel:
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
                secs.insert(main_idx + 1, _section("files", _opts("devel"),
                                                  data=h.devel + [""]))
                changes += [f"%files devel: {e}" for e in h.devel]
            else:
                data, added = _with_entries(secs[didx], h.devel)
                secs[didx] = _section("files", secs[didx].options, data=data + [""])
                changes += [f"%files devel: {e}" for e in added]
    spec.save()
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


def add_meson_args(spec_path: Path, args: list[str]) -> list[str]:
    """Append arguments to the `%meson` line in %build; return those added."""
    import re
    lines = spec_path.read_text().splitlines(keepends=True)
    for i, ln in enumerate(lines):
        if re.match(r"^%meson(\s|$)", ln):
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
