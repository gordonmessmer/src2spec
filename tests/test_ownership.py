"""Directory ownership from repository owners (SOPE's layout, Rawhide's owners)."""

from src2spec.files import ancestor_dirs, harvest
from src2spec.resolve import Resolver

SOPE = [
    "/usr/bin/wod",
    "/usr/lib64/libNGMime.so.4.9.0",
    "/usr/lib64/libNGMime.so",
    "/usr/include/NGMime/NGMime.h",
    "/usr/include/NGMime/NGPart.h",
    "/usr/lib64/GNUstep/SoProducts-4.9/SoCore.sxp/SoCore",
    "/usr/lib64/GNUstep/SoProducts-4.9/SoCore.sxp/Resources/Version",
    "/usr/lib64/GNUstep/Makefiles/woapp.make",
    "/usr/lib64/GNUstep/Makefiles/Additional/ngobjweb.make",
    "/usr/share/NGObjWeb/Defaults.plist",
]

FILESYSTEM = {"/usr", "/usr/bin", "/usr/lib64", "/usr/include", "/usr/share"}
OWNERS = {d: ({"filesystem"} if d in FILESYSTEM else set()) for d in ancestor_dirs(SOPE)}
OWNERS["/usr/lib64/GNUstep"] = {"gnustep-filesystem"}
OWNERS["/usr/lib64/GNUstep/Makefiles"] = {"gnustep-filesystem"}
OWNERS["/usr/lib64/GNUstep/Makefiles/Additional"] = {"gnustep-make"}


def test_ancestor_dirs():
    assert ancestor_dirs(["/usr/include/a/b.h", "/usr/bin/x"]) == \
        ["/usr", "/usr/bin", "/usr/include", "/usr/include/a"]


def test_unowned_directories_are_owned_wholesale():
    h = harvest(SOPE, "SOPE", owners=OWNERS)
    assert "%{_libdir}/GNUstep/SoProducts-4.9/" in h.main
    assert "%{_datadir}/NGObjWeb/" in h.main
    assert "%{_includedir}/NGMime/" in h.devel
    # Directories owned elsewhere: files listed, owners required.
    assert "%{_libdir}/GNUstep/Makefiles/woapp.make" in h.main
    assert "%{_libdir}/GNUstep/Makefiles/Additional/ngobjweb.make" in h.main
    assert not any("%{_libdir}/GNUstep/" == e or "%dir" in e for e in h.main)
    assert h.requires == {"main": ["gnustep-filesystem", "gnustep-make"]}


def test_mixed_directory_gets_dir_and_recurses():
    paths = ["/usr/lib64/foo/plugins/a.so", "/usr/lib64/foo/include/foo.h",
             "/usr/lib64/foo/data.bin"]
    owners = {"/usr": {"filesystem"}, "/usr/lib64": {"filesystem"},
              "/usr/lib64/foo": set(), "/usr/lib64/foo/plugins": set(),
              "/usr/lib64/foo/include": set()}
    # Headers outside /usr/include aren't devel files; force a split with a .pc file.
    paths.append("/usr/lib64/foo/pkgconfig/foo.pc")
    owners["/usr/lib64/foo/pkgconfig"] = set()
    h = harvest(paths, "bar", owners=owners)
    assert "%dir %{_libdir}/foo" in h.main
    assert "%{_libdir}/foo/plugins/" in h.main
    assert "%{_libdir}/foo/data.bin" in h.main
    assert "%{_libdir}/foo/pkgconfig/" in h.devel


def test_own_package_in_repo_is_not_another_owner():
    # Repackaging something Fedora already has: its own directories are still ours.
    owners = {"/usr": {"filesystem"}, "/usr/share": {"filesystem"},
              "/usr/share/htop": {"htop"}}
    h = harvest(["/usr/share/htop/x"], "htop", owners=owners)
    assert h.main == ["%{_datadir}/%{name}/"]
    assert h.requires == {}


def test_shared_directory_owner_choice():
    owners = {"/usr": {"filesystem"}, "/usr/share": {"filesystem"},
              "/usr/share/icons": {"filesystem"},
              "/usr/share/icons/hicolor": {"hicolor-icon-theme", "qmmp", "vim-X11"},
              "/usr/share/icons/hicolor/48x48": {"hicolor-icon-theme", "qmmp"},
              "/usr/share/icons/hicolor/48x48/apps": {"hicolor-icon-theme", "qmmp"},
              "/usr/share/foo": {"pkg-a", "pkg-b"}}
    h = harvest(["/usr/share/icons/hicolor/48x48/apps/x.png", "/usr/share/foo/x.conf"],
                "x", owners=owners)
    assert h.requires == {"main": ["hicolor-icon-theme"]}
    assert any("/usr/share/foo is owned by 2 packages (pkg-a, pkg-b)" in n for n in h.notes)


def test_header_only_requires_go_to_devel():
    owners = {"/usr": {"filesystem"}, "/usr/include": {"filesystem"},
              "/usr/include/boost": {"boost-devel"}}
    h = harvest(["/usr/include/boost/foo.hpp"], "foo", owners=owners)
    assert h.header_only
    assert h.requires == {"devel": ["boost-devel"]}


def test_without_owners_name_heuristic_still_applies():
    h = harvest(["/usr/share/foo/a", "/usr/share/other/b"], "foo")
    assert h.main == ["%{_datadir}/%{name}/", "%{_datadir}/other/b"]


def test_dir_owners_query():
    stdout = ("@@gnustep-filesystem\n/usr/lib64/GNUstep\n/usr/lib64/GNUstep/Makefiles\n"
              "@@gnustep-make\n/usr/bin/gnustep-config\n"
              "/usr/lib64/GNUstep/Makefiles/Additional\n")
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return type("P", (), {"returncode": 0, "stdout": stdout})()

    r = Resolver(run=run, available=True)
    dirs = ["/usr/lib64/GNUstep", "/usr/lib64/GNUstep/Makefiles/Additional", "/usr/x"]
    assert r.dir_owners(dirs) == {"/usr/lib64/GNUstep": {"gnustep-filesystem"},
                                  "/usr/lib64/GNUstep/Makefiles/Additional": {"gnustep-make"},
                                  "/usr/x": set()}
    assert "--setopt=optional_metadata_types=filelists" in calls[0]
    assert calls[0][-1] == ",".join(dirs)
    assert Resolver(available=False).dir_owners(dirs) is None
