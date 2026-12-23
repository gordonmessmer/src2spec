Name:           src2spec
Version:        0.1.0
Release:        %autorelease
Summary:        Generate Fedora RPM specs for software outside language registries

License:        0BSD
URL:            https://github.com/gordonmessmer/src2spec
Source0:        %{url}/archive/v%{version}/%{name}-%{version}.tar.gz

BuildArch:      noarch

BuildRequires:  python3-devel
BuildRequires:  python3dist(pytest)
BuildRequires:  argparse-manpage
BuildRequires:  fedora-license-data

Requires:       git-core
Requires:       fedora-license-data
Requires:       dnf5
Recommends:     mock
Recommends:     rpmlint
Recommends:     fedora-review

%description
src2spec writes idiomatic Fedora RPM spec files for software that isn't
published to a language registry: C and C++ projects built with Meson, CMake,
Autotools, qmake or plain Makefiles, header-only libraries, and collections
of scripts. It detects metadata and dependencies, asks about values it isn't
sure of, builds in mock to harvest the file lists, and reviews the result
with rpmlint and fedora-review.


%prep
%autosetup -p1


%generate_buildrequires
%pyproject_buildrequires


%build
%pyproject_wheel
PYTHONPATH=$PWD argparse-manpage --module src2spec.cli --function build_parser \
    --project-name %{name} --prog %{name} --version %{version} \
    --description "generate Fedora RPM specs from upstream source" \
    --manual-title "User Commands" \
    --output %{name}.1


%install
%pyproject_install
%pyproject_save_files -l src2spec
install -Dpm 0644 %{name}.1 %{buildroot}%{_mandir}/man1/%{name}.1


%check
%pytest


%files -f %{pyproject_files}
%doc README.md PLAN.md
%{_bindir}/%{name}
%{_mandir}/man1/%{name}.1*


%changelog
%autochangelog
