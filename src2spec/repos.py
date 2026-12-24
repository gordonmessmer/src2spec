"""Extra package repositories: Copr projects, URLs, local repos and earlier
src2spec sessions (for building a stack package by package).

The same list goes to the dependency and directory-owner lookups (dnf
--repofrompath), to mock (--addrepo) and to fedora-review, so all of them
see the packages the build will see.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

COPR_RESULTS = "https://download.copr.fedorainfracloud.org/results"
_CHROOT_RE = re.compile(r"^(fedora|epel|centos-stream|rhel|mageia|opensuse)-[\w.]+-\w+$")


class RepoError(Exception):
    pass


@dataclass
class ExtraRepo:
    id: str          # repository id for dnf
    url: str         # baseurl: https://... or file:///...
    label: str       # for messages
    source: str = "" # the --addrepo argument (a resolved path for directories)
    session: bool = False   # an earlier src2spec session: re-indexed on every run

    @property
    def mock_arg(self) -> str:
        """mock --addrepo takes local repositories as plain paths."""
        return self.url.removeprefix("file://") if self.url.startswith("file://") else self.url

    def to_json(self) -> dict:
        return asdict(self)


def copr_url(project: str, root: str) -> str:
    """owner/project (or @group/project) -> the Copr results URL for root's chroot."""
    if not re.match(r"^@?[\w.-]+/[\w.+-]+$", project):
        raise RepoError(f"--copr expects OWNER/PROJECT or @GROUP/PROJECT, not {project!r}")
    chroot = Path(root).name.removesuffix(".cfg")
    if not _CHROOT_RE.match(chroot):
        raise RepoError(f"can't derive a Copr chroot from the mock root {root!r}; "
                        "use --addrepo with the repository URL instead")
    return f"{COPR_RESULTS}/{project}/{chroot}/"


def _session_repo(path: Path, run: Callable | None) -> Path:
    """The last successful build of an earlier session, indexed as a repository."""
    state = json.loads((path / ".src2spec" / "state.json").read_text())
    for build in reversed(state.get("data", {}).get("builds", [])):
        resultdir = Path(build["resultdir"])
        if build.get("outcome") == "success" and any(resultdir.glob("*.rpm")):
            break
    else:
        raise RepoError(f"{path} has no successful build yet; run `src2spec build {path}`")
    if run is None:
        if shutil.which("createrepo_c") is None:
            raise RepoError("createrepo_c is needed to use an earlier session as a "
                            "repository (dnf install createrepo_c)")
        run = subprocess.run
    proc = run(["createrepo_c", "--quiet", str(resultdir)], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RepoError(f"createrepo_c failed in {resultdir}: {proc.stderr.strip()}")
    return resultdir


def resolve_repo(arg: str, index: int, run: Callable | None = None) -> ExtraRepo:
    """Turn an --addrepo argument into a repository."""
    rid = f"src2spec-extra-{index}"
    if re.match(r"^(https?|ftp|file)://", arg):
        return ExtraRepo(rid, arg, arg, source=arg)
    path = Path(arg).expanduser().resolve()
    if not path.is_dir():
        raise RepoError(f"--addrepo {arg}: not a URL or a directory")
    if (path / ".src2spec" / "state.json").is_file():
        repo = _session_repo(path, run)
        return ExtraRepo(rid, f"file://{repo}", f"src2spec session {path}", source=str(path),
                         session=True)
    if (path / "repodata" / "repomd.xml").is_file():
        return ExtraRepo(rid, f"file://{path}", str(path), source=str(path))
    raise RepoError(f"--addrepo {arg}: no repodata/ there; run `createrepo_c {arg}` first, "
                    "or point at a src2spec session directory")


def source_key(arg: str) -> str:
    """How an --addrepo argument is recorded (directories as resolved paths)."""
    if re.match(r"^(https?|ftp|file)://", arg):
        return arg
    return str(Path(arg).expanduser().resolve())


def describe(repos: list[ExtraRepo], base: str = "Rawhide") -> str:
    """'Rawhide' or 'Rawhide and 2 extra repositories', for messages; `base`
    names the mock config when its repositories are used."""
    if not repos:
        return base
    return f"{base} and {len(repos)} extra repositor{'y' if len(repos) == 1 else 'ies'}"
