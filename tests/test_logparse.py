from src2spec.logparse import analyze
from src2spec.resolve import Resolver, Want, resolve_want


def wants(log):
    return [f.want for f in analyze(log)]


def test_meson_program_and_dependency():
    log = ("Program scdoc found: NO\n"
           "meson.build:39:8: ERROR: Program 'scdoc' not found or not executable\n")
    assert wants(log) == [Want("program", ("scdoc",), "meson find_program()")]
    log = 'meson.build:12:6: ERROR: Dependency "wayland-client" not found, tried pkgconfig\n'
    assert wants(log)[0].names == ("pkgconfig(wayland-client)",)


def test_configure_yacc_and_pkgconfig():
    log = ('checking for yacc... no\nconfigure: error: "yacc not found"\n')
    assert wants(log) == [Want("capability", ("byacc",), "configure")]
    log = ("configure: error: Package requirements (glib-2.0 >= 2.70) were not met:\n\n"
           "No package 'glib-2.0' found\n")
    assert wants(log) == [Want("capability", ("pkgconfig(glib-2.0)",), "pkg-config")]
    log = 'configure: error: "libevent not found"\n'
    assert wants(log) == [Want("any", ("libevent", "event"), "configure")]


def test_cmake():
    log = ("CMake Error at /usr/share/cmake/Modules/FindPackageHandleStandardArgs.cmake:\n"
           "  Could NOT find ZLIB (missing: ZLIB_LIBRARY ZLIB_INCLUDE_DIR)\n")
    assert wants(log)[0].names == ("pkgconfig(zlib)",)
    log = ('  Could not find a package configuration file provided by "fmt" with any\n'
           '  By not providing "Findfmt.cmake" in CMAKE_MODULE_PATH this project\n')
    assert [w.names for w in wants(log)] == [("cmake(fmt)",)]


def test_compiler_linker_shell():
    log = ("src/main.c:3:10: fatal error: curses.h: No such file or directory\n"
           "/usr/bin/ld: cannot find -lncursesw: No such file or directory\n"
           "/bin/sh: line 1: scdoc: command not found\n"
           "autoreconf: failed to run libtoolize: No such file or directory\n"
           "configure.ac:42: error: possibly undefined macro: AX_CHECK_COMPILE_FLAG\n")
    assert wants(log) == [
        Want("header", ("curses.h",), "compiler"),
        Want("lib", ("ncursesw",), "linker"),
        Want("program", ("scdoc",), "missing tool"),
        Want("capability", ("libtool",), "missing tool"),
        Want("capability", ("autoconf-archive",), "autoconf macro AX_CHECK_COMPILE_FLAG"),
    ]


def test_no_false_positives():
    log = ("checking for foo... not found\nProgram git found: NO\n"
           "-- Could not find Doxygen; docs disabled? no\n")
    assert wants(log) == []


class FakeRun:
    def __init__(self, table):
        self.table = table
        self.calls = []

    def __call__(self, cmd, **kw):
        cap = cmd[cmd.index("--whatprovides") + 1]
        self.calls.append(cap)

        class P:
            returncode = 0
            stdout = "\n".join(self.table.get(cap, [])) + "\n"
        return P()


def resolver(table):
    return Resolver(run=FakeRun({"rpm": ["rpm"], **table}), available=True)


def test_resolve_header_lib_program():
    r = resolver({"/usr/include/curses.h": ["ncurses-devel"],
                  "/usr/lib64/libncursesw.so": ["ncurses-devel"],
                  "/usr/bin/scdoc": ["scdoc"],
                  "/usr/include/stdio.h": ["glibc-devel"],
                  "/usr/lib64/libevent.so": ["libevent-devel", "libevent-compat-devel"]})
    assert resolve_want(Want("header", ("curses.h",), "x"), r)[0] == "ncurses-devel"
    assert resolve_want(Want("lib", ("ncursesw",), "x"), r)[0] == "ncurses-devel"
    assert resolve_want(Want("program", ("scdoc",), "x"), r)[0] == "/usr/bin/scdoc"
    br, why = resolve_want(Want("header", ("stdio.h",), "x"), r)
    assert br is None and "toolchain" in why
    assert resolve_want(Want("any", ("libevent", "event"), "x"), r)[0] == "libevent-devel"
    assert resolve_want(Want("lib", ("nope",), "x"), r)[0] is None


def test_resolve_offline():
    r = Resolver(available=False)
    assert resolve_want(Want("capability", ("pkgconfig(x)",), "o"), r)[0] == "pkgconfig(x)"
    assert resolve_want(Want("program", ("scdoc",), "o"), r)[0] == "/usr/bin/scdoc"
    assert resolve_want(Want("header", ("x.h",), "o"), r)[0] is None


def test_resolver_caches():
    run = FakeRun({"rpm": ["rpm"], "pkgconfig(a)": ["a-devel"]})
    r = Resolver(run=run, available=True)
    r.exists("pkgconfig(a)")
    r.exists("pkgconfig(a)")
    assert run.calls.count("pkgconfig(a)") == 1


def test_configure_library_search_context():
    log = ("checking for keypad in -lncursesw6... no\n"
           "checking for keypad in -lncursesw6 -ltinfow6... no\n"
           "checking for keypad in -lncursesw... no\n"
           "checking for keypad in -lcurses -ltinfo... no\n"
           "checking for foo.h... no\n"
           "configure: error: cannot find required curses/ncurses library\n")
    assert wants(log) == [
        Want("lib", ("ncursesw6", "ncursesw", "curses"), "configure library search"),
        Want("header", ("foo.h",), "configure header check"),
    ]


def test_header_in_subdirectory():
    r = resolver({"/usr/include/*/netlink/attr.h": ["libnl3-devel"]})
    assert resolve_want(Want("header", ("netlink/attr.h",), "x"), r)[0] == "libnl3-devel"


def test_pkgconf_not_found():
    assert wants("Package 'libpcre' not found\n")[0].names == ("pkgconfig(libpcre)",)
