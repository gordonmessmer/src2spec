# src2spec

src2spec writes idiomatic Fedora RPM spec files for software that isn't
published to a language registry: C and C++ projects built with Meson, CMake,
Autotools, qmake or plain Makefiles, header-only libraries, and collections of
scripts.

It fetches the source, detects what it can (name, version, license, build
system, dependencies), asks you about anything it isn't sure of, then builds
the package in mock. The `%files` lists come from what the build actually
installed. Finally it reviews the result with rpmlint and fedora-review,
fixing the routine findings itself.

Projects published to PyPI, crates.io, the Go module proxy, CPAN, RubyGems or
CRAN are better served by Fedora's dedicated generators (pyp2spec, rust2rpm,
go2rpm, cpanspec, gem2rpm, R2rpm). src2spec recognises these projects and
offers to hand them off.

The output is a starting point for a package review, not a replacement for
one. Read the spec before you submit it.

## Installation

    sudo dnf install src2spec            # once packaged
    pip install src2spec                 # from PyPI
    pip install .                        # from a checkout

src2spec runs on Fedora and related distributions. Its `specfile` dependency
uses the system's rpm Python bindings (`python3-rpm`), which pip can't
install. In a virtual environment, create it with `--system-site-packages`
so those bindings are visible:

    python3 -m venv --system-site-packages ~/.venvs/src2spec
    ~/.venvs/src2spec/bin/pip install src2spec

src2spec needs:

- **always:** Python 3.12 or later, `python3-jinja2`, `python3-specfile`,
  `git` and `fedora-license-data`.
- **to look up dependencies in the build's repositories:** `dnf`.
- **to scan licenses, build and review:** `mock`, `rpmlint` and `fedora-review`.
- **to build in mock:** your user must be in the `mock` group.

## Usage

    src2spec new https://github.com/example/project
    src2spec new ./project-1.2.tar.gz -o ~/rpms/project
    src2spec build  [OUTDIR]      # rebuild after editing the spec
    src2spec review [OUTDIR]      # rerun rpmlint and fedora-review

### `new`

`new` creates a session directory (by default `./<name>`). It works through
these steps:

1. Acquire the source: a git URL (the latest release tag is used unless you
   pass `--tag`), an archive URL, a local archive or a local directory.
2. Check registries and Fedora. If a registry generator fits the project, or
   Fedora already has the package or an open review request for it,
   src2spec says so and asks whether to continue. Turn these checks off with
   `--no-registry-check` and `--no-fedora-check`.
3. Detect metadata and the build system. When several build systems are
   present, you choose one.
4. Scan every file's license with scancode, in a separate mock chroot. Tests,
   docs, build machinery and code for other operating systems are left out,
   since the License: tag covers what's installed. You see the breakdown
   (which license applies where, and anything a reviewer is likely to ask
   about) before you confirm the License tag. When more than one license
   applies, the spec gets a comment that says which parts carry which
   license. `--no-license-scan` skips the scan.
5. Write the spec and start the build loop. `--no-build` stops after the
   spec is written.

Every detected value has a confidence level. src2spec only asks about values
it isn't confident about; pass `--review-all` to confirm every value. Values
given on the command line (`--name`, `--license`, `--build-system`, …) are
never replaced by detected ones. If you stop before the spec is written,
rerunning the same `new` command resumes the session. `--force` starts over.

Specs use rpmautospec (`%autorelease`, `%autochangelog`) unless you pass
`--no-autospec`. Builds use `fedora-rawhide-x86_64` unless you pass
`--mock-root`. Dependency lookups use the same repositories as the mock
config, including any extra ones a custom config defines.

### The build loop

The first build runs with `--nocheck`, so a broken test suite doesn't hide
packaging problems. src2spec reads the logs, adds missing BuildRequires,
moves unpackaged files into `%files` (splitting out `-devel` where it
applies, and owning the directories no other package owns, including empty
ones that rpm doesn't report), then builds again with `%check` enabled. If
the tests need the network, it offers to disable them with a `%bcond` and an
explanatory comment.

Each spec change is shown as a diff. You can accept it, reject it, or edit
the resulting spec in `$EDITOR`. Proposed lists work the same way: you can
accept, reject, or edit them one item per line. This covers suggested
BuildRequires, BuildRequires to remove, build options to disable (Meson
features, `--without-foo`/`--disable-foo` for configure, `-DWITH_FOO=OFF` for
CMake) and spelling filters. Routine changes, such as turning off debuginfo for a
header-only library, are applied with the diff shown. `--review-all` asks
about those too. `-y` accepts everything. `--max-iterations` limits the
number of builds.

### Review

After a successful build, src2spec runs rpmlint on the SRPM and binary RPMs.
It handles each finding in one of three ways:

- **fix:** fixes it in the spec, for example a trailing dot in the Summary,
  description wrapping, rpath, or file permissions on documentation;
- **explain:** tells you what the finding means and what to do about it;
- **ignore:** skips it, because the finding is known to be noise.

fedora-review then runs on the prebuilt packages. src2spec reads its JSON
results and lists the checks that failed. Pass `--no-fedora-review` to skip
fedora-review (it takes a few minutes), or `--no-review` to skip both.

### Dependencies outside Rawhide

`--copr OWNER/PROJECT` and `--addrepo URL|DIR` add repositories for
dependencies. src2spec uses them for its own lookups, for mock and for
fedora-review, and saves them in the session. `--addrepo` can also point at
an earlier src2spec session, which provides that session's latest
successful build. That lets you build a stack one package at a time:

    src2spec new URL --copr me/my-stack
    src2spec new ./libbar --addrepo ../libfoo

## Safety

- **Upstream code:** detection reads files without executing them. Upstream
  build scripts, `configure` and tests run only inside mock.
- **The network:** network access is limited to downloading the source and
  read-only lookups:
  - the mock config's repositories and any you add, via `dnf repoquery`;
  - registry APIs;
  - Fedora dist-git;
  - Bugzilla.
- **Your files:** everything is written inside the session directory.

## Non-interactive use and CI

Pass `-y`/`--non-interactive` to accept detected values without prompting.
src2spec fails if a required value can't be determined. Without `-y`,
src2spec refuses to start when standard input isn't a terminal, instead of
hanging on a prompt.

Exit status:

| code | meaning |
|------|---------|
| 0 | finished: spec written (built and reviewed unless disabled) |
| 1 | failed |
| 2 | usage error |
| 3 | stopped on purpose before writing a spec (registry handoff, package already in Fedora, or you quit) |

`--report FILE` writes a JSON summary with:

- the exit status;
- the spec path;
- the last build's outcome and packages;
- the remaining rpmlint and fedora-review findings;
- dependencies that no configured repository provides, and what src2spec did
  about each (disabled the option that needs it, kept it, or removed it);
- any handoff or Fedora status.

## Development

    pip install -e '.[test]'
    pytest

The unit tests need neither network access nor mock.
`tests/integration/run-projects.sh` runs src2spec end to end against real
upstream projects. That needs mock and network access, and takes a while.

PLAN.md describes the design, milestones and backlog.

## License

0BSD
