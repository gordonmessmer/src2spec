"""Locate, download and safely extract upstream sources.

Produces a Source0 template (with RPM macros) plus the extracted tree.
Nothing from the upstream source is executed.
"""

from __future__ import annotations

import datetime as _dt
import re
import shutil
import subprocess
import tarfile
import urllib.parse
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

from . import __version__
from .versions import TagVersion, normalize_version, pick_release

ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2",
                    ".tar.zst", ".tar", ".zip")
USER_AGENT = f"src2spec/{__version__}"


class AcquireError(Exception):
    pass


@dataclass
class Acquired:
    kind: str                     # "archive-url" | "git" | "local-archive" | "local-dir"
    tree: str                     # extracted top-level source directory
    archive: str | None           # downloaded/local archive path
    project_url: str | None       # upstream homepage/repo URL (-> URL:)
    source0: str | None           # Source0 template, using %{url}/%{name}/%{version}/...
    setup_dir: str | None         # extracted top dir name, literal
    version: str | None = None    # Fedora version derived from tag/snapshot
    upstream_version: str | None = None  # raw upstream version if it differs
    tag_template: str | None = None      # tag with version replaced by a macro
    commit: str | None = None
    snapshot_date: str | None = None
    name_hint: str | None = None
    version_source: str | None = None    # where an archive's version came from
    version_conflict: str | None = None  # archive name and top directory disagree

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "Acquired":
        return cls(**d)


# --------------------------------------------------------------------------
# Classification

def is_archive_name(s: str) -> bool:
    path = urllib.parse.urlparse(s).path if "://" in s else s
    return path.lower().endswith(ARCHIVE_SUFFIXES)


def strip_archive_suffix(name: str) -> str:
    low = name.lower()
    for suf in sorted(ARCHIVE_SUFFIXES, key=len, reverse=True):
        if low.endswith(suf):
            return name[: -len(suf)]
    return name


def repo_name_from_url(url: str) -> str:
    path = urllib.parse.urlparse(url).path if "://" in url else url.split(":", 1)[-1]
    base = path.rstrip("/").rsplit("/", 1)[-1]
    return base.removesuffix(".git")


# --------------------------------------------------------------------------
# Forges

@dataclass(frozen=True)
class Forge:
    name: str
    # Templates use {ref} for the tag/commit in macro form.
    tag_archive: str
    commit_archive: str


_GITHUB = Forge("github",
                "%{{url}}/archive/{ref}/%{{name}}-{fileref}.tar.gz",
                "%{{url}}/archive/{ref}/%{{name}}-{fileref}.tar.gz")
_GITLAB = Forge("gitlab",
                "%{{url}}/-/archive/{ref}/%{{name}}-{fileref}.tar.gz",
                "%{{url}}/-/archive/{ref}/%{{name}}-{fileref}.tar.gz")
_FORGEJO = Forge("forgejo",
                 "%{{url}}/archive/{ref}.tar.gz#/%{{name}}-{fileref}.tar.gz",
                 "%{{url}}/archive/{ref}.tar.gz#/%{{name}}-{fileref}.tar.gz")

_FORGE_HOSTS = {
    "github.com": _GITHUB,
    "gitlab.com": _GITLAB,
    "gitlab.gnome.org": _GITLAB,
    "gitlab.freedesktop.org": _GITLAB,
    "invent.kde.org": _GITLAB,
    "salsa.debian.org": _GITLAB,
    "codeberg.org": _FORGEJO,
}


def forge_for(url: str) -> Forge | None:
    host = urllib.parse.urlparse(url).hostname or ""
    return _FORGE_HOSTS.get(host.lower())


def canonical_project_url(url: str) -> str:
    """https://github.com/foo/bar.git -> https://github.com/foo/bar"""
    if url.startswith("git@"):
        host, path = url[4:].split(":", 1)
        url = f"https://{host}/{path}"
    return url.rstrip("/").removesuffix(".git")


# --------------------------------------------------------------------------
# Macro expansion (minimal; python3-rpm is not required for this)

_MACRO_RE = re.compile(r"%\{(\??)([A-Za-z_][A-Za-z0-9_]*)\}")


def expand(template: str, macros: dict[str, str]) -> str:
    def sub(m: re.Match) -> str:
        optional, key = m.group(1), m.group(2)
        if key in macros:
            return macros[key]
        if optional:
            return ""
        raise AcquireError(f"cannot expand %{{{key}}} in {template!r}")
    # Repeat to allow macros that reference other macros (e.g. %{shortcommit}).
    for _ in range(5):
        new = _MACRO_RE.sub(sub, template)
        if new == template:
            break
        template = new
    return template


def source_filename(source0_expanded: str) -> str:
    """The local filename rpmbuild expects for a Source URL (honours '#/')."""
    if "#/" in source0_expanded:
        return source0_expanded.rsplit("#/", 1)[1]
    return urllib.parse.urlparse(source0_expanded).path.rsplit("/", 1)[-1]


# --------------------------------------------------------------------------
# Git helpers (network only; nothing is executed from the repo)

def _git(*args: str, cwd: Path | None = None) -> str:
    try:
        return subprocess.run(["git", *args], cwd=cwd, check=True, text=True,
                              capture_output=True).stdout
    except subprocess.CalledProcessError as e:
        raise AcquireError(f"git {' '.join(args)} failed: {e.stderr.strip()}") from e


def list_tags(url: str) -> list[str]:
    out = _git("ls-remote", "--tags", "--refs", url)
    return [line.split("refs/tags/", 1)[1] for line in out.splitlines()
            if "refs/tags/" in line]


def head_commit_and_date(url: str, workdir: Path) -> tuple[str, str]:
    clone = workdir / "git-head"
    if clone.exists():
        shutil.rmtree(clone)
    # Blobless shallow clone just to read the commit and its date.
    _git("clone", "--quiet", "--depth", "1", "--filter=blob:none", "--no-checkout",
         url, str(clone))
    commit = _git("rev-parse", "HEAD", cwd=clone).strip()
    epoch = int(_git("log", "-1", "--format=%ct", cwd=clone).strip())
    shutil.rmtree(clone)
    date = _dt.datetime.fromtimestamp(epoch, _dt.UTC).strftime("%Y%m%d")
    return commit, date


# --------------------------------------------------------------------------
# Download and extraction

def download(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
            shutil.copyfileobj(resp, f)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        raise AcquireError(f"download of {url} failed: {e}") from e
    tmp.replace(dest)
    return dest


def safe_extract(archive: Path, dest: Path) -> Path:
    """Extract into a fresh directory; return the single top-level directory.

    Rejects absolute paths, '..' components and links escaping the tree.
    """
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                target = (dest / info.filename).resolve()
                if not target.is_relative_to(dest.resolve()):
                    raise AcquireError(f"unsafe path in archive: {info.filename}")
            zf.extractall(dest)
    else:
        try:
            with tarfile.open(archive) as tf:
                tf.extractall(dest, filter="data")
        except (tarfile.TarError, OSError) as e:
            raise AcquireError(f"cannot extract {archive}: {e}") from e
    entries = [p for p in dest.iterdir() if p.name != "pax_global_header"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    # Tarball without a top-level directory ("tarbomb"): %autosetup needs -c.
    return dest


def setup_dir_template(top: str, name: str, version_raw: str,
                       version_macro: str = "%{version}") -> str:
    """Turn 'foo-1.2.3' into '%{name}-%{version}' where possible."""
    t = top.replace(version_raw, version_macro) if version_raw else top
    if t.startswith(name):
        t = "%{name}" + t[len(name):]
    return t


# --------------------------------------------------------------------------
# Entry point

def acquire(arg: str, workdir: Path, *, tag: str | None = None,
            log=print) -> Acquired:
    """Acquire upstream source described by a URL or local path.

    workdir is the session state directory; downloads go to workdir/download
    and extraction to workdir/src.
    """
    download_dir = workdir / "download"
    src_dir = workdir / "src"
    local = Path(arg).expanduser()

    if local.is_dir():
        log(f"Using local source directory {local}")
        dest = src_dir / local.name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(local, dest, symlinks=True,
                        ignore=shutil.ignore_patterns(".git"))
        ident = _archive_identity(local.name, None)
        ident["name_hint"] = ident["name_hint"] or local.name
        if "version_source" in ident:
            ident["version_source"] = "directory name"
        return Acquired(kind="local-dir", tree=str(dest), archive=None,
                        project_url=None, source0=None, setup_dir=local.name, **ident)

    if local.is_file() and is_archive_name(local.name):
        log(f"Extracting local archive {local}")
        archive = download_dir / local.name
        download_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local, archive)
        tree = safe_extract(archive, src_dir)
        return Acquired(kind="local-archive", tree=str(tree), archive=str(archive),
                        project_url=None, source0=local.name,
                        setup_dir=tree.name if tree != src_dir else None,
                        **_archive_identity(local.name, tree.name if tree != src_dir else None))

    if is_archive_name(arg) and "://" in arg:
        filename = source_filename(arg)
        log(f"Downloading {arg}")
        archive = download(arg, download_dir / filename)
        tree = safe_extract(archive, src_dir)
        return Acquired(kind="archive-url", tree=str(tree), archive=str(archive),
                        project_url=None, source0=arg,
                        setup_dir=tree.name if tree != src_dir else None,
                        **_archive_identity(filename, tree.name if tree != src_dir else None))

    if "://" in arg or arg.startswith("git@"):
        return _acquire_git(arg, workdir, download_dir, src_dir, tag=tag, log=log)

    raise AcquireError(f"don't know how to fetch {arg!r}: not a directory, "
                       "archive, or URL")


_JUNK_SUFFIX_RE = re.compile(r"[-_.](src|source|sources|orig|dist|full)$", re.IGNORECASE)
_NAME_VERSION_RE = re.compile(r"^(?:(?P<name>.*?)[-_])?[vV]?(?P<raw>\d[0-9A-Za-z.+_~-]*)$")
_FEDORA_VERSION_RE = re.compile(r"^\d[0-9A-Za-z.+~^]*$")


def split_name_version(stem: str) -> tuple[str | None, str | None]:
    """'htop-3.4.1' -> ('htop', '3.4.1'); 'v1.2' -> (None, '1.2'); 'foo' -> ('foo', None)."""
    stem = _JUNK_SUFFIX_RE.sub("", stem)
    m = _NAME_VERSION_RE.match(stem)
    if not m:
        return stem or None, None
    if not _FEDORA_VERSION_RE.match(normalize_version(m["raw"])):
        return stem, None
    return m["name"] or None, m["raw"]


def _name_from_archive(filename: str) -> str:
    stem = strip_archive_suffix(filename)
    return split_name_version(stem)[0] or stem


def _archive_identity(filename: str, top: str | None) -> dict:
    """Name hint and version fields for an archive or directory, from its file
    name and (as a cross-check, or a fallback for 'v1.2.tar.gz') its top directory."""
    fname, fver = split_name_version(strip_archive_suffix(filename))
    dname, dver = split_name_version(top) if top else (None, None)
    out: dict = {"name_hint": fname or dname or strip_archive_suffix(filename)}
    raw = fver or dver
    if raw is None:
        return out
    version = normalize_version(raw)
    out |= {"version": version, "upstream_version": raw if raw != version else None,
            "version_source": "archive name" if fver else "top directory of the archive"}
    if fver and dver and normalize_version(dver) != version:
        out["version_conflict"] = f"the archive name says {fver}, its top directory {dver}"
    return out


def _acquire_git(url: str, workdir: Path, download_dir: Path, src_dir: Path, *,
                 tag: str | None, log) -> Acquired:
    project_url = canonical_project_url(url)
    name = repo_name_from_url(project_url)
    forge = forge_for(project_url)
    if forge is None:
        raise AcquireError(
            f"{project_url} is not on a recognised forge; git archives for other "
            "hosts are not supported yet. Pass a release tarball URL instead.")

    log(f"Listing tags of {project_url}")
    tags = list_tags(url)
    chosen: TagVersion | None
    if tag:
        from .versions import parse_tag
        chosen = parse_tag(tag)
        if tag not in tags:
            raise AcquireError(f"tag {tag!r} not found in {project_url}")
        if chosen is None:
            raise AcquireError(f"cannot derive a version from tag {tag!r}")
    else:
        chosen = pick_release(tags, name_hint=name)

    macros = {"url": project_url, "name": name}
    if chosen is not None:
        log(f"Selected release tag {chosen.tag} (version {chosen.version})")
        if chosen.raw == chosen.version:
            vmacro, upstream_version = "%{version}", None
        else:
            vmacro, upstream_version = "%{upstream_version}", chosen.raw
        tag_template = chosen.prefix + vmacro
        source0 = forge.tag_archive.format(ref=tag_template, fileref=vmacro)
        macros |= {"version": chosen.version, "upstream_version": chosen.raw}
        result = Acquired(kind="git", tree="", archive=None, project_url=project_url,
                          source0=source0, setup_dir=None, version=chosen.version,
                          upstream_version=upstream_version,
                          tag_template=tag_template, name_hint=name)
    else:
        log("No release tags found; packaging a snapshot of the default branch")
        commit, date = head_commit_and_date(url, workdir)
        version = f"0^{date}git{commit[:7]}"
        source0 = forge.commit_archive.format(ref="%{commit}", fileref="%{shortcommit}")
        macros |= {"version": version, "commit": commit, "shortcommit": commit[:7]}
        result = Acquired(kind="git", tree="", archive=None, project_url=project_url,
                          source0=source0, setup_dir=None, version=version,
                          commit=commit, snapshot_date=date, name_hint=name)

    expanded = expand(source0, macros)
    archive = download(expanded.split("#/", 1)[0], download_dir / source_filename(expanded))
    tree = safe_extract(archive, src_dir)
    result.tree = str(tree)
    result.archive = str(archive)
    result.setup_dir = tree.name if tree != src_dir else None
    return result
