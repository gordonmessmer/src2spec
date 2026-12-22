# src2spec — development plan

Generate idiomatic Fedora RPM specs for software that does not come from a
language registry, guided by mock and fedora-review.

## Decisions

- **Language:** Python (3.12+). Builds on `python3-rpm`, packit's `specfile`,
  Jinja2 for templates.
- **Target:** Fedora Rawhide only, to start (`fedora-rawhide-x86_64` mock root).
  EPEL/stable branches later.
- **Release/changelog:** rpmautospec (`%autorelease` / `%autochangelog`) by
  default; `--no-autospec` produces `Release: 1%{?dist}` and a `%changelog`.
- **Interactivity:** every discovered value is a *fact* with a source and a
  confidence. Only low-confidence or missing facts are prompted for, unless
  `--review-all` is given. `--non-interactive` never prompts and fails if a
  required fact is missing. Command-line values are never prompted for.
- **Safety:** upstream code is never executed on the host. Host-side analysis is
  static (text/TOML/AST parsing). Anything dynamic runs in the mock chroot.
  Archives are extracted with path-traversal protection into a dedicated
  directory.
- **State:** each session lives in an output directory with
  `.src2spec/state.json`, so stages can be resumed.

## Architecture

```
src2spec/
  cli.py            # argparse; subcommands
  state.py          # Fact/Confidence/Session, persisted to .src2spec/state.json
  acquire.py        # URL classification, tags, forge archive URLs, download, extract
  versions.py       # tag -> version parsing and Fedora normalization
  prompt.py         # interactive layer
  detect/
    metadata.py     # name, version, summary, description, URL
    license.py      # SPDX detection (validation vs fedora-license-data: M2)
    buildsys/       # one plugin per build system: score + facts
    registry.py     # PyPI/crates.io/Go/CPAN detection (M6)
    fedora.py       # already-packaged / pending-review checks (M6)
  deps/             # build-file -> BuildRequires, header -> package (M3)
  spec/
    templates/      # Jinja templates per build system
    render.py       # first-pass generation
    edit.py         # subsequent edits via `specfile` (M5)
  mock.py           # mock runner (M1)
  logparse/         # build.log failure patterns -> suggested fixes (M3)
  files.py          # unpackaged-file harvest -> %files, subpackage split (M1/M4)
  review/           # rpmlint + fedora-review, rule -> fix mapping (M5)
```

## Pipeline

1. **Acquire** — URL/path classification; for git repos, `git ls-remote --tags`
   to pick the latest release, forge-specific archive `Source0` (GitHub,
   GitLab, Codeberg/Forgejo); snapshot versioning (`0^YYYYMMDDgit<sha>`) when
   there are no tags; safe extraction.
2. **Registry / Fedora check** — already packaged? Better served by
   pyp2spec / rust2rpm / go2rpm / cpanspec / R2spec / gem2rpm? Offer handoff.
3. **Metadata** — meson.build, CMakeLists.txt, configure.ac, pyproject.toml,
   Cargo.toml, package.json, AppStream metainfo, README.
4. **Build system** — scored detector plugins emitting idiomatic macros
   (`%meson*`, `%cmake*`, `%configure`/`%make_*`, `%pyproject_*`, cargo, Go).
5. **BuildRequires** — static extraction from build files, then the mock
   failure loop (log parsers -> suggested BRs via `dnf repoquery`).
6. **Spec generation** — template render once; later changes via `specfile`
   with a diff shown to the user.
7. **Mock** — `--nocheck` first, then with tests; offer targeted test skips
   with required justification.
8. **File list** — parse "Installed (but unpackaged) file(s) found", macroize
   paths, split `-devel`/`-doc`, `%find_lang`, correct directory ownership.
9. **Review** — rpmlint + `fedora-review --prebuilt`; rules table maps
   findings to auto-fixes or prompts; iterate.

## Milestones

| | Scope | Exit criterion |
|---|---|---|
| **M0** ✅ | CLI, state model, acquisition, metadata, Meson template, rendering | Plausible spec for a simple Meson project (no mock) |
| **M1** ✅ | mock runner, file-list harvest, path macroization, basic `-devel` split and `%find_lang`, `specfile`-based edits | Simple C project -> spec that builds in mock with correct `%files` |
| **M2** ✅ | CMake, Autotools, Makefile, Python detectors; license validation | Golden-spec tests on ~10 real projects |
| **M3** | BR inference + failure-log loop | 5+-dependency project from URL to successful build interactively |
| **M4** | `-doc`/`-static`/header-only/plugin splits, `--with-gnome`/help, systemd/desktop/metainfo, test handling, upstream docs vs. relative `%doc` | Shared lib gets correct `-devel`; no fedora-review `[!]` on layout |
| **M5** | rpmlint/fedora-review integration, rules table, resume | Full loop end-to-end |
| **M6** | Registry detection/handoff; already-packaged check | Correctly redirects a PyPI/crates.io project |
| **M7** | Rust/Go apps outside registries (vendoring, license aggregation), Perl, qmake | |
| **M8** | Non-interactive/CI polish, EPEL targets, package src2spec itself, docs | |

## Backlog from real-project runs

Found by `tests/integration/run-projects.sh`; fixed items are covered by unit tests.

- M3: map `AC_CHECK_LIB`/`AC_SEARCH_LIBS`/`AC_CHECK_HEADERS` and CMake `find_library`/
  `find_path` to packages via `dnf repoquery --whatprovides`.
- M3: parse common configure/CMake/Meson/compiler failures in build.log into BR
  suggestions.
- M4: `%check` failures caused by missing tools (click's pager tests need `less`):
  offer a BuildRequires or a targeted `-k 'not ...'` / `--exclude-regex` skip with a
  justification comment.
- M4: libraries installed to /usr/lib by build systems that ignore libdir: suggest
  the right configure/CMake option instead of only warning.
- M5: rpmlint spelling false positives in descriptions (e.g. Wayland jargon).
- M3: alternative dependency chains (tmux's configure tries tinfow, tinfo, ncursesw,
  ncurses; jemalloc and utf8proc are opt-in) currently all become BuildRequires;
  unresolvable ones are dropped by the build loop, but the rest should be pruned to
  what configure actually uses (compare config.log / root.log).
- M3: map CMake projects that hard-code `lib` via `set(INSTALL_LIB_DIR lib)` to
  `-DINSTALL_LIB_DIR=%{_libdir}`-style arguments instead of only lowering the score.

## Testing

- Unit tests for detectors against synthetic trees.
- Captured build.log corpus as fixtures for `logparse/`.
- Golden-spec tests on pinned upstream tarballs.
- mock/fedora-review integration tests behind a `slow` pytest marker.
- `tests/integration/run-projects.sh OUTROOT URL...` runs the full flow on real
  projects (in the fedora-review container).

## Development host requirements

`mock` (and membership in the `mock` group), `fedora-review`, `rpmlint`,
`rpmdevtools`, `python3-rpm`, `python3-specfile`, `python3-jinja2`,
`python3-pytest`, `git`.
