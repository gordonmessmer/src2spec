"""qmake (.pro) detector for Qt 5 and Qt 6 projects.

Fedora builds these with %{qmake_qt5} / %{qmake_qt6} (from qt5/qt6-rpm-macros,
which pass Fedora's compiler flags), then %make_build, and installs with
INSTALL_ROOT=%{buildroot} because qmake-generated Makefiles don't use DESTDIR.
Qt modules become `cmake(QtNModule)` BuildRequires once the Qt major version
is known (see apply_qt_version).
"""

from __future__ import annotations

import re
from pathlib import Path

from . import Detection, Detector
from .common import SKIP_DIRS, TOOLCHAIN_BR, languages_from_sources, read, walk_files
from ...resolve import Want

# qmake module name -> CMake package suffix (Qt6Widgets, Qt5Widgets, ...).
QT_MODULES = {
    "core": "Core", "gui": "Gui", "widgets": "Widgets", "network": "Network",
    "sql": "Sql", "xml": "Xml", "svg": "Svg", "svgwidgets": "SvgWidgets",
    "multimedia": "Multimedia", "multimediawidgets": "MultimediaWidgets",
    "quick": "Quick", "qml": "Qml", "quickcontrols2": "QuickControls2",
    "quickwidgets": "QuickWidgets", "printsupport": "PrintSupport", "dbus": "DBus",
    "concurrent": "Concurrent", "opengl": "OpenGL", "openglwidgets": "OpenGLWidgets",
    "core5compat": "Core5Compat", "websockets": "WebSockets",
    "serialport": "SerialPort", "serialbus": "SerialBus", "charts": "Charts",
    "webenginewidgets": "WebEngineWidgets", "webenginecore": "WebEngineCore",
    "webengine": "WebEngine", "webchannel": "WebChannel", "x11extras": "X11Extras",
    "testlib": "Test", "help": "Help", "uitools": "UiTools",
    "positioning": "Positioning", "location": "Location", "bluetooth": "Bluetooth",
    "nfc": "Nfc", "sensors": "Sensors", "texttospeech": "TextToSpeech",
    "designer": "Designer", "networkauth": "NetworkAuth", "pdf": "Pdf",
    "pdfwidgets": "PdfWidgets", "statemachine": "StateMachine", "3dcore": "3DCore",
}
# Modules that exist in only one major version.
QT6_ONLY = {"core5compat", "openglwidgets", "svgwidgets", "statemachine"}
QT5_ONLY = {"x11extras", "webkit", "webkitwidgets", "script", "scripttools",
            "xmlpatterns", "webengine"}

# Directory variables commonly used in install paths; passed to qmake.
DIR_VARIABLES = {"PREFIX": "%{_prefix}", "BINDIR": "%{_bindir}", "LIBDIR": "%{_libdir}",
                 "DATADIR": "%{_datadir}", "SYSCONFDIR": "%{_sysconfdir}",
                 "MANDIR": "%{_mandir}", "INCLUDEDIR": "%{_includedir}"}


# Scopes that never apply to a Fedora build.
_FOREIGN = r"(?:win32|win64|windows|msvc|mingw|macx|mac|macos|ios|android|wasm|haiku|freebsd|openbsd)"
_FOREIGN_LINE = re.compile(rf"^\s*{_FOREIGN}(?:[-\w]*)(?:\s*\|\s*{_FOREIGN}[-\w]*)*\s*:")
_FOREIGN_BLOCK = re.compile(rf"^\s*{_FOREIGN}(?:[-\w]*)(?:\s*\|\s*{_FOREIGN}[-\w]*)*\s*\{{")


def _logical_lines(text: str) -> list[str]:
    """Lines with comments, continuations and Windows/macOS-only scopes removed."""
    text = re.sub(r"(?m)#.*$", "", text)
    out, depth = [], 0
    for ln in text.replace("\\\n", " ").splitlines():
        if depth:
            depth += ln.count("{") - ln.count("}")
            continue
        if _FOREIGN_BLOCK.match(ln):
            depth = ln.count("{") - ln.count("}")
            continue
        if _FOREIGN_LINE.match(ln):
            continue
        out.append(ln)
    return out


def _values(lines: list[str], var: str, ops: str = r"\+?=|\*=") -> list[str]:
    """Values assigned/appended to a qmake variable (QT += a b, CONFIG *= c)."""
    out = []
    for ln in lines:
        # Allow scope prefixes: "unix: QT += x", "linux { QT += x" is rare enough.
        m = re.search(rf"(?:^|[:{{\s]){re.escape(var)}\s*({ops})\s*(.*)$", ln)
        if m:
            out += m[2].split()
    return out


def _removed(lines: list[str], var: str) -> set[str]:
    return set(_values(lines, var, ops=r"-="))


def qt_version_hint(text: str) -> tuple[str | None, str]:
    """('6'|'5'|None, reason) from .pro/.pri text and module usage."""
    lines = _logical_lines(text)
    modules = set(_values(lines, "QT"))
    if modules & QT6_ONLY:
        return "6", f"uses Qt 6-only module {sorted(modules & QT6_ONLY)[0]}"
    if modules & QT5_ONLY:
        return "5", f"uses Qt 5-only module {sorted(modules & QT5_ONLY)[0]}"
    if re.search(r"(greaterThan|equals)\s*\(\s*QT_MAJOR_VERSION\s*,\s*(5|6)\s*\)", text):
        # Projects that check QT_MAJOR_VERSION usually support both; prefer Qt 6.
        return "6", "the .pro file handles both Qt 5 and Qt 6"
    return None, ""


class QmakeDetector(Detector):
    name = "qmake"

    def detect(self, tree: Path) -> Detection | None:
        tops = sorted(tree.glob("*.pro"))
        if not tops:
            return None
        top = next((p for p in tops if p.stem.lower() == tree.name.split("-")[0].lower()),
                   tops[0])
        files = [p for p in walk_files(tree, suffixes={".pro", ".pri"})
                 if not set(p.relative_to(tree).parts[:-1]) & SKIP_DIRS]
        text = "\n".join(read(p) for p in files)
        lines = _logical_lines(text)
        top_lines = _logical_lines(read(top))

        det = Detection(name="qmake", score=70, reason=f"{top.name} (qmake) in top directory")
        modules = (set(_values(lines, "QT")) | {"core", "gui"}) - _removed(lines, "QT")
        modules = {m.removesuffix("-private") for m in modules}
        det.extra["qt_modules"] = sorted(modules)
        det.extra["pro_file"] = top.name if len(tops) > 1 else None
        version, why = qt_version_hint(text)
        det.extra["qt_hint"] = (version, why)

        # Directory variables the project lets you override (isEmpty(PREFIX): ...).
        args = []
        for var, macro in DIR_VARIABLES.items():
            if re.search(rf"\$\$\{{?{var}\b", text) or re.search(rf"isEmpty\s*\(\s*{var}\s*\)", text):
                args.append(f"{var}={macro}")
        det.extra["qmake_args"] = args

        det.extra["install_target"] = bool(_values(lines, "INSTALLS"))
        if not det.extra["install_target"]:
            det.notes.append("no INSTALLS in the .pro files: %install needs manual "
                             "install commands")
        hardcoded = re.findall(r"\.path\s*=\s*(/usr/local\S*)", text)
        if hardcoded and "PREFIX=%{_prefix}" not in args:
            det.notes.append(f"install paths are hard-coded ({hardcoded[0]}); patch the "
                             ".pro file to use $$PREFIX")

        config = set(_values(lines, "CONFIG"))
        det.has_tests = "testcase" in config or "testlib" in modules
        det.extra["gui_tests"] = det.has_tests and bool({"gui", "widgets", "quick"} & modules)
        det.extra["translations"] = bool(_values(lines, "TRANSLATIONS")) or "lrelease" in config

        # Non-Qt dependencies: PKGCONFIG += foo (with link_pkgconfig), LIBS += -lfoo.
        for mod in _values(lines, "PKGCONFIG"):
            det.buildrequires.append(f"pkgconfig({mod})")
        # Libraries built by the project itself (LIBS += -L../src -lqtpass).
        own = {t for t in _values(lines, "TARGET", ops="=") if not t.startswith("$$")}
        libs = [a[2:] for a in _values(lines, "LIBS")
                if a.startswith("-l") and a[2:] not in own]
        det.wants += [Want("lib", (lib,), "qmake LIBS") for lib in dict.fromkeys(libs)]

        target = (_values(top_lines, "TARGET", ops="=") or [None])[0]
        if target and not target.startswith("$$"):
            det.metadata["name"] = target
        ver = (_values(top_lines, "VERSION", ops="=") or [None])[0]
        if ver and re.match(r"^\d[\w.]*$", ver):
            det.metadata["version"] = ver

        langs = languages_from_sources(tree) or ["cxx"]
        det.buildrequires = [TOOLCHAIN_BR[lang] for lang in langs] + ["make"] + det.buildrequires
        return det


def apply_qt_version(det: Detection, major: str) -> None:
    """Fill in BuildRequires and the qmake macro once the Qt version is chosen."""
    det.extra["qt"] = major
    det.extra["qmake_macro"] = f"%{{qmake_qt{major}}}"
    brs = [f"qt{major}-qtbase-devel"]
    for mod in det.extra.get("qt_modules", []):
        suffix = QT_MODULES.get(mod, mod[:1].upper() + mod[1:])
        if mod in ("core", "gui", "widgets", "network", "sql", "xml", "dbus",
                   "concurrent", "opengl", "printsupport", "testlib", "openglwidgets"):
            continue            # all in qtN-qtbase-devel
        brs.append(f"cmake(Qt{major}{suffix})")
    if det.extra.get("translations"):
        brs.append(f"qt{major}-linguist")
    kept = [b for b in det.buildrequires if not re.match(r"^(qt\d-|cmake\(Qt\d)", b)]
    det.buildrequires = list(dict.fromkeys(kept + brs))
