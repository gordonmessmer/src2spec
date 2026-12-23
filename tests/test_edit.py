import pytest

pytest.importorskip("specfile")

from src2spec.files import harvest
from src2spec.spec.edit import apply_harvest, has_check

SPEC = """\
Name:           hello
Version:        1.0
Release:        %autorelease
Summary:        Greeter
License:        MIT
Source0:        hello-1.0.tar.gz

%description
Says hello.

%prep
%autosetup -p1

%build
%meson
%meson_build

%install
%meson_install

%check
%meson_test

%files
%license LICENSE
# TODO: file list is harvested from the mock build by `src2spec build`

%changelog
%autochangelog
"""


def test_apply_harvest(tmp_path):
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC)
    h = harvest(["/usr/bin/hello", "/usr/lib64/libhello.so.1.0", "/usr/lib64/libhello.so",
                 "/usr/include/hello.h", "/usr/share/locale/de/LC_MESSAGES/hello.mo",
                 "/usr/lib64/libhello.la"], "hello")
    apply_harvest(spec, h, "hello")
    text = spec.read_text()
    assert "TODO" not in text
    assert "%install\n%meson_install\nfind %{buildroot} -name '*.la' -delete\n" \
        "%find_lang %{name}\n" in text
    assert "%files -f %{name}.lang\n%license LICENSE\n%{_bindir}/%{name}\n" \
        "%{_libdir}/libhello.so.1{,.*}\n" in text
    assert "%package devel\nSummary:        Development files for %{name}\n" \
        "Requires:       %{name}%{?_isa} = %{version}-%{release}\n" in text
    assert text.index("%description devel") < text.index("%prep")
    assert "%files devel\n%{_includedir}/%{name}.h\n%{_libdir}/libhello.so\n" in text
    assert text.index("%files -f") < text.index("%files devel") < text.index("%changelog")
    assert has_check(spec)

    # A second harvest only adds new entries.
    apply_harvest(spec, harvest(["/usr/bin/hello", "/usr/bin/other"], "hello"), "hello")
    text2 = spec.read_text()
    assert text2.count("%{_bindir}/%{name}\n") == 1
    assert "%{_bindir}/other\n" in text2
    assert text2.count("%find_lang") == 1


def test_remove_todo(tmp_path):
    from src2spec.spec.edit import remove_todo
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC)
    assert remove_todo(spec)
    assert "TODO" not in spec.read_text() and "%license LICENSE\n\n%changelog" in spec.read_text()
    assert not remove_todo(spec)


def test_remove_buildrequires(tmp_path):
    from src2spec.spec.edit import remove_buildrequires
    spec = tmp_path / "x.spec"
    spec.write_text("BuildRequires:  gcc\nBuildRequires:  pkgconfig(tinfow)\n"
                    "BuildRequires:  pkgconfig(tinfo)\n")
    assert remove_buildrequires(spec, ["pkgconfig(tinfow)"]) == ["pkgconfig(tinfow)"]
    assert spec.read_text() == "BuildRequires:  gcc\nBuildRequires:  pkgconfig(tinfo)\n"


def test_add_buildrequires(tmp_path):
    from src2spec.spec.edit import add_buildrequires, buildrequires
    spec = tmp_path / "x.spec"
    spec.write_text("Name: x\nSource0: x.tar.gz\n\nBuildRequires:  gcc\n\n%description\n")
    assert add_buildrequires(spec, ["gcc", "byacc", "byacc"]) == ["byacc"]
    assert spec.read_text() == ("Name: x\nSource0: x.tar.gz\n\nBuildRequires:  gcc\n"
                                "BuildRequires:  byacc\n\n%description\n")
    assert buildrequires(spec) == ["gcc", "byacc"]
    spec.write_text("Name: x\nSource0: x.tar.gz\n\n%description\n")
    add_buildrequires(spec, ["make"])
    assert "Source0: x.tar.gz\nBuildRequires:  make\n" in spec.read_text()


def test_add_meson_args(tmp_path):
    from src2spec.spec.edit import add_meson_args
    spec = tmp_path / "x.spec"
    spec.write_text("%build\n%meson\n%meson_build\n")
    assert add_meson_args(spec, ["-Dsndio=disabled"]) == ["-Dsndio=disabled"]
    assert add_meson_args(spec, ["-Dsndio=disabled"]) == []
    spec.write_text("%build\n%meson \\\n    -Da=b\n%meson_build\n")
    add_meson_args(spec, ["-Dc=disabled"])
    assert spec.read_text() == "%build\n%meson \\\n    -Da=b -Dc=disabled\n%meson_build\n"


def test_apply_harvest_scriptlets_and_check(tmp_path):
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC.replace("%check\n%meson_test\n\n", ""))
    h = harvest(["/usr/bin/hello", "/usr/lib/systemd/system/hello.service",
                 "/usr/share/applications/hello.desktop"], "hello")
    apply_harvest(spec, h, "hello")
    text = spec.read_text()
    assert "BuildRequires:  systemd-rpm-macros\n" in text
    assert "BuildRequires:  desktop-file-utils\n" in text
    assert ("%check\ndesktop-file-validate %{buildroot}%{_datadir}/applications/"
            "%{name}.desktop\n") in text
    order = [text.index(x) for x in ("%install", "%check", "%post\n", "%preun\n",
                                     "%postun\n", "%files")]
    assert order == sorted(order)
    assert "%post\n%systemd_post %{name}.service\n" in text
    apply_harvest(spec, h, "hello")
    assert spec.read_text().count("%systemd_post ") == 1


def test_test_failure_edits(tmp_path):
    from src2spec.spec.edit import disable_tests, ignore_test_failures, skip_tests
    base = SPEC.replace("%check\n%meson_test\n", "%check\n%ctest\n")
    spec = tmp_path / "hello.spec"
    spec.write_text(base)
    assert skip_tests(spec, "ctest", ["net.http", "parser_test"], "Needs network access.")
    assert ("%check\n# Needs network access.\n"
            "%ctest --exclude-regex '^(net\\.http|parser_test)$'\n") in spec.read_text()

    spec.write_text(SPEC.replace("%meson_test", "%pytest"))
    skip_tests(spec, "pytest", ["tests/a.py::test_pager[test0-less]",
                                "tests/a.py::test_pager[test1-less]", "tests/b.py::test_x"],
               "Requires less.")
    assert "%pytest -k 'not test_pager and not test_x'\n" in spec.read_text()

    spec.write_text(SPEC)
    assert ignore_test_failures(spec, "Known upstream failure on x86_64, see issue 12.")
    assert ("# Known upstream failure on x86_64, see issue 12.\n%meson_test || :\n"
            in spec.read_text())
    assert not ignore_test_failures(spec, "again")

    spec.write_text(SPEC)
    assert disable_tests(spec, "Tests require a running display server.")
    text = spec.read_text()
    assert text.startswith("# Tests require a running display server.\n%bcond check 0\n\nName:")
    assert "%check\n%if %{with check}\n%meson_test\n%endif\n" in text
    assert not disable_tests(spec, "again")


def test_move_docs_to_install(tmp_path):
    from src2spec.mock import upstream_doc_installs
    from src2spec.spec.edit import move_docs_to_install, relative_docs
    log = ("Installing README.md to /builddir/build/BUILD/x/BUILDROOT/usr/share/doc/hello\n"
           "-- Installing: /builddir/build/BUILD/x/BUILDROOT/usr/share/doc/hello/AUTHORS\n")
    assert upstream_doc_installs(log) == ["README.md", "AUTHORS"]
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC.replace("%license LICENSE\n", "%license LICENSE\n%doc NEWS README.md\n"))
    assert relative_docs(spec) == ["NEWS", "README.md"]
    assert move_docs_to_install(spec, ["NEWS"])
    text = spec.read_text()
    assert "%doc" not in text
    assert ("%install\n%meson_install\n"
            "install -Dpm 0644 -t %{buildroot}%{_pkgdocdir} NEWS\n") in text


def test_gnome_help_find_lang(tmp_path):
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC)
    apply_harvest(spec, harvest(["/usr/share/locale/de/LC_MESSAGES/hello.mo"], "hello"), "hello")
    apply_harvest(spec, harvest(["/usr/share/help/C/hello/index.page"], "hello"), "hello")
    text = spec.read_text()
    assert "%find_lang %{name} --with-gnome\n" in text
    assert text.count("%find_lang") == 1


def test_disable_tests_with_make_vars(tmp_path):
    from src2spec.spec.edit import disable_tests
    p = tmp_path / "x.spec"
    p.write_text("Name: x\nVersion: 1\nRelease: 1\nSummary: x\nLicense: MIT\n"
                 "Source0: x.tar.gz\n\n%description\nx\n\n%check\n"
                 "%make_build VERSION=%{version} PREFIX=%{_prefix} test\n\n%files\n")
    assert disable_tests(p, "tests require network access")
    text = p.read_text()
    assert text.startswith("# tests require network access\n%bcond check 0\n")
    assert "%if %{with check}\n%make_build VERSION=%{version} PREFIX=%{_prefix} test\n%endif" in text


def test_apply_header_only(tmp_path):
    from src2spec.files import harvest
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC.replace("Source0:        hello-1.0.tar.gz\n",
                                 "Source0:        hello-1.0.tar.gz\n\nBuildArch:      noarch\n"))
    h = harvest(["/usr/include/hello/hello.hpp", "/usr/share/pkgconfig/hello.pc"], "hello")
    apply_harvest(spec, h, "hello")
    text = spec.read_text()
    assert text.startswith("%global debug_package %{nil}\n\nName:")
    assert "BuildArch:      noarch\n\n%description\nSays" not in text
    pkg = text.split("%package devel\n", 1)[1].split("\n%description devel", 1)[0]
    assert "Provides:       %{name}-static = %{version}-%{release}" in pkg
    assert "BuildArch:      noarch" in pkg
    assert "Requires:" not in pkg
    assert "\n%files\n" not in text
    files = text.split("%files devel\n", 1)[1].split("\n%changelog", 1)[0]
    assert "%license LICENSE" in files and "%{_includedir}/%{name}/" in files
    assert "TODO" not in files
    # A later harvest on the converted spec still works (no base %files).
    h2 = harvest(["/usr/include/hello/extra.hpp"], "hello")
    h2.header_only = False
    apply_harvest(spec, h2, "hello")
    assert "\n%files\n" not in spec.read_text()


def test_no_debuginfo_outcome(tmp_path):
    from src2spec.mock import Outcome, classify
    from src2spec.spec.edit import disable_debuginfo
    log = ("Processing files: x-debugsource-1-1.fc46.x86_64\n"
           "error: Empty %files file /builddir/build/BUILD/x-1-build/x-1/debugsourcefiles.list\n")
    assert classify(1, log)[0] is Outcome.NO_DEBUGINFO
    spec = tmp_path / "x.spec"
    spec.write_text(SPEC)
    assert disable_debuginfo(spec) and not disable_debuginfo(spec)
    assert spec.read_text().startswith("%global debug_package %{nil}\n\nName:")


def test_apply_harvest_directory_requires(tmp_path):
    from src2spec.files import Harvest
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC.replace("Source0:        hello-1.0.tar.gz\n",
                                 "Source0:        hello-1.0.tar.gz\n\nBuildRequires:  gcc\n"))
    h = Harvest(main=["%{_bindir}/hello"], devel=["%{_includedir}/hello/"],
                requires={"main": ["gnustep-filesystem"], "devel": ["gnustep-make"]})
    changes = apply_harvest(spec, h, "hello")
    text = spec.read_text()
    assert "BuildRequires:  gcc\n\nRequires:       gnustep-filesystem\n\n%description" in text
    assert ("Requires:       %{name}%{?_isa} = %{version}-%{release}\n"
            "Requires:       gnustep-make\n") in text
    assert "Requires: gnustep-filesystem" in changes
    # Applying again adds nothing.
    assert not [c for c in apply_harvest(spec, h, "hello") if "Requires" in c]


def test_later_round_of_headers_keeps_library_layout(tmp_path):
    """Round 1 packages a library; round 2 finds only a header. That must not
    turn the spec into a header-only layout (noarch -devel, no base package)."""
    from src2spec.files import undo_header_only
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC)
    apply_harvest(spec, harvest(["/usr/lib64/libhello.so.1.0", "/usr/lib64/libhello.so"],
                                "hello"), "hello")
    h = harvest(["/usr/include/hello.h"], "hello")
    assert h.header_only                     # on its own, it looks header-only
    apply_harvest(spec, h, "hello")          # apply_harvest guards against it ...
    text = spec.read_text()
    assert "noarch" not in text and "-static" not in text and "debug_package" not in text
    assert "%files\n" in text and "%{_libdir}/libhello.so.1{,.*}" in text
    assert "%files devel\n%{_libdir}/libhello.so\n%{_includedir}/%{name}.h\n" in text
    undo_header_only(h)                      # ... and so does the CLI, before showing it
    assert not h.header_only and h.devel == ["%{_includedir}/%{name}.h"]


def test_listed_paths(tmp_path):
    from src2spec.spec.edit import listed_paths
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC.split("%description")[0] + """\
%description
Says hello.

%files
%license COPYING
%doc README
%{_bindir}/%{name}
%{_libdir}/lib%{name}.so.1{,.*}
%dir %{_datadir}/%{name}
%config(noreplace) %{_sysconfdir}/%{name}.conf
%attr(0750,root,root) %{_sharedstatedir}/%{name}/
%exclude %{_datadir}/%{name}/junk
%if 0
%{_datadir}/%{name}/maybe
%endif

%package devel
Summary: x
%description devel
x

%files devel
%{_includedir}/%{name}/
""")
    listed = listed_paths(spec)
    assert listed.entries == [
        "/usr/bin/hello", "/usr/lib64/libhello.so.1", "/usr/lib64/libhello.so.1.*",
        "/usr/share/hello", "/etc/hello.conf", "/var/lib/hello",
        "/usr/share/hello/maybe", "/usr/include/hello"]
    assert listed.dirs_only == {"/usr/share/hello"}
    assert listed.covers("/var/lib/hello/cache") and listed.covers("/usr/include/hello/x")
    assert not listed.covers("/usr/share/hello/other")
    spec.write_text(spec.read_text().replace("%package devel", ""))
    assert listed_paths(spec).entries == []      # rpm can't parse it: nothing known
