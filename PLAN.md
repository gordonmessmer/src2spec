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
- **Scope:** don't duplicate existing registry-based generators (pyp2spec,
  rust2rpm, go2rpm/go-vendor-tools, cpanspec, gem2rpm, R2spec). Focus on projects
  that have no such tooling (C/C++ with Meson, CMake, Autotools, Make, and
  similar). The Python detector from M2 stays but gets no further investment;
  registry projects are covered by detecting them and handing off (M6).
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
    registry.py     # PyPI/crates.io/Go/CPAN/RubyGems/CRAN detection + handoff (M6)
    fedora.py       # already-packaged / retired / pending-review checks (M6)
  deps/             # build-file -> BuildRequires, header -> package (M3)
  spec/
    templates/      # Jinja templates per build system
    render.py       # first-pass generation
    edit.py         # subsequent edits via `specfile` (M5)
  mock.py           # mock runner (M1)
  logparse/         # build.log failure patterns -> suggested fixes (M3)
  files.py          # unpackaged-file harvest -> %files, subpackage split (M1/M4)
  review.py         # rpmlint + fedora-review, rule -> fix mapping (M5)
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
| **M3** ✅ | BR inference + failure-log loop | 5+-dependency project from URL to successful build interactively |
| **M4** ✅ | `-static` handling, `--with-gnome`/help, systemd/desktop/metainfo, test handling, upstream docs vs. relative `%doc` | Shared lib gets correct `-devel`; no fedora-review `[!]` on layout |
| **M5** ✅ | rpmlint/fedora-review integration, rules table, resume | Full loop end-to-end |
| **M6** ✅ | Registry detection/handoff; already-packaged check | Correctly redirects a PyPI/crates.io project |
| **M7** | Other non-registry build systems: qmake, SCons, waf, Zig, plain scripts, header-only libraries | |
| **M8** | Non-interactive/CI polish, EPEL targets, package src2spec itself, docs | |

## Backlog from real-project runs

Found by `tests/integration/run-projects.sh`; fixed items are covered by unit tests.

- Libraries installed to /usr/lib by build systems that ignore libdir: suggest
  the right configure/Make option instead of only warning (CMake is handled).
- `-doc` and plugin subpackage splits (deferred from M4; header-only libraries
  are in M7).
- When `%check` is disabled, drop BuildRequires that were only added for it
  (earlyoom keeps `golang` after its network-dependent Go tests are disabled).
- Autotools/CMake equivalent of Meson feature disabling: map unavailable
  dependencies to `--without-foo`/`--disable-foo` (AC_ARG_WITH/AC_ARG_ENABLE) or
  `-DWITH_FOO=OFF` (option()).
- Prune BuildRequires that configure probed but didn't use (tmux's ncurses
  alternatives) by comparing config.log / root.log after a successful build.
- Projects that need dependencies Fedora has retired can only be reported, not
  fixed. (the_silver_searcher's last release needs pcre1; Fedora packages a newer
  snapshot, which the M6 already-packaged check now points at.)
- Registry handoff for C projects that also publish Python bindings from the
  same repository: the PyPI match stops `-y` runs; consider preferring the
  native build system when one is detected with high confidence.

## Review loop (M5)

After a successful build, rpmlint runs on the spec, SRPM and RPMs. Each check
maps to a rule in `review.RULES`: *fix* (edit the spec, then rebuild),
*explain* (advice for the packager), or *ignore* (noise, e.g. `no-documentation`
on `-devel`). Unknown checks show `rpmlint -e`'s explanation. Spelling false
positives can go into `<name>.rpmlintrc` filters (asked, default no). When
rpmlint has nothing left to fix, `fedora-review --prebuilt` runs and its
failed checks are reported. `src2spec review DIR` re-runs this on the last
successful build. `src2spec new` resumes an interrupted session (answers
already given are kept) until the spec is written.

## Registry handoff and Fedora checks (M6)

After detection, `detect/registry.py` looks for registry metadata (pyproject /
setup.cfg / setup.py, Cargo.toml, go.mod, META.json / Makefile.PL / dist.ini,
*.gemspec, R DESCRIPTION) and asks the registry whether the project exists.
A match whose registry metadata points at the same repository is a handoff:
interactively, src2spec offers to run pyp2spec / rust2rpm / go2rpm / cpanspec
/ gem2rpm / R2rpm in the output directory; with `-y` it prints the command and
stops (exit 1). Name-only matches are just a note. It also reports whether
Fedora already has the package under the generator's naming scheme
(python-*, rust-*, golang-* as go2rpm names them, ...).

Once the name is confirmed, `detect/fedora.py` checks for a Rawhide package
with the same upstream URL (`dnf repoquery`), dist-git repositories for name
variants (active or retired via `dead.package`), and open Bugzilla review
requests. Interactively, an existing package or review asks before continuing
(default no); `-y` warns and continues. `--no-registry-check` and
`--no-fedora-check` skip these; all lookups degrade to "unknown" offline.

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
