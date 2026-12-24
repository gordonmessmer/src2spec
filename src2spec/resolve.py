"""Map capabilities and file paths to Fedora packages with dnf repoquery."""

from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Callable

# Packages that are always present when compiling (via gcc/gcc-c++/glibc-devel),
# so a library or header they provide needs no BuildRequires.
IMPLICIT_PACKAGES = {"glibc", "glibc-devel", "glibc-headers", "glibc-headers-x86",
                     "kernel-headers", "gcc", "gcc-c++", "libstdc++-devel", "libgcc",
                     "libxcrypt-devel", "glibc-common", "glibc-static"}
LIBDIRS = ("/usr/lib64", "/usr/lib")


@dataclass
class Resolver:
    """dnf-backed resolver. `available` is False when dnf/the repo can't be used."""

    repo: str = "rawhide"
    releasever: str = "rawhide"
    run: Callable = subprocess.run
    cache: dict[str, list[str]] = field(default_factory=dict)
    available: bool | None = None
    extra_repos: list = field(default_factory=list)   # repos.ExtraRepo
    # The mock config's repositories (mock.MockRepos); without it, the host's
    # Rawhide repository.
    base: object = None

    def _repo_args(self) -> list[str]:
        if self.base is not None:
            b = self.base
            args = [f"--setopt=reposdir={b.reposdir}", f"--releasever={b.releasever}"]
            args += [f"--repo={i}" for i in b.ids]
            if b.arch and b.arch != platform.machine():
                args.append(f"--forcearch={b.arch}")
        else:
            args = [f"--repo={self.repo}", f"--releasever={self.releasever}"]
        for r in self.extra_repos:
            args += [f"--repofrompath={r.id},{r.url}", f"--repo={r.id}"]
        return args

    def describe(self) -> str:
        from .repos import describe
        return describe(self.extra_repos, self.base.root if self.base else "Rawhide")

    def _query(self, cap: str) -> list[str] | None:
        cmd = ["dnf", "-q", "repoquery", *self._repo_args(), "--whatprovides", cap,
               "--qf", "%{name}\n"]
        try:
            proc = self.run(cmd, capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        return sorted({ln.strip() for ln in proc.stdout.splitlines() if ln.strip()})

    def check_available(self) -> bool:
        if self.available is None:
            self.available = shutil.which("dnf") is not None and \
                self._query("rpm") is not None
        return self.available

    def whatprovides(self, cap: str) -> list[str] | None:
        """Package names providing cap, [] if none, None if we can't tell."""
        if cap in self.cache:
            return self.cache[cap]
        if not self.check_available():
            return None
        result = self._query(cap)
        if result is not None:
            self.cache[cap] = result
        return result

    def exists(self, cap: str) -> bool | None:
        pkgs = self.whatprovides(cap)
        return None if pkgs is None else bool(pkgs)

    def dir_owners(self, dirs: list[str], batch: int = 200) -> dict[str, set[str]] | None:
        """Packages owning each directory ({} entry = no owner), or None if the
        repositories can't be queried. Directories are only in the filelists
        metadata, and one query per batch returns each owner's file list, which
        maps the owners back to individual directories."""
        if not dirs:
            return {}
        if not self.check_available():
            return None
        owners: dict[str, set[str]] = {d: set() for d in dirs}
        for i in range(0, len(dirs), batch):
            chunk = dirs[i:i + batch]
            cmd = ["dnf", "-q", "repoquery", *self._repo_args(),
                   "--setopt=optional_metadata_types=filelists",
                   "--qf", "@@%{name}\n%{files}\n", "--file", ",".join(chunk)]
            try:
                proc = self.run(cmd, capture_output=True, text=True, timeout=600)
            except (OSError, subprocess.TimeoutExpired):
                return None
            if proc.returncode != 0:
                return None
            current = None
            for line in proc.stdout.splitlines():
                if line.startswith("@@"):
                    current = line[2:].strip()
                elif current and line in owners:
                    owners[line].add(current)
        return owners

    def package_for_file(self, path: str) -> str | None:
        """Best single package for a file path (prefers -devel), or None."""
        pkgs = self.whatprovides(path) or []
        if not pkgs:
            return None
        devel = [p for p in pkgs if p.endswith("-devel")]
        # Prefer the shortest name: libfoo-devel over libfoo-compat-devel.
        return sorted(devel or pkgs, key=lambda p: (len(p), p))[0]


@dataclass(frozen=True)
class Want:
    """A build requirement expressed as something other than a package name."""
    kind: str        # "lib" | "header" | "program" | "capability"
    names: tuple     # alternatives, in preference order
    origin: str      # human-readable source, e.g. "configure.ac AC_CHECK_LIB"


def resolve_want(want: Want, resolver: Resolver) -> tuple[str | None, str]:
    """Return (BuildRequires or None, explanation)."""
    if want.kind == "any":
        # Ambiguous name from an error message: program, library, pkg-config module.
        for kind, names in (("program", want.names), ("lib", want.names),
                            ("capability", tuple(f"pkgconfig({n})" for n in want.names))):
            br, why = resolve_want(Want(kind, names, want.origin), resolver)
            if br or "toolchain" in why or "unavailable" in why:
                return br, why
        return None, f"nothing in {resolver.describe()} provides {' or '.join(want.names)}"
    if not resolver.check_available():
        # Without a resolver, capabilities and programs can still be used as-is.
        if want.kind == "capability":
            return want.names[0], "unverified (resolver unavailable)"
        if want.kind == "program":
            return f"/usr/bin/{want.names[0]}", "unverified (resolver unavailable)"
        return None, "resolver unavailable"
    for name in want.names:
        if want.kind == "lib":
            candidates = [f"{d}/lib{name}.so" for d in LIBDIRS]
        elif want.kind == "header":
            # Many libraries install under a subdirectory (/usr/include/libnl3/...).
            candidates = [f"/usr/include/{name}", f"/usr/include/*/{name}"]
        elif want.kind == "program":
            candidates = [f"/usr/bin/{name}"]
        else:
            candidates = [name]
        for cap in candidates:
            pkgs = resolver.whatprovides(cap)
            if pkgs is None:
                return None, "resolver unavailable"
            if not pkgs:
                continue
            if set(pkgs) & IMPLICIT_PACKAGES:
                return None, f"{name} is provided by the toolchain"
            if want.kind == "program":
                return cap, f"{name} -> {cap}"
            if want.kind == "capability":
                return cap, f"{cap} exists"
            pkg = resolver.package_for_file(cap)
            return pkg, f"{name} -> {pkg}"
    return None, f"nothing in {resolver.describe()} provides {' or '.join(want.names)}"
