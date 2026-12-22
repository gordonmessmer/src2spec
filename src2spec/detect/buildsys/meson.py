"""Meson detector (static parsing of meson.build files; nothing is executed)."""

from __future__ import annotations

import re
from pathlib import Path

from ...resolve import Want
from . import Detection, Detector

# dependency() names that are not pkg-config modules.
_SPECIAL_DEPS = {"threads", "openmp", "dl", "m", "intl", "iconv", "mpi", "boost",
                 "gtest", "gmock", "python3", "python", "llvm", "qt5", "qt6",
                 "curses", "appleframeworks", "blocks", "cuda", "dub", "hdf5",
                 "jni", "libwmf", "netcdf", "objfw", "pcap", "cups", "shaderc",
                 "valgrind", "vulkan", "zlib", "", "gl", "glut", "sdl2", "wxwidgets"}
# Special names with a known Fedora BuildRequires.
_SPECIAL_BR = {"zlib": "pkgconfig(zlib)", "gtest": "pkgconfig(gtest)",
               "gmock": "pkgconfig(gmock)", "vulkan": "pkgconfig(vulkan)",
               "valgrind": "pkgconfig(valgrind)", "curses": "pkgconfig(ncursesw)",
               "gl": "pkgconfig(gl)", "sdl2": "pkgconfig(sdl2)",
               "python3": "python3-devel", "boost": "boost-devel",
               "openmp": "libgomp", "cups": "cups-devel"}
_SKIP_PROGRAMS = {"python", "python3", "sh", "bash", "env", "meson", "ninja",
                  "pkg-config", "pkgconf"}
_LANG_BR = {"c": "gcc", "cpp": "gcc-c++", "objc": "gcc-objc", "objcpp": "gcc-objc++",
            "fortran": "gcc-gfortran", "vala": "vala", "rust": "rust", "d": "ldc",
            "cython": "python3-Cython", "cuda": None, "java": "java-devel",
            "cs": "mono-devel", "swift": None, "nasm": "nasm"}


def _strip_comments(text: str) -> str:
    out = []
    for line in text.splitlines():
        # Remove '#' comments not inside a string (good enough for meson.build).
        in_str, buf = False, []
        for ch in line:
            if ch == "'":
                in_str = not in_str
            if ch == "#" and not in_str:
                break
            buf.append(ch)
        out.append("".join(buf))
    return "\n".join(out)


def _call_args(text: str, func: str) -> list[str]:
    """Return the raw argument text of every top-level `func(...)` call."""
    results = []
    for m in re.finditer(rf"(?<![\w.]){func}\s*\(", text):
        depth, i = 1, m.end()
        in_str = False
        while i < len(text) and depth:
            ch = text[i]
            if ch == "'" and text[i - 1] != "\\":
                in_str = not in_str
            elif not in_str:
                depth += ch == "("
                depth -= ch == ")"
            i += 1
        results.append(text[m.end(): i - 1])
    return results


def _method_args(text: str, method: str) -> list[str]:
    """Argument text of every `<obj>.method(...)` call."""
    return _call_args(text.replace(f".{method}(", f" __m_{method}("), f"__m_{method}")


def _split_args(args: str) -> tuple[list[str], dict[str, str]]:
    """Split meson call args into positional and keyword (raw text) parts."""
    parts, depth, in_str, buf = [], 0, False, []
    for i, ch in enumerate(args):
        if ch == "'" and (i == 0 or args[i - 1] != "\\"):
            in_str = not in_str
        if not in_str:
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
                continue
        buf.append(ch)
    if "".join(buf).strip():
        parts.append("".join(buf).strip())
    positional, kwargs = [], {}
    for p in parts:
        m = re.match(r"^(\w+)\s*:\s*(.*)$", p, re.DOTALL)
        if m:
            kwargs[m[1]] = m[2].strip()
        else:
            positional.append(p)
    return positional, kwargs


def _strings(raw: str) -> list[str]:
    return re.findall(r"'((?:[^'\\]|\\.)*)'", raw)


def _literal(raw: str | None) -> str | None:
    """Return the string if raw is a single string literal, else None."""
    if raw is None:
        return None
    m = re.fullmatch(r"\s*'((?:[^'\\]|\\.)*)'\s*", raw)
    return m[1] if m else None


def _first_program(raw: str) -> str | None:
    """'scdoc' -> scdoc; ['python3', 'python'] -> python3; anything computed -> None."""
    raw = raw.strip()
    if raw.startswith("["):
        raw = raw[1:].split(",", 1)[0]
    return _literal(raw.rstrip("]"))


_GET_OPTION_RE = re.compile(r"get_option\s*\(\s*'([^']+)'\s*\)")


def option_types(tree: Path) -> dict[str, str]:
    """option name -> type, from meson.options / meson_options.txt."""
    types = {}
    for fname in ("meson.options", "meson_options.txt"):
        f = tree / fname
        if f.is_file():
            text = _strip_comments(f.read_text(errors="replace"))
            for args in _call_args(text, "option"):
                pos, kw = _split_args(args)
                name = _literal(pos[0]) if pos else None
                if name:
                    types[name] = _literal(kw.get("type")) or "string"
    return types


def _option_vars(text: str) -> dict[str, str]:
    """Variables assigned from get_option(): `foo = get_option('bar')`."""
    return {m[1]: m[2] for m in re.finditer(
        r"(?m)^\s*(\w+)\s*=\s*get_option\s*\(\s*'([^']+)'\s*\)", text)}


def feature_option(required: str | None, option_vars: dict[str, str]) -> str | None:
    """The option controlling a `required:` argument, if any."""
    if not required:
        return None
    m = _GET_OPTION_RE.search(required)
    if m:
        return m[1]
    ident = re.match(r"^\s*(\w+)\b", required)
    return option_vars.get(ident[1]) if ident else None


def disable_arg(option: str, types: dict[str, str]) -> str:
    """-Dfoo=disabled for feature options, -Dfoo=false for booleans."""
    return f"-D{option}=false" if types.get(option) == "boolean" else f"-D{option}=disabled"


def option_for_error(tree: Path, evidence: str) -> str | None:
    """From 'src/meson.build:110:20: ERROR: ...' find the option gating that statement."""
    m = re.search(r"([\w./-]*meson\.build):(\d+):\d+: ERROR", evidence)
    if not m:
        return None
    f = tree / m[1]
    if not f.is_file():
        return None
    text = f.read_text(errors="replace")
    lines = text.splitlines()
    # The statement starting at the reported line, up to its balanced ')'.
    stmt, depth = "", 0
    for ln in lines[int(m[2]) - 1:int(m[2]) + 20]:
        stmt += ln + "\n"
        depth += ln.count("(") - ln.count(")")
        if depth <= 0 and "(" in stmt:
            break
    req = re.search(r"required\s*:\s*([^,\n]+)", stmt)
    if not req:
        return None
    return feature_option(req[1], _option_vars(text))


class MesonDetector(Detector):
    name = "meson"

    def detect(self, tree: Path) -> Detection | None:
        top = tree / "meson.build"
        if not top.is_file():
            return None
        files = [top] + sorted(p for p in tree.rglob("meson.build")
                               if p != top and "subprojects" not in p.relative_to(tree).parts)
        texts = {p: _strip_comments(p.read_text(errors="replace")) for p in files}
        top_text = texts[top]

        det = Detection(name="meson", score=90, reason="meson.build in top directory")
        projects = _call_args(top_text, "project")
        languages: list[str] = []
        if projects:
            pos, kw = _split_args(projects[0])
            if pos:
                if (name := _literal(pos[0])):
                    det.metadata["name"] = name
                for p in pos[1:]:
                    languages += _strings(p)
            if (v := _literal(kw.get("version"))):
                det.metadata["version"] = v
            if "license" in kw:
                lic = _strings(kw["license"])
                if lic:
                    det.metadata["license"] = " AND ".join(lic) if len(lic) > 1 else lic[0]
        # add_languages() in any file
        for text in texts.values():
            for args in _call_args(text, "add_languages"):
                pos, _ = _split_args(args)
                for p in pos:
                    languages += _strings(p)

        brs: list[str] = ["meson"]
        options: dict[str, str] = {}   # BR or want key -> controlling option
        det.extra["option_types"] = option_types(tree)
        det.extra["feature_options"] = options
        det.extra["meson_args"] = []
        for lang in dict.fromkeys(languages):
            br = _LANG_BR.get(lang.lower())
            if br:
                brs.append(br)
            elif lang.lower() not in _LANG_BR:
                det.notes.append(f"unknown meson language {lang!r}")
        det.arch_independent = not any(
            lang.lower() in {"c", "cpp", "objc", "objcpp", "fortran", "vala", "rust", "d",
                             "cuda", "nasm", "swift", "cython"}
            for lang in languages)

        for text in texts.values():
            ovars = _option_vars(text)
            for args in _call_args(text, "dependency"):
                pos, kw = _split_args(args)
                if not pos:
                    continue
                names = _strings(pos[0])
                if not names:
                    continue
                dep = names[0]
                optional = "required" in kw and kw["required"].strip() != "true"
                if dep in _SPECIAL_BR:
                    br = _SPECIAL_BR[dep]
                elif dep in _SPECIAL_DEPS:
                    continue
                else:
                    br = f"pkgconfig({dep})"
                if optional:
                    det.notes.append(f"optional dependency {dep} -> {br}")
                if (opt := feature_option(kw.get("required"), ovars)):
                    options.setdefault(br, opt)
                brs.append(br)
            for args in _call_args(text, "find_program"):
                pos, kw = _split_args(args)
                req = kw.get("required", "true").strip()
                if req == "false":
                    continue
                # Fedora's %meson uses --auto-features=enabled, so programs gated
                # on a feature option are effectively required.
                # Only a literal first name counts (later ones are fallbacks;
                # computed names like dep.get_variable(...) can't be resolved
                # statically). Skip in-tree scripts and toolchain programs.
                first = _first_program(pos[0]) if pos else None
                if first and "/" not in first and first not in _SKIP_PROGRAMS:
                    brs.append(f"/usr/bin/{first}")
                    if (opt := feature_option(kw.get("required"), ovars)):
                        options.setdefault(f"/usr/bin/{first}", opt)
                    if req != "true":
                        det.notes.append(f"program {first} is optional upstream "
                                         f"(required: {req}) but enabled by %meson")
            for args in _method_args(text, "find_library"):
                pos, kw = _split_args(args)
                lib = _literal(pos[0]) if pos else None
                if lib and kw.get("required", "true").strip() != "false":
                    det.wants.append(Want("lib", (lib,), "meson find_library()"))
                    if (opt := feature_option(kw.get("required"), ovars)):
                        options.setdefault(f"lib:{lib}", opt)
            for args in _method_args(text, "check_header"):
                pos, kw = _split_args(args)
                hdr = _literal(pos[0]) if pos else None
                if hdr and kw.get("required", "false").strip() != "false":
                    det.wants.append(Want("header", (hdr,), "meson check_header()"))
            if _call_args(text, "test") or _call_args(text, "benchmark"):
                det.has_tests = True
            if re.search(r"\bimport\s*\(\s*'gnome'\s*\)", text):
                brs.append("pkgconfig(glib-2.0)")
            if re.search(r"\bimport\s*\(\s*'i18n'\s*\)", text):
                brs.append("gettext")

        det.buildrequires = list(dict.fromkeys(brs))
        return det
