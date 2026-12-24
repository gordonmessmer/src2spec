"""Run builds in mock and classify the outcome."""

from __future__ import annotations

import enum
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ROOT = "fedora-rawhide-x86_64"


class Outcome(enum.Enum):
    SUCCESS = "success"
    UNPACKAGED = "unpackaged files"   # %install produced files missing from %files
    MISSING_FILES = "files not found" # %files lists paths that were not installed
    DEPS_UNRESOLVED = "unresolvable BuildRequires"
    NO_DEBUGINFO = "nothing to put in -debugsource"   # arched package, nothing compiled
    FAILED = "failed"                 # anything else (M3 adds detailed parsing)


@dataclass
class BuildResult:
    outcome: Outcome
    resultdir: Path
    returncode: int
    unpackaged: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    rpms: list[Path] = field(default_factory=list)
    srpm: Path | None = None

    @classmethod
    def from_resultdir(cls, resultdir: Path) -> "BuildResult":
        """A successful build recorded earlier."""
        rpms = sorted(p for p in resultdir.glob("*.rpm") if not p.name.endswith(".src.rpm"))
        srpms = sorted(resultdir.glob("*.src.rpm"))
        return cls(Outcome.SUCCESS, resultdir, 0, rpms=rpms,
                   srpm=srpms[0] if srpms else None)

    @property
    def build_log(self) -> Path:
        return self.resultdir / "build.log"

    @property
    def root_log(self) -> Path:
        return self.resultdir / "root.log"

    def log_tail(self, lines: int = 30) -> str:
        """The most informative tail: build.log if rpmbuild failed, else mock's output."""
        build = self.build_log.read_text(errors="replace") if self.build_log.is_file() else ""
        if re.search(r"^(error: |RPM build errors:)", build, re.M):
            # Drop the %set_build_flags noise (+ export FOO, + FOO=...).
            kept = [ln for ln in build.splitlines()
                    if not re.match(r"^\+ (export \w+$|\w+=)", ln)]
            return "\n".join(kept[-lines:])
        out = self.resultdir / "mock.out"
        text = out.read_text(errors="replace") if out.is_file() else build
        return "\n".join(text.splitlines()[-lines:])


class MockError(Exception):
    pass


_UNPACKAGED_HDR = "Installed (but unpackaged) file(s) found:"
_NO_MATCH_RE = re.compile(r"No match for argument: (\S+)")
_NOT_FOUND_RE = re.compile(r"^\s*(?:error: )?File not found(?: by glob)?: (\S+)\s*$")


def parse_unpackaged(log: str) -> list[str]:
    """Paths listed after rpmbuild's 'Installed (but unpackaged)' error.

    The list appears twice (once inline, once in the 'RPM build errors'
    summary); collect all and de-duplicate, preserving order.
    """
    found: dict[str, None] = {}
    lines = log.splitlines()
    for i, line in enumerate(lines):
        if _UNPACKAGED_HDR not in line:
            continue
        for nxt in lines[i + 1:]:
            m = re.match(r"^\s+(/\S.*?)\s*$", nxt)
            if not m:
                break
            found[m[1]] = None
    return list(found)


def parse_missing(log: str) -> list[str]:
    """Paths from 'File not found: <BUILDROOT>/usr/...' errors, buildroot stripped."""
    found: dict[str, None] = {}
    for line in log.splitlines():
        m = _NOT_FOUND_RE.match(line)
        if m:
            path = m[1]
            # Strip the buildroot prefix: .../BUILDROOT/<path> or .../<nvr>.<arch>/<path>
            m2 = re.search(r"/BUILDROOT(?:/[^/]+\.[^/]+)?(/.*)$", path)
            found[m2[1] if m2 else path] = None
    return list(found)


def parse_unresolved(mock_out: str) -> list[str]:
    """BuildRequires that dnf could not resolve while installing the buildroot."""
    return list(dict.fromkeys(_NO_MATCH_RE.findall(mock_out)))


def classify(returncode: int, build_log: str,
             mock_out: str = "") -> tuple[Outcome, list[str], list[str]]:
    unpackaged = parse_unpackaged(build_log)
    missing = parse_missing(build_log)
    if returncode == 0:
        return Outcome.SUCCESS, [], []
    if (unresolved := parse_unresolved(mock_out)):
        return Outcome.DEPS_UNRESOLVED, [], unresolved
    if missing:
        return Outcome.MISSING_FILES, unpackaged, missing
    if unpackaged:
        return Outcome.UNPACKAGED, unpackaged, []
    # rpm fails here before checking for unpackaged files when an arched package
    # installs nothing compiled (header-only libraries, data-only packages).
    if re.search(r"Empty %files file \S*/debugsourcefiles\.list", build_log):
        return Outcome.NO_DEBUGINFO, [], []
    return Outcome.FAILED, [], []


@dataclass
class MockRunner:
    root: str = DEFAULT_ROOT
    log: callable = print
    addrepos: list = field(default_factory=list)    # mock --addrepo arguments

    def check_available(self) -> None:
        if shutil.which("mock") is None:
            raise MockError("mock is not installed (dnf install mock; and add your "
                            "user to the 'mock' group)")

    def build(self, spec: Path, sources: Path, resultdir: Path, *,
              nocheck: bool = False, keep_buildroot: bool = False) -> BuildResult:
        """Build an SRPM from spec+sources and rebuild it, in one mock call.

        keep_buildroot leaves the chroot and rpmbuild's buildroot in place, for
        `empty_dirs` (mock cleans the chroot before the next build anyway)."""
        self.check_available()
        if resultdir.exists():
            shutil.rmtree(resultdir)
        resultdir.mkdir(parents=True)
        cmd = ["mock", "-r", self.root, "--resultdir", str(resultdir),
               "--spec", str(spec), "--sources", str(sources)]
        for repo in self.addrepos:
            cmd += ["--addrepo", repo]
        if nocheck:
            cmd.append("--nocheck")
        if keep_buildroot:
            cmd += ["--no-cleanup-after", "--rpmbuild-opts=--noclean"]
        self.log(f"Running mock ({self.root}{', no %check' if nocheck else ''}); "
                 f"logs in {resultdir}")
        with open(resultdir / "mock.out", "w") as out:
            proc = subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT)
        log_text = ""
        if (resultdir / "build.log").is_file():
            log_text = (resultdir / "build.log").read_text(errors="replace")
        mock_out = (resultdir / "mock.out").read_text(errors="replace")
        outcome, unpackaged, missing = classify(proc.returncode, log_text, mock_out)
        unresolved = missing if outcome is Outcome.DEPS_UNRESOLVED else []
        if unresolved:
            missing = []
        rpms = sorted(p for p in resultdir.glob("*.rpm") if not p.name.endswith(".src.rpm"))
        srpms = sorted(resultdir.glob("*.src.rpm"))
        return BuildResult(outcome=outcome, resultdir=resultdir,
                           returncode=proc.returncode, unpackaged=unpackaged,
                           missing=missing, unresolved=unresolved, rpms=rpms,
                           srpm=srpms[0] if srpms else None)

    def empty_dirs(self) -> list[str] | None:
        return empty_dirs(self.root)


@dataclass
class MockRepos:
    """The repositories a mock config builds from, as a reposdir for the host's
    dnf, so src2spec's lookups see what the build sees."""
    root: str
    reposdir: Path
    ids: list[str]
    releasever: str
    arch: str


def _config_values(text: str) -> dict:
    """config_opts['key'] = value statements from `mock --debug-config-expanded`
    (values may continue over several lines)."""
    import ast
    values, key, buf = {}, None, []

    def flush():
        if key is not None:
            try:
                values[key] = ast.literal_eval("\n".join(buf))
            except (ValueError, SyntaxError):
                pass
    for line in text.splitlines():
        m = re.match(r"^config_opts\['([^']+)'\] = (.*)$", line)
        if m:
            flush()
            key, buf = m[1], [m[2]]
        elif key is not None:
            buf.append(line)
    flush()
    return values


def mock_repos(root: str, dest: Path, run=None) -> MockRepos | None:
    """Write the enabled repositories of mock config `root` to dest/mock.repo;
    None if mock can't tell."""
    import configparser
    run = run or subprocess.run
    try:
        proc = run(["mock", "-r", root, "--debug-config-expanded"],
                   capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    opts = _config_values(proc.stdout)
    conf = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        conf.read_string(opts.get("dnf.conf", ""))
    except configparser.Error:
        return None
    ids = [name for name in conf.sections() if name != "main"
           and conf[name].get("enabled", "1").strip().lower() not in ("0", "false", "no")]
    if not ids or not opts.get("releasever"):
        return None
    dest.mkdir(parents=True, exist_ok=True)
    out = configparser.ConfigParser(interpolation=None)
    for name in ids:
        out[name] = dict(conf[name])
    with open(dest / "mock.repo", "w") as f:
        out.write(f)
    return MockRepos(root, dest, ids, str(opts["releasever"]),
                     str(opts.get("target_arch") or ""))


# rpm >= 4.20 puts the buildroot in the build directory; older rpm (EPEL
# chroots) in BUILDROOT/<nvr>.
_EMPTY_DIRS_SH = ('for d in /builddir/build/BUILD/*/BUILDROOT /builddir/build/BUILDROOT/*; do '
                  '[ -d "$d" ] && find "$d" -mindepth 1 -type d -empty -printf "/%P\\n"; '
                  'done; true')


def empty_dirs(root: str, run=None) -> list[str] | None:
    """Empty directories in the buildroot of the last build kept with
    keep_buildroot (rpm doesn't report them as unpackaged); None if the
    chroot can't be queried."""
    run = run or subprocess.run
    try:
        proc = run(["mock", "-r", root, "--quiet", "--shell", _EMPTY_DIRS_SH],
                   capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return sorted({ln.strip() for ln in proc.stdout.splitlines() if ln.startswith("/")})


_DOC_INSTALL_RES = [
    re.compile(r"Installing (\S+) to \S*/usr/share/doc/"),                 # meson
    re.compile(r"-- (?:Installing|Up-to-date): \S*/usr/share/doc/\S+/(\S+)$", re.M),  # cmake
    re.compile(r"install .*?(\S+) '?\S*/usr/share/doc/"),                   # make
]


def upstream_doc_installs(build_log: str) -> list[str]:
    """Basenames of documentation files the build system installed itself."""
    names: dict[str, None] = {}
    for rx in _DOC_INSTALL_RES:
        for m in rx.finditer(build_log):
            names[m[1].rsplit("/", 1)[-1]] = None
    return list(names)
