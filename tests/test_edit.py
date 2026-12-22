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
