"""Is this project already in Fedora, or under review?

Three independent signals, each optional (offline -> unknown):
- a Rawhide package whose URL is this project's repository (catches packages
  named differently from upstream, e.g. libfoo vs foo);
- a dist-git repository named like the package (also finds retired ones);
- an open "Review Request" bug in Bugzilla.
"""

from __future__ import annotations

import subprocess
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable

from ..net import Fetcher, get_json, quote, same_project

DIST_GIT = "https://src.fedoraproject.org"
BUGZILLA = "https://bugzilla.redhat.com"


@dataclass
class FedoraStatus:
    by_url: list[str] = field(default_factory=list)      # source package names
    dist_git: list[str] = field(default_factory=list)    # active dist-git repos
    retired: list[str] = field(default_factory=list)     # retired in rawhide
    reviews: list[tuple[int, str]] = field(default_factory=list)   # (bug, summary)

    @property
    def packaged(self) -> list[str]:
        return sorted(set(self.by_url) | set(self.dist_git))

    @property
    def anything(self) -> bool:
        return bool(self.packaged or self.retired or self.reviews)

    def describe(self) -> list[str]:
        lines = []
        for name in self.packaged:
            why = []
            if name in self.by_url:
                why.append("same upstream URL")
            if name in self.dist_git:
                why.append("dist-git")
            lines.append(f"{name} is already packaged ({', '.join(why)}): "
                         f"{DIST_GIT}/rpms/{name}")
        for name in self.retired:
            lines.append(f"{name} was packaged but is retired in Rawhide; reviving it "
                         f"needs a re-review: {DIST_GIT}/rpms/{name}")
        for bug, summary in self.reviews:
            lines.append(f"open review request: {BUGZILLA}/show_bug.cgi?id={bug} "
                         f"({summary})")
        return lines


def name_variants(name: str) -> list[str]:
    variants = [name, name.lower()]
    base = name.lower().removeprefix("lib")
    variants += [base, f"lib{base}"]
    return list(dict.fromkeys(v for v in variants if v))


def packages_with_url(project_url: str, run: Callable = subprocess.run,
                      repo: str = "rawhide") -> list[str] | None:
    """Source packages in the repository whose URL is project_url."""
    cmd = ["dnf", "-q", "repoquery", f"--repo={repo}", f"--releasever={repo}",
           "--qf", "%{source_name} %{url}\n"]
    try:
        proc = run(cmd, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    out = set()
    for ln in proc.stdout.splitlines():
        parts = ln.split(None, 1)
        if len(parts) == 2 and same_project(parts[1], project_url):
            out.add(parts[0])
    return sorted(out)


def dist_git_status(name: str, fetch: Fetcher) -> str | None:
    """'active', 'retired', 'absent' or None (unknown)."""
    status, _ = fetch(f"{DIST_GIT}/api/0/rpms/{quote(name)}")
    if status == 404:
        return "absent"
    if status != 200:
        return None
    # Retired packages keep their repository, with only dead.package on rawhide.
    status, _ = fetch(f"{DIST_GIT}/rpms/{quote(name)}/raw/rawhide/f/dead.package")
    if status is None:
        return None
    return "retired" if status == 200 else "active"


def open_reviews(name: str, fetch: Fetcher) -> list[tuple[int, str]] | None:
    query = urllib.parse.urlencode([
        ("product", "Fedora"), ("component", "Package Review"),
        ("summary", f"Review Request: {name} "), ("resolution", "---"),
        ("include_fields", "id,summary")])
    status, data = fetch(f"{BUGZILLA}/rest/bug?{query}")
    if status != 200 or not isinstance(data, dict):
        return None
    out = []
    for bug in data.get("bugs") or []:
        summary = bug.get("summary", "")
        # "Review Request: foo - description": match the exact name.
        head = summary.split(":", 1)[-1].strip().split(" ", 1)[0]
        if head.lower() == name.lower():
            out.append((bug.get("id"), summary))
    return out


def check_fedora(name: str, project_url: str | None, *, fetch: Fetcher = get_json,
                 run: Callable = subprocess.run) -> FedoraStatus:
    st = FedoraStatus()
    if project_url:
        st.by_url = packages_with_url(project_url, run) or []
    for v in name_variants(name):
        s = dist_git_status(v, fetch)
        if s == "active":
            st.dist_git.append(v)
        elif s == "retired":
            st.retired.append(v)
    st.reviews = open_reviews(name, fetch) or []
    return st
