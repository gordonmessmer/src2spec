from src2spec.files import harvest, macroize
from src2spec.mock import Outcome, classify, parse_missing, parse_unpackaged

LOG = """\
Processing files: hello-1.0-1.fc46.x86_64
error: Installed (but unpackaged) file(s) found:
   /usr/bin/hello
   /usr/share/man/man1/hello.1.gz


RPM build errors:
    Installed (but unpackaged) file(s) found:
   /usr/bin/hello
   /usr/share/man/man1/hello.1.gz
Child return code was: 1
"""


def test_parse_unpackaged():
    assert parse_unpackaged(LOG) == ["/usr/bin/hello", "/usr/share/man/man1/hello.1.gz"]
    assert classify(1, LOG)[0] is Outcome.UNPACKAGED
    assert classify(0, LOG)[0] is Outcome.SUCCESS
    assert classify(1, "error: Bad exit status (%build)")[0] is Outcome.FAILED


def test_parse_missing():
    log = ("error: File not found: /builddir/build/BUILD/hello-1.0-build/BUILDROOT"
           "/usr/share/doc/hello\n")
    assert parse_missing(log) == ["/usr/share/doc/hello"]
    assert classify(1, log)[0] is Outcome.MISSING_FILES


def test_macroize():
    assert macroize("/usr/bin/hello", "hello") == "%{_bindir}/%{name}"
    assert macroize("/usr/share/applications/hello.desktop", "hello") == \
        "%{_datadir}/applications/%{name}.desktop"
    assert macroize("/usr/lib/systemd/system/hello.service", "hello") == \
        "%{_unitdir}/%{name}.service"
    assert macroize("/usr/share/doc/hello/x.txt", "hello") == "%{_pkgdocdir}/x.txt"
    assert macroize("/usr/bin/hellotool", "hello") == "%{_bindir}/hellotool"


def test_harvest_library():
    paths = [
        "/usr/bin/hello",
        "/usr/lib64/libhello.so.1.2.3",
        "/usr/lib64/libhello.so.1",
        "/usr/lib64/libhello.so",
        "/usr/lib64/libhello.la",
        "/usr/lib64/libhello.a",
        "/usr/lib64/pkgconfig/hello.pc",
        "/usr/include/hello/hello.h",
        "/usr/include/hello/util.h",
        "/usr/share/hello/data/a.txt",
        "/usr/share/hello/b.txt",
        "/usr/share/man/man1/hello.1.gz",
        "/usr/share/man/man3/hello_init.3.gz",
        "/usr/share/locale/de/LC_MESSAGES/hello.mo",
        "/usr/share/locale/fr/LC_MESSAGES/hello.mo",
        "/usr/share/icons/hicolor/48x48/apps/hello.png",
        "/usr/share/icons/hicolor/64x64/apps/hello.png",
        "/usr/share/icons/hicolor/scalable/apps/hello.svg",
        "/etc/hello/hello.conf",
        "/etc/hello.conf",
        "/usr/lib64/hello-plugins/p.so",
    ]
    h = harvest(paths, "hello")
    assert h.main == [
        "%{_bindir}/%{name}",
        "%{_libdir}/%{name}-plugins/",
        "%{_libdir}/libhello.so.1{,.*}",
        "%{_datadir}/%{name}/",
        "%{_datadir}/icons/hicolor/*/apps/%{name}.png",
        "%{_datadir}/icons/hicolor/scalable/apps/%{name}.svg",
        "%dir %{_sysconfdir}/%{name}",
        "%config(noreplace) %{_sysconfdir}/%{name}.conf",
        "%config(noreplace) %{_sysconfdir}/%{name}/*",
        "%{_mandir}/man1/%{name}.1*",
    ]
    assert h.devel == [
        "%{_includedir}/%{name}/",
        "%{_libdir}/libhello.so",
        "%{_libdir}/pkgconfig/%{name}.pc",
        "%{_mandir}/man3/hello_init.3*",
    ]
    assert h.lang_domains == ["hello"]
    assert "find %{buildroot} -name '*.la' -delete" in h.install_extra
    assert "rm %{buildroot}%{_libdir}/libhello.a" in h.install_extra


def test_unversioned_so_with_different_stem_goes_to_devel():
    h = harvest(["/usr/lib64/libyaml-0.so.2.0.9", "/usr/lib64/libyaml-0.so.2",
                 "/usr/lib64/libyaml.so"], "libyaml")
    assert h.main == ["%{_libdir}/libyaml-0.so.2{,.*}"]
    assert h.devel == ["%{_libdir}/%{name}.so"]


def test_unversioned_so_without_soname_stays_in_main():
    h = harvest(["/usr/lib64/libplugin.so"], "hello")
    assert h.main == ["%{_libdir}/libplugin.so"] and not h.devel


def test_shared_dirs_not_owned():
    h = harvest(["/usr/share/applications/hello.desktop",
                 "/usr/share/metainfo/hello.metainfo.xml"], "hello")
    assert h.main == ["%{_datadir}/applications/%{name}.desktop",
                      "%{_metainfodir}/%{name}.metainfo.xml"]


def test_parse_unresolved():
    out = ("Failed to resolve the transaction:\n"
           "No match for argument: /usr/bin/nope\n"
           "No match for argument: pkgconfig(nada)\n")
    outcome, _, unresolved = classify(30, "", out)
    assert outcome is Outcome.DEPS_UNRESOLVED
    assert unresolved == ["/usr/bin/nope", "pkgconfig(nada)"]


def test_debug_files_ignored():
    h = harvest(["/usr/bin/hello",
                 "/usr/lib/debug/usr/bin/hello-1.0-1.fc46.x86_64.debug",
                 "/usr/lib/debug/.build-id/ab/cdef",
                 "/usr/src/debug/hello-1.0/hello.c"], "hello")
    assert h.main == ["%{_bindir}/%{name}"]


def test_misplaced_library_and_cmake_config():
    h = harvest(["/usr/lib/libyaml.so.0.2.5", "/usr/cmake/yamlConfig.cmake"], "libyaml")
    assert any("/usr/lib/libyaml.so.0.2.5" in n for n in h.notes)
    assert h.devel == ["%{_prefix}/cmake/yamlConfig.cmake"]


def test_cmake_config_dir_collapsed():
    h = harvest(["/usr/lib64/cmake/cJSON/cJSONConfig.cmake",
                 "/usr/lib64/cmake/cJSON/cjson.cmake", "/usr/include/cjson/cJSON.h"], "cJSON")
    assert h.devel == ["%{_includedir}/cjson/", "%{_libdir}/cmake/%{name}/"]


def test_many_man_pages_and_xdg_config():
    paths = ["/usr/bin/waybar", "/usr/share/man/man5/waybar.5.gz",
             "/etc/xdg/waybar/config.jsonc", "/etc/xdg/waybar/style.css"]
    paths += [f"/usr/share/man/man5/waybar-{m}.5.gz" for m in ("cpu", "clock", "disk", "mpd")]
    h = harvest(paths, "waybar")
    assert h.main == ["%{_bindir}/%{name}",
                      "%dir %{_sysconfdir}/xdg/%{name}",
                      "%config(noreplace) %{_sysconfdir}/xdg/%{name}/*",
                      "%{_mandir}/man5/%{name}*.5*"]


def test_integration_files():
    h = harvest(["/usr/bin/foo", "/usr/lib/systemd/system/foo.service",
                 "/usr/lib/systemd/system/foo@.service",
                 "/usr/lib/systemd/user/foo-agent.service",
                 "/usr/share/applications/org.example.Foo.desktop",
                 "/usr/share/metainfo/org.example.Foo.metainfo.xml"], "foo")
    assert h.buildrequires == ["systemd-rpm-macros", "desktop-file-utils",
                               "libappstream-glib"]
    assert h.scriptlets == {
        "post": ["%systemd_post %{name}.service %{name}@.service",
                 "%systemd_user_post %{name}-agent.service"],
        "preun": ["%systemd_preun %{name}.service %{name}@.service",
                  "%systemd_user_preun %{name}-agent.service"],
        "postun": ["%systemd_postun_with_restart %{name}.service %{name}@.service",
                   "%systemd_user_postun_with_restart %{name}-agent.service"],
    }
    assert h.check_lines == [
        "desktop-file-validate %{buildroot}%{_datadir}/applications/org.example.Foo.desktop",
        "appstream-util validate-relax --nonet "
        "%{buildroot}%{_metainfodir}/org.example.Foo.metainfo.xml"]


def test_header_only_classification():
    from src2spec.files import harvest
    h = harvest(["/usr/include/fmt/core.h", "/usr/include/fmt/format.h",
                 "/usr/share/cmake/fmt/fmt-config.cmake",
                 "/usr/share/pkgconfig/fmt.pc",
                 "/usr/share/doc/fmt/README.md"], "fmt")
    assert h.header_only and h.devel_noarch and h.main == []
    assert "%{_includedir}/%{name}/" in h.devel and "%{_pkgdocdir}/" in h.devel

    h = harvest(["/usr/include/foo.hpp", "/usr/lib64/cmake/foo/foo-config.cmake"], "foo")
    assert h.header_only and not h.devel_noarch

    # A real library is not header-only.
    h = harvest(["/usr/include/foo.h", "/usr/lib64/libfoo.so.1.0", "/usr/lib64/libfoo.so"],
                "foo")
    assert not h.header_only
    # Neither is a program that happens to install headers.
    h = harvest(["/usr/include/foo.h", "/usr/bin/foo"], "foo")
    assert not h.header_only


def test_cmake_config_under_share_name():
    from src2spec.files import harvest
    h = harvest(["/usr/include/utf8cpp/utf8.h",
                 "/usr/share/utf8cpp/cmake/utf8cppConfig.cmake",
                 "/usr/share/utf8cpp/cmake/utf8cppTargets.cmake"], "utf8cpp")
    assert h.header_only and h.devel_noarch
    assert h.devel == ["%{_includedir}/%{name}/", "%{_datadir}/%{name}/"]


def test_upstream_license_dir_removed():
    from src2spec.files import harvest
    h = harvest(["/usr/bin/qview", "/usr/share/licenses/qview/LICENSE"], "qView")
    assert h.main == ["%{_bindir}/qview"]
    assert h.install_extra == ["rm -r %{buildroot}%{_defaultlicensedir}/qview"]


def test_keep_buildroot_and_empty_dirs(tmp_path, monkeypatch):
    from src2spec.mock import MockRunner, empty_dirs
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return type("P", (), {"returncode": 1})()
    monkeypatch.setattr("src2spec.mock.subprocess.run", run)
    monkeypatch.setattr("src2spec.mock.shutil.which", lambda _: "/usr/bin/mock")
    MockRunner(log=lambda m: None).build(tmp_path / "x.spec", tmp_path, tmp_path / "out",
                                         keep_buildroot=True)
    assert calls[0][-2:] == ["--no-cleanup-after", "--rpmbuild-opts=--noclean"]

    out = "/var/lib/foo\n/etc/foo.d\nINFO: noise\n/var/lib/foo\n"
    ok = lambda cmd, **kw: type("P", (), {"returncode": 0, "stdout": out})()
    assert empty_dirs("fedora-rawhide-x86_64", run=ok) == ["/etc/foo.d", "/var/lib/foo"]
    fail = lambda cmd, **kw: type("P", (), {"returncode": 1, "stdout": ""})()
    assert empty_dirs("fedora-rawhide-x86_64", run=fail) is None
