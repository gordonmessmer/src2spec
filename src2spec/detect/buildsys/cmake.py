"""CMake detector (static parsing of CMakeLists.txt / *.cmake)."""

from __future__ import annotations

import re
from pathlib import Path

from ...resolve import Want
from . import Detection, Detector
from .common import TOOLCHAIN_BR, pick_options, read, walk_files

# find_package() names that are CMake Find-modules (no cmake(Foo) provide exists).
FIND_MODULES = {
    "ZLIB": "pkgconfig(zlib)", "OpenSSL": "pkgconfig(openssl)",
    "CURL": "pkgconfig(libcurl)", "PNG": "pkgconfig(libpng)",
    "JPEG": "pkgconfig(libjpeg)", "TIFF": "pkgconfig(libtiff-4)",
    "LibXml2": "pkgconfig(libxml-2.0)", "LibXslt": "pkgconfig(libxslt)",
    "EXPAT": "pkgconfig(expat)", "BZip2": "pkgconfig(bzip2)",
    "LibLZMA": "pkgconfig(liblzma)", "SQLite3": "pkgconfig(sqlite3)",
    "Freetype": "pkgconfig(freetype2)", "Fontconfig": "pkgconfig(fontconfig)",
    "Curses": "pkgconfig(ncursesw)", "X11": "pkgconfig(x11)",
    "OpenGL": "pkgconfig(gl)", "GLEW": "pkgconfig(glew)",
    "Boost": "boost-devel", "Python3": "python3-devel", "Python": "python3-devel",
    "PythonLibs": "python3-devel", "PythonInterp": "python3",
    "Perl": "perl-interpreter", "BISON": "bison", "FLEX": "flex",
    "Gettext": "gettext", "Doxygen": "doxygen", "GTest": "gtest-devel",
    "LibArchive": "pkgconfig(libarchive)", "Lua": "lua-devel",
    "PostgreSQL": "libpq-devel", "Protobuf": "protobuf-devel",
    "GnuTLS": "pkgconfig(gnutls)", "ICU": "pkgconfig(icu-uc)",
    "Vulkan": "pkgconfig(vulkan)", "GIF": "giflib-devel", "SWIG": "swig",
    "Patch": "patch", "Java": "java-devel", "JNI": "java-devel",
    "HDF5": "hdf5-devel", "ImageMagick": "ImageMagick-devel",
    "PkgConfig": "pkgconfig", "ECM": "extra-cmake-modules",
    "Ruby": "ruby-devel", "Libinput": "pkgconfig(libinput)",
    "EGL": "pkgconfig(egl)", "Wayland": "pkgconfig(wayland-client)",
}
# Provided by the toolchain/base system or not a package dependency.
SKIP_PACKAGES = {"Threads", "Git", "Intl", "Iconv", "OpenMP", "MPI", "CUDA",
                 "CUDAToolkit", "Hg", "Subversion", "Wget", "UnixCommands",
                 "PackageHandleStandardArgs", "Backtrace"}
# Packages whose COMPONENTS map to separate cmake() provides.
COMPONENT_PACKAGES = re.compile(r"^(Qt[56]|KF[56])$")
_PKG_KEYWORDS = {"REQUIRED", "QUIET", "IMPORTED_TARGET", "GLOBAL", "NO_CMAKE_PATH",
                 "NO_CMAKE_ENVIRONMENT_PATH"}
_LANGS = {"C": "c", "CXX": "cxx", "Fortran": "fortran", "OBJC": "objc",
          "OBJCXX": "objcxx", "CUDA": None, "ASM": None, "ASM_NASM": "nasm",
          "Swift": None, "HIP": None}


def _strip_comments(text: str) -> str:
    text = re.sub(r"#\[(=*)\[.*?\]\1\]", "", text, flags=re.S)   # bracket comments
    out = []
    for line in text.splitlines():
        in_str, buf = False, []
        for ch in line:
            if ch == '"':
                in_str = not in_str
            if ch == "#" and not in_str:
                break
            buf.append(ch)
        out.append("".join(buf))
    return "\n".join(out)


def calls(text: str, command: str) -> list[list[str]]:
    """Arguments of every `command(...)` invocation (case-insensitive)."""
    return [args for _, args in call_spans(text, command)]


def call_spans(text: str, command: str) -> list[tuple[int, list[str]]]:
    """(start offset, arguments) of every `command(...)` invocation."""
    result = []
    for m in re.finditer(rf"(?<![\w$]){command}\s*\(", text, flags=re.I):
        depth, i, in_str = 1, m.end(), False
        while i < len(text) and depth:
            ch = text[i]
            if ch == '"' and text[i - 1] != "\\":
                in_str = not in_str
            elif not in_str:
                depth += ch == "("
                depth -= ch == ")"
            i += 1
        raw = text[m.end(): i - 1]
        result.append((m.start(), [a[1:-1] if a.startswith('"') else a
                                   for a in re.findall(r'"(?:[^"\\]|\\.)*"|[^\s"]+', raw)]))
    return result


def _if_blocks(text: str) -> list[tuple[int, int, list[str]]]:
    """(start, end, condition words) of each if() branch: from if() to its
    first elseif()/else() or its endif(), whichever comes first."""
    blocks, stack = [], []
    for start, args in sorted(
            [(p, ("if", a)) for p, a in call_spans(text, "if")]
            + [(p, (w, a)) for w in ("elseif", "else", "endif")
               for p, a in call_spans(text, w)]):
        word, words = args
        if word == "if":
            stack.append([start, None, words])
        elif stack and word in ("elseif", "else"):
            if stack[-1][1] is None:
                stack[-1][1] = start
        elif stack:
            a, end, words_ = stack.pop()
            blocks.append((a, end if end is not None else start, words_))
    return blocks


def _gating_option(words: list[str], options: set[str]) -> str | None:
    """The option an if() condition switches on: `if(WITH_FOO)`,
    `if(WITH_FOO AND ...)`, `if(${WITH_FOO})`; not `if(NOT WITH_FOO)`."""
    for i, w in enumerate(words):
        name = w.removeprefix("${").removesuffix("}")
        if name in options and not (i and words[i - 1].upper() == "NOT"):
            return name
    return None


def disable_arg(option: str) -> str:
    return f"-D{option}=OFF"


def _literal(s: str) -> bool:
    return "${" not in s and "$<" not in s


class CMakeDetector(Detector):
    name = "cmake"

    def detect(self, tree: Path) -> Detection | None:
        top = tree / "CMakeLists.txt"
        if not top.is_file():
            return None
        det = Detection(name="cmake", score=85, reason="CMakeLists.txt in top directory")
        files = list(walk_files(tree, names={"CMakeLists.txt"}, suffixes={".cmake"}))
        texts = [_strip_comments(read(p)) for p in files]
        top_text = _strip_comments(read(top))

        det.extra["cmake_args"] = []
        for args in calls(top_text, "cmake_minimum_required")[:1]:
            kw = _keywords(args, {"VERSION"})
            ver = (kw.get("VERSION") or [""])[0]
            # CMake 4 rejects policy minimums below 3.5 unless "<min>...<max>" is used.
            m = re.match(r"^(\d+)\.(\d+)", ver)
            if m and "..." not in ver and (int(m[1]), int(m[2])) < (3, 5):
                det.extra["cmake_args"].append("-DCMAKE_POLICY_VERSION_MINIMUM=3.5")
                det.notes.append(f"cmake_minimum_required(VERSION {ver}) is rejected by "
                                 "CMake 4; passing -DCMAKE_POLICY_VERSION_MINIMUM=3.5 "
                                 "(worth reporting upstream)")

        languages = ["c", "cxx"]   # CMake's default when LANGUAGES is not given
        for args in calls(top_text, "project")[:1]:
            if args and _literal(args[0]):
                det.metadata["name"] = args[0]
            kw = _keywords(args[1:], {"VERSION", "LANGUAGES", "DESCRIPTION",
                                      "HOMEPAGE_URL"})
            if kw.get("VERSION") and _literal(kw["VERSION"][0]):
                det.metadata["version"] = kw["VERSION"][0]
            if kw.get("DESCRIPTION"):
                det.metadata["summary"] = " ".join(kw["DESCRIPTION"])
            if kw.get("HOMEPAGE_URL") and _literal(kw["HOMEPAGE_URL"][0]):
                det.metadata["url"] = kw["HOMEPAGE_URL"][0]
            if "LANGUAGES" in kw:
                languages = [_LANGS.get(x, x.lower()) for x in kw["LANGUAGES"]
                             if x != "NONE"]
            elif len(args) > 1 and all(a in _LANGS for a in args[1:]):
                languages = [_LANGS[a] for a in args[1:]]
        for text in texts:
            for args in calls(text, "enable_language"):
                languages += [_LANGS.get(a, a.lower()) for a in args if a in _LANGS]

        brs = ["cmake"]
        for lang in dict.fromkeys(filter(None, languages)):
            if lang in TOOLCHAIN_BR:
                brs.append(TOOLCHAIN_BR[lang])
            elif lang == "nasm":
                brs.append("nasm")

        # Dependencies inside if(<option>) blocks: disabled with -D<option>=OFF
        # when they aren't available.
        declared = {args[0] for text in texts
                    for cmd in ("option", "cmake_dependent_option")
                    for args in calls(text, cmd) if args and _literal(args[0])}
        candidates: dict[str, list[str | None]] = {}
        for text in texts:
            blocks = [(a, b, opt) for a, b, words in _if_blocks(text)
                      if (opt := _gating_option(words, declared))]

            def gate(pos: int, keys: list[str]) -> None:
                around = [(b - a, opt) for a, b, opt in blocks if a <= pos < b]
                for key in keys:
                    candidates.setdefault(key, []).append(min(around)[1] if around else None)

            for pos, args in call_spans(text, "find_package"):
                out = self._find_package(args, det)
                brs += out
                gate(pos, out)
            for cmd in ("pkg_check_modules", "pkg_search_module"):
                for pos, args in call_spans(text, cmd):
                    mods = []
                    for mod in args[1:]:
                        if mod in _PKG_KEYWORDS or not _literal(mod):
                            continue
                        name = re.split(r"[<>=]", mod, maxsplit=1)[0]
                        if name:
                            mods.append(f"pkgconfig({name})")
                    brs += mods + ["pkgconfig"]
                    gate(pos, mods)
            for cmd, kind in (("find_library", "lib"), ("find_path", "header")):
                for pos, args in call_spans(text, cmd):
                    names = _find_names(args)
                    if names:
                        det.wants.append(Want(kind, tuple(names), f"CMake {cmd}()"))
                        gate(pos, [f"{kind}:{n}" for n in names])
            if re.search(r"(?<!\w)(enable_testing|add_test)\s*\(", text, re.I) or \
                    re.search(r"include\s*\(\s*CTest\s*\)", text, re.I):
                det.has_tests = True

        det.extra["feature_options"] = pick_options(candidates)

        # Projects that hard-code install destinations ("DESTINATION lib") instead
        # of using GNUInstallDirs install to the wrong place on 64-bit Fedora.
        all_text = "\n".join(texts)
        hardcoded = re.search(r"DESTINATION\s+\"?(lib|cmake|lib/cmake)\b(?!64)", all_text) or \
            re.search(r"set\s*\(\s*\w*(LIB|CMAKE)\w*DIR\w*\s+\"?(lib|cmake|lib/cmake)\"?\s*\)",
                      all_text, re.I)
        if hardcoded and "GNUInstallDirs" not in all_text:
            overrides = _overridable_dirs(all_text)
            if overrides:
                det.extra["cmake_args"] += overrides
                det.notes.append("CMake hard-codes 'lib' install dirs; overriding with "
                                 + " ".join(overrides))
            else:
                det.score -= 15
                det.notes.append("CMake install rules hard-code 'lib' instead of using "
                                 "GNUInstallDirs; files may land in /usr/lib")

        det.buildrequires = list(dict.fromkeys(brs))
        det.arch_independent = not any(lang in TOOLCHAIN_BR or lang == "nasm"
                                       for lang in languages if lang)
        return det

    def _find_package(self, args: list[str], det: Detection) -> list[str]:
        if not args or not _literal(args[0]):
            return []
        pkg = args[0]
        required = "REQUIRED" in args
        if pkg in SKIP_PACKAGES:
            return []
        comps = _keywords(args[1:], {"COMPONENTS", "OPTIONAL_COMPONENTS", "REQUIRED"})
        components = comps.get("COMPONENTS", []) + comps.get("REQUIRED", []) + \
            comps.get("OPTIONAL_COMPONENTS", [])
        components = [c for c in components if _literal(c)
                      and c not in {"CONFIG", "MODULE", "QUIET", "NO_MODULE"}]
        if COMPONENT_PACKAGES.match(pkg) and components:
            out = [f"cmake({pkg}{c})" for c in components]
        elif pkg in FIND_MODULES:
            out = [FIND_MODULES[pkg]]
        else:
            out = [f"cmake({pkg})"]
        if not required:
            det.notes.append(f"optional find_package({pkg}) -> {', '.join(out)}")
        return out


def _keywords(args: list[str], keywords: set[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    current = None
    for a in args:
        if a in keywords:
            current = a
            out.setdefault(a, [])
        elif current:
            out[current].append(a)
    return out


_FIND_KEYWORDS = {"NAMES", "HINTS", "PATHS", "PATH_SUFFIXES", "DOC", "REQUIRED",
                  "NO_DEFAULT_PATH", "NO_CACHE", "NAMES_PER_DIR", "ENV",
                  "NO_SYSTEM_ENVIRONMENT_PATH", "NO_CMAKE_PATH", "NO_CMAKE_SYSTEM_PATH",
                  "CMAKE_FIND_ROOT_PATH_BOTH", "ONLY_CMAKE_FIND_ROOT_PATH",
                  "NO_CMAKE_FIND_ROOT_PATH", "NO_PACKAGE_ROOT_PATH", "REGISTRY_VIEW",
                  "VALIDATOR"}


def _find_names(args: list[str]) -> list[str]:
    """Names from find_library/find_path: (VAR name) or (VAR NAMES a b ... HINTS ...)."""
    if len(args) < 2:
        return []
    rest = args[1:]
    if "NAMES" in rest:
        rest = rest[rest.index("NAMES") + 1:]
        out = []
        for a in rest:
            if a in _FIND_KEYWORDS:
                break
            out.append(a)
    else:
        out = rest[:1]
    names = [n.removeprefix("lib") if not n.endswith((".h", ".hpp")) else n
             for n in out if _literal(n) and n not in _FIND_KEYWORDS]
    return list(dict.fromkeys(names))


_DIR_VALUES = {"lib": "%{_libdir}", "cmake": "%{_libdir}/cmake/%{name}",
               "lib/cmake": "%{_libdir}/cmake"}


def _overridable_dirs(text: str) -> list[str]:
    """-DVAR=... for install-dir variables that a -D on the command line can set.

    Matches `set(VAR lib CACHE ...)` and `if(NOT DEFINED VAR) set(VAR lib)`.
    """
    args = []
    for m in re.finditer(r"set\s*\(\s*(\w*(?:LIB|CMAKE)\w*DIR\w*)\s+\"?(lib|cmake|lib/cmake)"
                         r"\"?(\s+CACHE\b)?", text, re.I):
        var, value, cache = m[1], m[2], m[3]
        guarded = re.search(rf"if\s*\(\s*NOT\s+DEFINED\s+{var}\s*\)", text, re.I)
        if cache or guarded:
            arg = f"-D{var}={_DIR_VALUES[value]}"
            if arg not in args:
                args.append(arg)
    return args
