from pathlib import Path

from src2spec.detect.buildsys import detect_build_systems
from src2spec.detect.buildsys.qmake import apply_qt_version
from src2spec.logparse import analyze
from src2spec.resolve import Want
from src2spec.spec.render import render

from test_buildsys import _ctx


def _tree(tmp_path: Path, pro: str, extra: dict | None = None) -> Path:
    t = tmp_path / "notes-1.0"
    t.mkdir()
    (t / "notes.pro").write_text(pro)
    (t / "main.cpp").write_text("int main() {}\n")
    for name, text in (extra or {}).items():
        (t / name).parent.mkdir(parents=True, exist_ok=True)
        (t / name).write_text(text)
    return t


def test_qmake_qt6_app(tmp_path):
    t = _tree(tmp_path, """\
QT += widgets svg core5compat
CONFIG += c++17 lrelease
TARGET = notes
VERSION = 1.0.2
TRANSLATIONS = i18n/notes_de.ts
isEmpty(PREFIX): PREFIX = /usr/local
target.path = $$PREFIX/bin
desktop.path = $$PREFIX/share/applications
desktop.files = notes.desktop
INSTALLS += target desktop
PKGCONFIG += libsecret-1
LIBS += -lz
""")
    [det] = detect_build_systems(t)
    assert det.name == "qmake"
    assert det.extra["qt_hint"] == ("6", "uses Qt 6-only module core5compat")
    assert det.metadata == {"name": "notes", "version": "1.0.2"}
    assert det.extra["qmake_args"] == ["PREFIX=%{_prefix}"]
    assert det.extra["install_target"] and not det.has_tests
    assert det.wants == [Want("lib", ("z",), "qmake LIBS")]
    apply_qt_version(det, "6")
    assert det.buildrequires == ["gcc-c++", "make", "pkgconfig(libsecret-1)",
                                 "qt6-qtbase-devel", "cmake(Qt6Core5Compat)",
                                 "cmake(Qt6Svg)", "qt6-linguist"]
    spec = render(_ctx(det))
    assert "%build\n%{qmake_qt6} PREFIX=%{_prefix}\n%make_build\n" in spec
    assert "%make_install INSTALL_ROOT=%{buildroot}\n" in spec
    assert "%check" not in spec


def test_qmake_qt5_tests_and_subdirs(tmp_path):
    t = _tree(tmp_path, "TEMPLATE = subdirs\nSUBDIRS = src tests\n", {
        "other.pro": "TEMPLATE = app\n",
        "src/src.pro": "QT += x11extras network\ntarget.path = /usr/local/bin\nINSTALLS += target\n",
        "tests/tests.pro": "QT += testlib widgets\nCONFIG += testcase\n",
    })
    [det] = detect_build_systems(t)
    assert det.extra["qt_hint"][0] == "5"
    assert det.extra["pro_file"] == "notes.pro"       # several top-level .pro files
    assert det.has_tests and det.extra["gui_tests"]
    assert any("hard-coded (/usr/local/bin)" in n for n in det.notes)
    apply_qt_version(det, "5")
    assert "cmake(Qt5X11Extras)" in det.buildrequires
    spec = render(_ctx(det))
    assert "%{qmake_qt5} notes.pro\n" in spec
    assert "%check\nexport QT_QPA_PLATFORM=offscreen\n%make_build check\n" in spec


def test_qmake_no_installs(tmp_path):
    [det] = detect_build_systems(_tree(tmp_path, "QT += widgets\n"))
    assert det.extra["qt_hint"] == (None, "")
    assert any("no INSTALLS" in n for n in det.notes)
    apply_qt_version(det, "6")
    spec = render(_ctx(det))
    assert "install -Dpm 0755 -t %{buildroot}%{_bindir}" in spec


def test_qmake_unknown_module_log():
    log = ("+ /usr/lib64/qt6/bin/qmake -spec linux-g++\n"
           "Project ERROR: Unknown module(s) in QT: svgwidgets\n")
    assert [f.want for f in analyze(log)] == [
        Want("capability", ("cmake(Qt6SvgWidgets)",), "qmake QT module")]
    log5 = "+ qmake-qt5 notes.pro\nProject ERROR: Unknown module(s) in QT: x11extras\n"
    assert analyze(log5)[0].want.names == ("cmake(Qt5X11Extras)",)


def test_qmake_foreign_scopes(tmp_path):
    t = _tree(tmp_path, """\
QT += widgets
unix:!macx: LIBS += -lX11
win32: LIBS += -lshell32 -luser32
win32|macx: QT += winextras
macx {
    LIBS += -framework Cocoa
    QT += macextras
}
target.path = /usr/bin
INSTALLS += target
""")
    [det] = detect_build_systems(t)
    assert [w.names for w in det.wants] == [("X11",)]
    assert "winextras" not in det.extra["qt_modules"]
    assert "macextras" not in det.extra["qt_modules"]


def test_qmake_internal_library(tmp_path):
    t = _tree(tmp_path, "TEMPLATE = subdirs\nSUBDIRS = src main\n", {
        "src/src.pro": "TEMPLATE = lib\nCONFIG += staticlib\nTARGET = qtpass\n",
        "main/main.pro": "TARGET = qtpass-app\nLIBS += -L../src -lqtpass -lgpgme\n"
                         "target.path = /usr/bin\nINSTALLS += target\n",
    })
    [det] = detect_build_systems(t)
    assert [w.names for w in det.wants] == [("gpgme",)]
