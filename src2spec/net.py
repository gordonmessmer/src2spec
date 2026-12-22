"""Small HTTP helpers for registry and Fedora lookups.

Lookups are advisory: every failure (offline, timeout, unexpected response)
returns "unknown" rather than raising, and callers carry on without them.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .acquire import USER_AGENT

# (status, parsed JSON or None); status is None when the request failed.
Fetcher = Callable[[str], tuple[int | None, Any]]


def get_json(url: str, timeout: float = 15) -> tuple[int | None, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(4_000_000)
            try:
                return resp.status, json.loads(body)
            except ValueError:
                return resp.status, None
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, OSError, ValueError):
        return None, None


def quote(s: str) -> str:
    return urllib.parse.quote(s, safe="")


def normalize_repo_url(url: str | None) -> str | None:
    """'git+https://www.GitHub.com/Owner/Repo.git/' -> 'github.com/owner/repo'.

    Only host and the first two path segments are kept, so project pages and
    repository URLs of the same forge project compare equal.
    """
    if not url or not isinstance(url, str):
        return None
    u = url.strip().removeprefix("git+")
    if u.startswith("git@") and ":" in u:
        host, path = u[4:].split(":", 1)
        u = f"https://{host}/{path}"
    if "://" not in u:
        u = "https://" + u
    p = urllib.parse.urlparse(u)
    host = (p.hostname or "").lower().removeprefix("www.")
    if not host:
        return None
    parts = [s for s in p.path.split("/") if s][:2]
    if parts:
        parts[-1] = re.sub(r"\.git$", "", parts[-1])
    return "/".join([host, *parts]).lower()


def same_project(a: str | None, b: str | None) -> bool:
    na, nb = normalize_repo_url(a), normalize_repo_url(b)
    # Require host plus owner/repo, or an exact host match for project sites.
    return bool(na and nb and na == nb and ("/" in na or a.rstrip("/") == b.rstrip("/")))
