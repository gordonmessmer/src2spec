# src2spec — development plan

Generate idiomatic Fedora RPM specs for software that does not come from a
language registry, guided by mock and fedora-review.

## Decisions

- **Language:** Python (3.12+). Builds on `python3-rpm`, packit's `specfile`,
  Jinja2 for templates.
- **Target:** Fedora Rawhide by default (`fedora-rawhide-x86_64` mock root).
  No target-specific behavior: other targets come from the mock root.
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
| **M7** ✅ | Ask when several build systems match; header-only libraries (`-devel`-only layout); qmake (Qt 5/6); plain scripts (no build system) | A header-only library, a Qt application and a script-only project each build in mock |
| **M8** ✅ | Non-interactive/CI polish (TTY check, exit codes, `--report`), package src2spec itself (spec, man page), README | src2spec's own spec builds in mock; a CI run can tell success, failure and a deliberate stop apart |

## Build systems added in M7

- **Header-only libraries** are recognised after the first build: the main
  package would hold only docs while -devel has headers and no shared library.
  Following the guidelines, everything moves to -devel, which gets
  `Provides: %{name}-static`, no base package is built, the base package is
  never noarch, -devel is noarch unless it installs into %{_libdir}, and
  `%global debug_package %{nil}` is added (rpm otherwise fails on an empty
  debugsourcefiles.list before the unpackaged-files check; that failure is now
  its own outcome).
- **qmake:** `%{qmake_qt5}`/`%{qmake_qt6}`, `%make_install INSTALL_ROOT=...`,
  Qt modules as `cmake(QtNModule)` BuildRequires, `qtN-linguist` for
  translations, `QT_QPA_PLATFORM=offscreen` for GUI tests. The Qt major version
  comes from version-specific modules or QT_MAJOR_VERSION checks, otherwise it
  is asked (Qt 6 preferred). Windows/macOS scopes and project-internal
  libraries are ignored.
- **Plain scripts:** only when there are no build files at all. Scripts with
  a shebang (helpers like install.sh skipped) are a list the user confirms or
  edits; man pages and bash/zsh/fish completions are installed; noarch;
  `%py3_shebang_fix` for Python scripts; bats tests in %check.

## Not planned

- **EPEL / other targets as special cases:** src2spec avoids
  target-specific behavior; the mock root (`--mock-root`) defines the target.
  Resolving dependencies through the mock root (see "Package sources beyond
  Rawhide") makes other targets work generically, without EPEL-specific code.
- **Zig, waf, SCons:** not worth the effort for now. Few active projects use
  waf or SCons, and both describe builds in Python (`wscript`, `SConstruct`)
  that src2spec won't run on the host, so it could only offer a skeleton spec
  plus notes. Zig needs a specific compiler version and fetches dependencies
  from URLs at build time, so it would need vendoring. Revisit if there's
  demand.

## Backlog from real-project runs

Found by `tests/integration/run-projects.sh`; fixed items are covered by unit tests.

- Libraries installed to /usr/lib by build systems that ignore libdir: suggest
  the right configure/Make option instead of only warning (CMake is handled).
- `-doc` and plugin subpackage splits (deferred from M4; header-only libraries
  are in M7).
- README summaries can pick an unhelpful sentence (ani-cli: "ani-cli is on
  scoop."); skip paragraphs about installation channels and package managers.
- Scripts projects: commands the scripts run (curl, jq, ...) aren't turned
  into Requires; a scan for common commands could propose them.
- When `%check` is disabled, drop BuildRequires that were only added for it
  (earlyoom keeps `golang` after its network-dependent Go tests are disabled).
- ✅ Autotools/CMake equivalent of Meson feature disabling: dependencies are
  mapped to `--without-foo`/`--disable-foo` when checked in an
  AC_ARG_WITH/AC_ARG_ENABLE action or an if/AS_IF testing its variable, and to
  `-DWITH_FOO=OFF` inside `if(WITH_FOO)` (option()/cmake_dependent_option()).
  A dependency maps only to one clear option: not when it's also checked
  unconditionally, and with several gating options only to the one named
  after it (curl: openssl -> CURL_USE_OPENSSL, not CURL_USE_SCHANNEL). Build
  options like `--enable-static` don't count (htop checks static-link
  libraries under it). Used both at detection and for dependencies a build
  log names.
- Prune BuildRequires that configure probed but didn't use (tmux's ncurses
  alternatives) by comparing config.log / root.log after a successful build.
- Dependencies Fedora has retired (the_silver_searcher's last release needs
  pcre1) can't come from Rawhide, but may come from Copr or a local build; see
  "Package sources beyond Rawhide". (Fedora itself packages a newer
  the_silver_searcher snapshot, which the M6 already-packaged check points at.)

## User control: accept / edit / reject everywhere

Today only the package metadata can be edited, and only when it's prompted for;
most later decisions are yes/no, and some are made without asking. Goal: one
consistent "accept / edit / reject" interaction wherever src2spec proposes a
value or a change, with `-y` accepting everything as now. Editing the spec
between steps also works (later edits preserve user changes).

Metadata:
- [x] Ask when more than one build system is detected (M7: the top-scoring
      one is recorded at LOW confidence, so it's prompted; `-y` still takes the
      top score).
- [x] Show the tidied summary (period, leading name or article removed,
      shortened) before applying it: Enter accepts, or type a replacement.
- [x] `--description` / `--description-file` alongside the other metadata
      flags.
- [x] `--review-all` for `src2spec build` and `src2spec review` (asks about
      routine changes too).

Lists (`Prompter.review_list`: accept / edit in `$EDITOR` / reject):
- [x] BuildRequires from static detection, editable with `--review-all`.
- [x] BuildRequires suggested from build-failure logs; rejected suggestions
      aren't proposed again.
- [x] BuildRequires that can't be installed: choose which to remove.
- [x] Meson feature options disabled before the first build because a
      dependency isn't in Rawhide (was automatic).
- [x] rpmlint spelling filters: choose the words (default: none).

Spec changes (`Prompter.review_change`: diff, then accept / edit the result in
`$EDITOR` / reject):
- [x] Harvested `%files` and subpackages, review fixes, Meson options from
      build logs, and the doc-conflict move (was automatic).
- [x] Routine changes (debuginfo off for header-only builds, the test
      handling chosen at the prompt) show the diff and are only asked about
      with `--review-all`.
- [x] Source0 / `%autosetup -n` / URL macroization: not prompted. Unlike
      the other metadata, Source0 isn't guessed; it follows from the input.
      For a different Source0, start from that URL. Local directories and
      archives get a warning that Source0 must become an upstream URL before
      submitting, and how to get there. (A `--source-url` that checked a local
      tree against a release archive was tried and dropped: when the URL
      exists, `src2spec new URL` does the same with fewer steps.) The
      packager name only appears with `--no-autospec` and comes from
      `rpmdev-packager`, the standard place to set it.

## Package sources beyond Rawhide (Copr stacks, local chains)

Fedora shouldn't be treated as the only source of RPMs: developers build
stacks in Copr, including stacks meant for later review, and dependencies may
come from a Copr project or from earlier local builds. Previously, dependency
lookups always queried Rawhide only: BuildRequires that Rawhide lacks were
removed (and Meson features disabled) without asking, and dependencies found
in build logs were reported as unavailable.

- [x] `--addrepo URL|DIR` (repeatable) and `--copr OWNER/PROJECT` (derives
      the results URL for the mock root's chroot), saved in the session.
      The same list goes to the dependency and directory-owner lookups (dnf
      `--repofrompath`), to mock (`--addrepo`) and to fedora-review
      (`--mock-options`, repeating its defaults).
- [x] Local stacks: `--addrepo` pointing at an earlier src2spec session uses
      its last successful build, indexed with `createrepo_c` in src2spec's
      own state directory, and re-indexed on every run so a rebuilt package
      below in the stack is picked up. Verified with libFoo (CMake) and Bar
      (Autotools, `AC_CHECK_LIB(Foo)`): Bar gets `BuildRequires:
      libFoo-devel`, builds, and passes fedora-review.
- [x] A BuildRequire found in no configured repository: keep or remove it
      (accept / edit / reject). `-y` removes it for plain Rawhide, as before,
      and keeps it when extra repositories are configured.
- [x] Directory owners come from the same repositories, so a stack's own
      `*-filesystem` package is recognised.
- [x] Messages say "not in Rawhide and N extra repositories" and suggest
      building the dependency first and passing it with `--addrepo`; the
      already-packaged / retired checks stay Fedora-specific and advisory.
- [x] Lookups use the mock config's repositories: `mock -r <root>
      --debug-config-expanded` gives the expanded dnf.conf; its enabled
      repositories go to a reposdir in the session (`.src2spec/repos/`), and
      the host's dnf queries them with that releasever (and `--forcearch` for
      other architectures). So `--mock-root fedora-43-x86_64` or an EPEL root
      no longer looks dependencies and directory owners up in Rawhide, and a
      custom config's own repositories are seen without `--addrepo`. Falls
      back to the host's Rawhide repository (with a note for non-default
      roots) when the config can't be read. Faster than running repoquery
      inside the chroot, which costs mock's startup per query.
- [x] Not planned: "keep anyway" for log-derived dependencies, and several
      sessions in order as one command. Both lead toward recursing through a
      dependency stack: finding each dependency's upstream source, ordering
      the builds, and rebuilding what depends on what. That's a separate
      tool's job, one that drives src2spec one package at a time. src2spec
      supplies the pieces: `--addrepo` with earlier sessions, exit codes,
      and `--report`, whose `unavailable` list names each dependency no
      repository provides (capability, origin: detection / build log /
      buildroot, the evidence, and what src2spec did: option disabled,
      kept, removed, or none). It's kept in the session, so a later
      `src2spec build` report includes what detection found.

## Directory ownership

A package must own the directories it creates, or require a package that
owns them, and must not own directories other packages own (fedora-review
checks both). rpm reports only unpackaged files, so the harvest has to work
out directories itself. After a build with unpackaged files, every parent
directory is looked up in the repositories (one `dnf repoquery --file`
query with filelists metadata; ~5 s for SOPE's 40 directories):

- owned by `filesystem`: nothing to do;
- owned by other packages: `Requires:` the single owner, or the
  `*-filesystem` one, or one named after a path component (hicolor ->
  hicolor-icon-theme); otherwise a note asks the packager to choose
  between requiring and co-owning;
- owned by nothing: the topmost such directory is owned wholesale (`dir/`)
  when all its files go to one subpackage; otherwise `%dir` in the base
  package and the same decision one level down.

The package's own name doesn't count as "another owner" (repackaging
something already in Fedora). Without repository access, the old name-based
heuristic applies.

- [x] Empty directories created by `make install` (e.g. `/var/lib/foo`):
      rpm doesn't report them, so the `--nocheck` builds run with
      `--no-cleanup-after --rpmbuild-opts=--noclean` and a `mock --shell`
      `find -type d -empty` lists them afterwards (~1 s). The ones nothing
      packages and no other package owns go through the same harvest, also
      after an otherwise successful build; rejected ones are remembered in the
      session and not proposed again.
- [x] A later harvest round could add `dir/` next to file entries from an
      earlier round in the same directory (rpm warns "File listed twice").
      The harvest now reads what the spec already lists (macros expanded,
      globs and braces kept) and owns a directory wholesale only when nothing
      inside it is listed yet; otherwise `%dir` and the same decision one
      level down. The name-based heuristic (no repository access) goes
      through the same logic, which also stops it from listing `dir/` in both
      the base package and -devel.

## License detection that reduces review loops

The License: tag is a frequent cause of review round-trips. Neither tool
fills it in: rpmlint only validates the tag against Fedora's SPDX list
(`invalid-license`); fedora-review validates it with `license-validate`
(`CheckLicenseFieldSPDX`, after macro expansion) and runs `licensecheck -r`,
whose output uses descriptive names, not SPDX IDs. Even its SPDX mode
(`--shortname-scheme=spdx`) reported htop as `GPL-2`, dropping the "or later"
from its "GPLv2+" headers (Fedora: `GPL-2.0-or-later`).

src2spec today: licenses declared in build files and AppStream metadata, a
text classifier for top-level license files (MEDIUM confidence at most), a
small "any later version" check over the README and a few sources, and
validation against fedora-license-data. No per-file scanning, so bundled code
under a different license goes unnoticed.

Tools in Rawhide, tried on htop: **scancode-toolkit** (32.5; per-file SPDX
expressions, ~35 s for htop; still reported most files as
`GPL-2.0-or-later AND GPL-2.0-only` because the "GPLv2+, see COPYING" header
points at the GPLv2 text, so a human decision remains necessary);
**askalono** (one license text -> SPDX ID with a score; COPYING ->
`GPL-2.0-only`, 0.988); **reuse** (REUSE-layout projects); **licensecheck**.

- [x] Run scancode in the mock chroot (static, but keeps a large dependency
      and untrusted input off the host): a dedicated chroot
      (`--uniqueext src2spec-scan`) kept between runs; the JSON is cached in
      the session. `--no-license-scan` skips it; without mock it's skipped
      with a warning.
- [x] Only matches found in the file itself count: scancode follows "see
      COPYING" references and adds the referenced text, which is where htop's
      "GPL-2.0-or-later AND GPL-2.0-only" came from. Partial matches (<80%
      coverage) are dropped.
- [x] Summarize by license and directory, leaving out files that don't end
      up in binary packages (tests, CI, docs, `LICENSES/`, build machinery,
      code for other operating systems). Bundled/vendored code counts.
- [x] Present the breakdown before the License question; a scan result that
      differs from the detected license replaces it at LOW confidence, so
      the user decides (values from the command line are kept). Notes: "or
      later" headers next to an "only" license text, files that really are
      "only" (htop's linux/IOPriority.h), scancode-specific LicenseRef terms,
      files without notices, licenses not allowed in Fedora.
- [x] Record the reasoning in the spec: a comment above License: naming
      which parts carry which license (only when the final tag is the
      scanned expression), and a multi-line `%{shrink:...}` when the tag
      would pass 79 columns.
- [x] Validate with `license-validate` when installed (what fedora-review
      uses), alongside the fedora-license-data check.
- [ ] askalono / licensecheck as faster fallbacks when mock or scancode
      isn't wanted.
- [ ] Refine "likely shipped" with the harvested file list after the first
      build (e.g. drop a bundled directory that isn't compiled).

## Python bindings and the registry handoff

- [ ] Use `[build-system] build-backend` from pyproject.toml to decide the
      PyPI handoff. Backends that drive the native build (`mesonpy`,
      `scikit_build_core`) or pure-Python backends mean a Python package:
      hand off to pyp2spec, as now. A native project whose top-level
      Meson/CMake/Autotools build installs libraries, headers or pkg-config
      files on its own, with Python packaging as a secondary part, should
      continue with src2spec and only mention the PyPI project. Today any
      same-repository PyPI match triggers the handoff (and stops `-y` runs).
- [ ] `python3-%{name}` subpackage when a native build installs Python
      modules (today they land in the main package's `%files`), and an option
      to build bindings packaged in a subdirectory (`python/`, `bindings/`).
- [ ] Decide whether to keep the frozen Python detector/template as a
      fallback for projects not on PyPI, or remove it and rely on pyp2spec
      (check whether `pyp2spec --path` covers unpublished projects).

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
