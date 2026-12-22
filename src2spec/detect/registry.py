"""Recognise projects published to a language registry.

Fedora has dedicated spec generators for these (pyp2spec, rust2rpm, go2rpm,
cpanspec, gem2rpm, R2rpm) that know the ecosystem's conventions far better
than a generic tool can, so src2spec offers to hand such projects off.

Candidates come from static parsing of the source tree; the registry is then
asked whether the project exists and whether its metadata points back at the
same repository ("same repository" vs. "name only").
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ..net import Fetcher, get_json, quote, same_project


@dataclass
class Candidate:
    registry: str          # "PyPI", "crates.io", ...
    name: str              # name in the registry
    found_in: str          # file it came from


@dataclass
class RegistryMatch:
    registry: str
    name: str
    tool: str              # Fedora generator
    tool_package: str      # Fedora package that ships it
    command: list[str]
    registry_url: str
    same_repo: bool        # registry metadata points at this repository
    latest: str | None = None
    urls: list[str] = field(default_factory=list)
    fedora_name: str | None = None   # the name the generator would give the package

    @property
    def confidence(self) -> str:
        return "same repository" if self.same_repo else "name only"


# --------------------------------------------------------------------------
# Static candidates

def _toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(errors="replace"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _python(tree: Path) -> Candidate | None:
    name = _toml(tree / "pyproject.toml").get("project", {}).get("name")
    if isinstance(name, str):
        return Candidate("PyPI", name, "pyproject.toml")
    cfg = tree / "setup.cfg"
    if cfg.is_file():
        m = re.search(r"(?ms)^\[metadata\].*?^name\s*=\s*([\w.-]+)\s*$",
                      cfg.read_text(errors="replace"))
        if m:
            return Candidate("PyPI", m[1], "setup.cfg")
    setup = tree / "setup.py"
    if setup.is_file():
        m = re.search(r"""\bname\s*=\s*['"]([\w.-]+)['"]""", setup.read_text(errors="replace"))
        if m:
            return Candidate("PyPI", m[1], "setup.py")
    return None


def _rust(tree: Path) -> Candidate | None:
    pkg = _toml(tree / "Cargo.toml").get("package", {})
    name = pkg.get("name")
    if not isinstance(name, str) or pkg.get("publish") is False or pkg.get("publish") == []:
        return None
    return Candidate("crates.io", name, "Cargo.toml")


def _go(tree: Path) -> Candidate | None:
    gomod = tree / "go.mod"
    if not gomod.is_file():
        return None
    m = re.search(r"(?m)^module\s+(\S+)", gomod.read_text(errors="replace"))
    return Candidate("Go modules", m[1].strip('"'), "go.mod") if m else None


def _perl(tree: Path) -> Candidate | None:
    meta = tree / "META.json"
    if meta.is_file():
        try:
            name = json.loads(meta.read_text(errors="replace")).get("name")
        except ValueError:
            name = None
        if isinstance(name, str):
            return Candidate("CPAN", name, "META.json")
    for fname in ("Makefile.PL", "Build.PL"):
        f = tree / fname
        if f.is_file():
            text = f.read_text(errors="replace")
            m = re.search(r"""\b(?:DISTNAME|dist_name)\s*=>\s*['"]([\w:-]+)['"]""", text) or \
                re.search(r"""\b(?:NAME|module_name)\s*=>\s*['"]([\w:]+)['"]""", text)
            if m:
                return Candidate("CPAN", m[1].replace("::", "-"), fname)
    dist = tree / "dist.ini"
    if dist.is_file():
        m = re.search(r"(?m)^name\s*=\s*([\w-]+)", dist.read_text(errors="replace"))
        if m:
            return Candidate("CPAN", m[1], "dist.ini")
    return None


def _ruby(tree: Path) -> Candidate | None:
    for spec in sorted(tree.glob("*.gemspec")):
        m = re.search(r"""\.name\s*=\s*['"]([\w.-]+)['"]""", spec.read_text(errors="replace"))
        if m:
            return Candidate("RubyGems", m[1], spec.name)
    return None


def _r(tree: Path) -> Candidate | None:
    desc = tree / "DESCRIPTION"
    if not desc.is_file():
        return None
    text = desc.read_text(errors="replace")
    m = re.search(r"(?m)^Package:\s*([\w.]+)\s*$", text)
    if m and re.search(r"(?m)^(Version|Title):", text):
        return Candidate("CRAN", m[1], "DESCRIPTION")
    return None


def candidates(tree: Path) -> list[Candidate]:
    out = []
    for fn in (_rust, _go, _python, _perl, _ruby, _r):
        if (c := fn(tree)) is not None:
            out.append(c)
    return out


# --------------------------------------------------------------------------
# Registry lookups

def _go_escape(path: str) -> str:
    """Module path escaping for the Go module proxy (uppercase -> !lowercase)."""
    return re.sub(r"[A-Z]", lambda m: "!" + m[0].lower(), path)


def _lookup(c: Candidate, fetch: Fetcher) -> tuple[bool | None, list[str], str | None, str]:
    """(exists, project URLs, latest version, page URL); exists None = unknown."""
    n = quote(c.name)
    if c.registry == "PyPI":
        page = f"https://pypi.org/project/{c.name}/"
        status, data = fetch(f"https://pypi.org/pypi/{n}/json")
        if status != 200 or not isinstance(data, dict):
            return (False if status == 404 else None), [], None, page
        info = data.get("info") or {}
        urls = list((info.get("project_urls") or {}).values()) + [info.get("home_page")]
        return True, [u for u in urls if u], info.get("version"), page
    if c.registry == "crates.io":
        page = f"https://crates.io/crates/{c.name}"
        status, data = fetch(f"https://crates.io/api/v1/crates/{n}")
        if status != 200 or not isinstance(data, dict):
            return (False if status == 404 else None), [], None, page
        crate = data.get("crate") or {}
        urls = [crate.get("repository"), crate.get("homepage")]
        return (True, [u for u in urls if u],
                crate.get("max_stable_version") or crate.get("max_version"), page)
    if c.registry == "Go modules":
        page = f"https://pkg.go.dev/{c.name}"
        status, data = fetch(f"https://proxy.golang.org/{_go_escape(c.name)}/@latest")
        if status != 200 or not isinstance(data, dict):
            return (False if status in (404, 410) else None), [], None, page
        # The module path itself names the repository for forge-hosted modules.
        return True, [f"https://{c.name}"], (data.get("Version") or "").lstrip("v") or None, page
    if c.registry == "CPAN":
        page = f"https://metacpan.org/dist/{c.name}"
        status, data = fetch(f"https://fastapi.metacpan.org/v1/release/{n}")
        if status != 200 or not isinstance(data, dict):
            return (False if status == 404 else None), [], None, page
        res = data.get("resources") or {}
        repo = res.get("repository") or {}
        urls = [repo.get("web"), repo.get("url"), res.get("homepage")]
        return True, [u for u in urls if u], data.get("version"), page
    if c.registry == "RubyGems":
        page = f"https://rubygems.org/gems/{c.name}"
        status, data = fetch(f"https://rubygems.org/api/v1/gems/{n}.json")
        if status != 200 or not isinstance(data, dict):
            return (False if status == 404 else None), [], None, page
        urls = [data.get("source_code_uri"), data.get("homepage_uri")]
        return True, [u for u in urls if u], data.get("version"), page
    if c.registry == "CRAN":
        page = f"https://cran.r-project.org/package={c.name}"
        status, data = fetch(f"https://crandb.r-pkg.org/{n}")
        if status != 200 or not isinstance(data, dict):
            return (False if status == 404 else None), [], None, page
        urls = re.split(r"[,\s]+", data.get("URL") or "") + [data.get("BugReports")]
        return True, [u for u in urls if u], data.get("Version"), page
    return None, [], None, ""


def _command(c: Candidate, version: str | None, autospec: bool) -> tuple[str, str, list[str]]:
    if c.registry == "PyPI":
        cmd = ["pyp2spec", c.name] + (["-v", version] if version else [])
        return "pyp2spec", "pyp2spec", cmd
    if c.registry == "crates.io":
        pkgid = f"{c.name}@{version}" if version else c.name
        return "rust2rpm", "rust2rpm", ["rust2rpm", pkgid] + \
            ([] if autospec else ["--no-rpmautospec"])
    if c.registry == "Go modules":
        cmd = ["go2rpm", "-L"] + (["-v", version] if version else []) + \
            ([] if autospec else ["-n"]) + [c.name]
        return "go2rpm", "go2rpm", cmd
    if c.registry == "CPAN":
        return "cpanspec", "cpanspec", ["cpanspec", c.name]
    if c.registry == "RubyGems":
        return "gem2rpm", "rubygem-gem2rpm", ["gem2rpm", "--fetch", c.name,
                                              "-o", f"rubygem-{c.name}.spec"]
    if c.registry == "CRAN":
        return "R2rpm", "R2spec", ["R2rpm", c.name] + ([] if autospec else ["--no-rpmautospec"])
    raise ValueError(c.registry)


def go_package_name(path: str) -> str:
    """go2rpm's package name for an import path (checked against go2rpm
    --print-name): golang.org/x/tools -> golang-x-tools, google.golang.org/grpc
    -> golang-google-grpc, gopkg.in/yaml.v3 -> golang-gopkg-yaml3,
    github.com/BurntSushi/toml -> golang-github-burntsushi-toml."""
    host, _, rest = path.lower().partition("/")
    if host == "golang.org" and rest.startswith("x/"):
        host, rest = "x", rest[2:]
    elif host == "google.golang.org":
        host = "google"
    elif host == "gopkg.in":
        host = "gopkg"
        rest = re.sub(r"\.v(\d+)$", r"\1", rest)
    else:
        host = host.split(".")[0]
    return "golang-" + re.sub(r"[/.]+", "-", f"{host}/{rest}".strip("/"))


def fedora_name(registry: str, name: str) -> str:
    """Fedora's naming convention for a package from this registry."""
    if registry == "PyPI":
        return "python-" + re.sub(r"[-_.]+", "-", name).lower()
    if registry == "crates.io":
        return f"rust-{name}"
    if registry == "CPAN":
        return f"perl-{name}"
    if registry == "RubyGems":
        return f"rubygem-{name}"
    if registry == "CRAN":
        return f"R-{name}"
    if registry == "Go modules":
        return go_package_name(name)
    return name


def find_registry_matches(tree: Path, project_url: str | None, version: str | None,
                          autospec: bool = True,
                          fetch: Fetcher = get_json) -> list[RegistryMatch]:
    """Registry projects this tree is published as, best first."""
    out = []
    for c in candidates(tree):
        exists, urls, latest, page = _lookup(c, fetch)
        if not exists:
            continue
        same = any(same_project(u, project_url) for u in urls)
        # Package the version src2spec acquired if the registry has it; generators
        # default to the latest otherwise.
        use = version if version and latest and version == latest else None
        tool, tool_pkg, cmd = _command(c, use, autospec)
        out.append(RegistryMatch(c.registry, c.name, tool, tool_pkg, cmd, page, same,
                                 latest, urls, fedora_name(c.registry, c.name)))
    out.sort(key=lambda m: not m.same_repo)
    return out
