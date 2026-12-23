"""Turn the list of installed-but-unpackaged files into %files entries."""

from __future__ import annotations

import fnmatch
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

# Longest/most specific prefixes first. Values are Fedora Rawhide macros.
PATH_MACROS: list[tuple[str, str]] = [
    ("/usr/lib/systemd/system-preset", "%{_presetdir}"),
    ("/usr/lib/systemd/system", "%{_unitdir}"),
    ("/usr/lib/systemd/user", "%{_userunitdir}"),
    ("/usr/lib/sysusers.d", "%{_sysusersdir}"),
    ("/usr/lib/tmpfiles.d", "%{_tmpfilesdir}"),
    ("/usr/lib/udev/rules.d", "%{_udevrulesdir}"),
    ("/usr/lib/modules-load.d", "%{_modulesloaddir}"),
    ("/usr/share/bash-completion/completions", "%{bash_completions_dir}"),
    ("/usr/share/zsh/site-functions", "%{zsh_completions_dir}"),
    ("/usr/share/fish/vendor_completions.d", "%{fish_completions_dir}"),
    ("/usr/share/metainfo", "%{_metainfodir}"),
    ("/usr/share/man", "%{_mandir}"),
    ("/usr/share/info", "%{_infodir}"),
    ("/usr/share/doc", "%{_docdir}"),
    ("/usr/share", "%{_datadir}"),
    ("/usr/include", "%{_includedir}"),
    ("/usr/libexec", "%{_libexecdir}"),
    ("/usr/lib64", "%{_libdir}"),
    ("/usr/lib", "%{_prefix}/lib"),
    ("/usr/bin", "%{_bindir}"),
    ("/usr/sbin", "%{_sbindir}"),
    ("/etc", "%{_sysconfdir}"),
    ("/var/lib", "%{_sharedstatedir}"),
    ("/var", "%{_localstatedir}"),
    ("/run", "%{_rundir}"),
    ("/usr", "%{_prefix}"),
]

# Directories under which a package-named subdirectory is owned wholesale.
COLLAPSIBLE_PARENTS = ["/usr/share", "/usr/lib64", "/usr/lib", "/usr/libexec",
                       "/usr/include", "/etc", "/usr/share/doc", "/var/lib",
                       "/usr/lib64/cmake", "/usr/lib/cmake", "/usr/share/cmake",
                       "/etc/xdg"]

# Shared directories that must never be owned by a leaf package.
SHARED_DIRS = {
    "/usr/share/applications", "/usr/share/icons", "/usr/share/metainfo",
    "/usr/share/man", "/usr/share/locale", "/usr/share/pixmaps", "/usr/share/info",
    "/usr/share/pkgconfig", "/usr/share/dbus-1", "/usr/share/glib-2.0",
    "/usr/share/mime", "/usr/share/bash-completion", "/usr/share/zsh",
    "/usr/share/fish", "/usr/share/doc", "/usr/share/licenses", "/usr/share/help",
    "/usr/share/aclocal", "/usr/share/cmake", "/usr/share/gir-1.0", "/usr/share/vala",
    "/usr/share/polkit-1", "/usr/share/fonts", "/usr/share/themes",
    "/usr/share/thumbnailers", "/usr/share/gtk-doc", "/usr/share/X11",
    "/usr/share/wayland-sessions", "/usr/share/xsessions",
    "/usr/lib64/pkgconfig", "/usr/lib64/cmake", "/usr/lib64/girepository-1.0",
    "/usr/lib/systemd", "/usr/lib/udev", "/usr/lib/sysusers.d", "/usr/lib/tmpfiles.d",
    "/usr/lib/python3", "/usr/lib/pkgconfig", "/usr/lib/debug",
    "/etc/xdg", "/etc/profile.d", "/etc/sysconfig", "/etc/dbus-1",
    "/etc/systemd", "/etc/udev", "/etc/pam.d", "/etc/logrotate.d",
}

_COMPRESS_RE = re.compile(r"\.(gz|bz2|xz|zst|Z)$")
_SOLIB_RE = re.compile(r"^(?P<stem>lib.+?\.so)\.(?P<major>\d+)(?:\.[\d.]+)?$")
_LOCALE_RE = re.compile(r"^/usr/share/locale/[^/]+/LC_MESSAGES/(?P<domain>[^/]+)\.mo$")
_HELP_RE = re.compile(r"^/usr/share/help/[^/]+/(?P<domain>[^/]+)/")
_ICON_RE = re.compile(r"^(/usr/share/icons/[^/]+/)(?P<size>[^/]+)(/.+)$")


@dataclass
class Harvest:
    main: list[str] = field(default_factory=list)
    devel: list[str] = field(default_factory=list)
    lang_domains: list[str] = field(default_factory=list)
    gnome_help: list[str] = field(default_factory=list)       # domains with help
    install_extra: list[str] = field(default_factory=list)   # appended to %install
    notes: list[str] = field(default_factory=list)
    buildrequires: list[str] = field(default_factory=list)
    check_lines: list[str] = field(default_factory=list)     # appended to %check
    scriptlets: dict[str, list[str]] = field(default_factory=dict)  # %post etc.
    # Header-only library: everything goes to -devel (Provides: %{name}-static),
    # no base package; -devel can be noarch when nothing lands in %{_libdir}.
    header_only: bool = False
    devel_noarch: bool = False
    # Packages owning directories the files go into: {"main"|"devel": [names]}.
    requires: dict[str, list[str]] = field(default_factory=dict)
    moved_docs: list[str] = field(default_factory=list)   # main -> devel (header-only)


# Debug files go to the automatic -debuginfo/-debugsource packages.
DEBUG_DIRS = ("/usr/lib/debug/", "/usr/src/debug/")

Owners = dict[str, set[str]]     # directory -> owning packages (empty: no owner)


@dataclass
class Listed:
    """What the spec's %files sections already package, as expanded paths
    (globs kept). `dirs_only` entries are `%dir` lines: they cover the
    directory itself, not what's in it."""
    entries: list[str] = field(default_factory=list)
    dirs_only: set[str] = field(default_factory=set)

    def covers(self, path: str) -> bool:
        """Whether rpm already packages `path` (directly or as part of a tree)."""
        if any(fnmatch.fnmatchcase(path, e) for e in self.entries):
            return True
        return any(fnmatch.fnmatchcase(str(parent), e)
                   for parent in PurePosixPath(path).parents
                   for e in self.entries if e not in self.dirs_only)

    def inside(self, d: str) -> bool:
        """Whether some entry is d itself or lies below it: then d can't be
        owned wholesale (`d/`) without listing those files twice."""
        return any(e == d or e.startswith(d + "/") for e in self.entries)


def ancestor_dirs(paths: list[str], dirs: list[str] = ()) -> list[str]:
    """Every parent directory of the paths (and the `dirs` themselves),
    below /, sorted."""
    out: set[str] = set(dirs)
    for p in [*paths, *dirs]:
        for parent in PurePosixPath(p).parents:
            if str(parent) != "/":
                out.add(str(parent))
    return sorted(out)


def _foreign(owners: set[str], name: str) -> set[str]:
    """Owners other than this package itself (it may already be in Fedora)."""
    return {o for o in owners if o != name and not o.startswith(name + "-")}


def owned_elsewhere(d: str, owners: Owners, name: str) -> bool:
    """Whether another package owns directory d. Directories the lookup didn't
    cover count as owned, to stay on the safe side."""
    return d not in owners or bool(_foreign(owners[d], name))


def _top_unowned(path: str, owners: Owners, name: str, is_dir: bool = False) -> str | None:
    """The shallowest ancestor directory (or the path itself, for a directory)
    that nothing (else) owns, if any. Directories missing from `owners` count
    as owned, to stay on the safe side."""
    candidates = [*reversed(PurePosixPath(path).parents)]
    if is_dir:
        candidates.append(PurePosixPath(path))
    for parent in candidates:
        d = str(parent)
        if d != "/" and d in owners and not _foreign(owners[d], name):
            return d
    return None


def _pick_owner(d: str, owners: set[str]) -> str | None:
    """The package to Require for a directory owned elsewhere, if clear."""
    if len(owners) == 1:
        return next(iter(owners))
    fs = sorted((o for o in owners if o.endswith("-filesystem")), key=len)
    if fs:
        return fs[0]
    # e.g. /usr/share/icons/hicolor/48x48/apps -> hicolor-icon-theme
    parts = [x.lower() for x in PurePosixPath(d).parts[2:]]
    named = sorted((o for o in owners if any(o.lower() == x or o.lower().startswith(x + "-")
                                             for x in parts if len(x) > 2)), key=len)
    return named[0] if named else None


def macroize(path: str, name: str | None = None) -> str:
    out = path
    for prefix, macro in PATH_MACROS:
        if path == prefix or path.startswith(prefix + "/"):
            out = macro + path[len(prefix):]
            break
    if name:
        out = out.replace(f"%{{_docdir}}/{name}", "%{_pkgdocdir}", 1)
        parts = out.split("/")
        for i, part in enumerate(parts):
            if i == 0 or part.startswith("%"):
                continue
            if part == name:
                parts[i] = "%{name}"
            elif i == len(parts) - 1 and re.match(rf"^{re.escape(name)}[.-]", part):
                parts[i] = "%{name}" + part[len(name):]
        out = "/".join(parts)
    return out


def _is_devel(path: str, solib_stems: set[str]) -> bool:
    p = PurePosixPath(path)
    if path.startswith("/usr/include/"):
        return True
    if p.suffix == ".pc" and p.parent.name == "pkgconfig":
        return True
    if re.match(r"^/usr/(lib64/|lib/|share/|)cmake/", path):
        return True
    # CMake package files in the other places find_package() searches, e.g.
    # /usr/share/<name>/cmake/<Name>Config.cmake.
    if re.match(r"^/usr/(lib64|lib|share)/[^/]+/cmake/[^/]+\.cmake$", path):
        return True
    if path.startswith(("/usr/share/aclocal/", "/usr/share/gir-1.0/",
                        "/usr/share/vala/vapi/")):
        return True
    if re.match(r"^/usr/share/man/man3/", path):
        return True
    # Unversioned .so symlink in libdir, but only when the package also installs
    # versioned libraries there (otherwise it is a plugin or private library and
    # belongs in main). The symlink's target can have a different stem
    # (libyaml.so -> libyaml-0.so.2), so any versioned library counts.
    if p.parent == PurePosixPath("/usr/lib64") and p.suffix == ".so":
        return bool(solib_stems)
    return False


def _owning_dir(path: str, name: str) -> str | None:
    """The package-specific directory that should be owned wholesale, if any."""
    lname = name.lower()
    stripped = lname.removeprefix("lib")
    for parent in sorted(COLLAPSIBLE_PARENTS, key=len, reverse=True):
        if not path.startswith(parent + "/"):
            continue
        rest = path[len(parent) + 1:]
        if "/" not in rest:
            return None        # a file directly in the parent
        first = rest.split("/", 1)[0]
        candidate = f"{parent}/{first}"
        if candidate in SHARED_DIRS:
            return None
        f = first.lower()
        if f == lname or f.startswith((lname + "-", lname + ".", lname + "_")) \
                or (stripped and (f == stripped or f.startswith(stripped + "-"))):
            return candidate
        return None
    return None


# Conventional %files order: headers (for -devel), executables, libraries,
# data, config, docs.
_FILES_ORDER = [
    "%{_includedir}", "%{_bindir}", "%{_sbindir}", "%{_libexecdir}", "%{_libdir}",
    "%{_prefix}/lib", "%{_unitdir}", "%{_userunitdir}", "%{_presetdir}",
    "%{_sysusersdir}", "%{_tmpfilesdir}", "%{_udevrulesdir}", "%{_modulesloaddir}",
    "%{_datadir}", "%{_metainfodir}", "%{bash_completions_dir}",
    "%{zsh_completions_dir}", "%{fish_completions_dir}", "%{_sysconfdir}",
    "%{_sharedstatedir}", "%{_localstatedir}", "%{_rundir}", "%{_pkgdocdir}",
    "%{_docdir}", "%{_mandir}", "%{_infodir}",
]


def _sort_key(entry: str) -> tuple:
    bare = entry.split()[-1]
    best = None
    for i, macro in enumerate(_FILES_ORDER):
        # Longest matching macro wins (e.g. %{_libdir} vs %{_prefix}/lib).
        if bare.startswith(macro) and (best is None or len(macro) > len(_FILES_ORDER[best])):
            best = i
    return (best if best is not None else len(_FILES_ORDER), bare)


def harvest(paths: list[str], name: str, owners: Owners | None = None,
            listed: Listed | None = None, empty_dirs: list[str] = ()) -> Harvest:
    """%files entries for installed-but-unpackaged paths.

    With `owners` (directory -> owning packages, from the repositories), the
    package owns exactly the directories nothing else owns, and Requires the
    owners of the others. Without it, a name-based heuristic decides which
    directories to own (COLLAPSIBLE_PARENTS).

    `listed` is what the spec already packages: a directory with entries in it
    is not owned wholesale again. `empty_dirs` are empty directories in the
    buildroot (rpm doesn't report them as unpackaged) that the spec doesn't
    package yet and no other package owns (see `owned_elsewhere`).
    """
    h = Harvest()
    remaining: list[str] = []
    listed = listed or Listed()
    empties = set(empty_dirs)

    for path in paths:
        # Debug files are reported as unpackaged until their binary is listed;
        # after that they go to the automatic -debuginfo/-debugsource packages.
        if path.startswith(DEBUG_DIRS):
            continue
        if path.endswith(".la"):
            line = "find %{buildroot} -name '*.la' -delete"
            if line not in h.install_extra:
                h.install_extra.append(line)
            continue
        if path.endswith(".a") and path.startswith("/usr/lib"):
            h.install_extra.append(f"rm {macroize(path).replace('%{_', '%{buildroot}%{_', 1)}")
            h.notes.append(f"removed static library {path} (Fedora discourages static "
                           "libraries; add a -static subpackage if it is needed)")
            continue
        if (m := re.match(r"^/usr/share/licenses/([^/]+)/", path)):
            # %license already installs license files there.
            line = f"rm -r %{{buildroot}}%{{_defaultlicensedir}}/{m[1]}"
            if line not in h.install_extra:
                h.install_extra.append(line)
                h.notes.append(f"upstream installs license files in {m[0]}; removed in "
                               "%install, since %license handles them")
            continue
        if path == "/usr/share/info/dir":
            h.install_extra.append("rm -f %{buildroot}%{_infodir}/dir")
            continue
        if (m := _LOCALE_RE.match(path)):
            if m["domain"] not in h.lang_domains:
                h.lang_domains.append(m["domain"])
            continue
        if (m := _HELP_RE.match(path)):
            # GNOME help is language-specific too: %find_lang --with-gnome.
            if m["domain"] not in h.lang_domains:
                h.lang_domains.append(m["domain"])
            if m["domain"] not in h.gnome_help:
                h.gnome_help.append(m["domain"])
            continue
        if re.match(r"^/usr/lib/[^/]+\.so(\.|$)", path):
            h.notes.append(f"{path} is installed in /usr/lib; on x86_64 libraries belong in "
                           "%{_libdir} (/usr/lib64) — the build system ignores libdir")
        if path.startswith(("/etc/systemd/system/", "/etc/systemd/user/")):
            h.notes.append(f"{path}: packaged systemd units belong in %{{_unitdir}} / "
                           "%{_userunitdir}; /etc/systemd is for local admin overrides")
        if path.startswith("/usr/sbin/"):
            h.notes.append(f"{path} is installed in /usr/sbin; on Rawhide %{{_sbindir}} is "
                           "/usr/bin — pass the correct sbindir to the build system")
        remaining.append(path)

    solib_stems = {m["stem"] for p in remaining
                   if (m := _SOLIB_RE.match(PurePosixPath(p).name))
                   and p.startswith("/usr/lib64/")}

    main_entries: dict[str, None] = {}
    devel_entries: dict[str, None] = {}
    icon_groups: dict[tuple[str, str], set[str]] = defaultdict(set)

    def target_of(path: str) -> dict[str, None]:
        return devel_entries if _is_devel(path, solib_stems) else main_entries

    grouped: dict[str, list[str]] = defaultdict(list)
    for path in [*remaining, *sorted(empties)]:
        if owners is not None:
            top = _top_unowned(path, owners, name, is_dir=path in empties)
        else:
            top = _owning_dir(path, name) or (path if path in empties else None)
        if top:
            grouped[top].append(path)
    tree = _Tree(name, target_of, main_entries, listed, empties)
    for top, files in grouped.items():
        tree.own(top, files)
    if owners is not None:
        _directory_requires(remaining + sorted(empties), owners, name, target_of,
                            main_entries, h)
    in_owned_tree = {p for files in grouped.values() for p in files}

    for path in remaining:
        if path in in_owned_tree:
            continue
        target = target_of(path)
        base = PurePosixPath(path).name
        if path.startswith(("/usr/share/man/", "/usr/share/info/")):
            target[macroize(_COMPRESS_RE.sub("", path), name) + "*"] = None
            continue
        if (m := _SOLIB_RE.match(base)) and path.startswith("/usr/lib64/"):
            target[f"%{{_libdir}}/{m['stem']}.{m['major']}{{,.*}}"] = None
            continue
        if (m := _ICON_RE.match(path)):
            icon_groups[(m[1], m[3])].add(m["size"])
            continue
        if path.startswith("/etc/"):
            target[f"%config(noreplace) {macroize(path, name)}"] = None
            continue
        target[macroize(path, name)] = None

    for (head, tail), sizes in icon_groups.items():
        size_part = "*" if len(sizes) > 1 else next(iter(sizes))
        main_entries[macroize(f"{head}{size_part}{tail}", name)] = None

    _integration(remaining, name, h)

    h.main = sorted(_collapse_man(list(main_entries)), key=_sort_key)
    h.devel = sorted(_collapse_man(list(devel_entries)), key=_sort_key)
    _classify_header_only(h)
    return h


@dataclass
class _Tree:
    """Owning unowned directories; see `own`."""
    name: str
    target_of: object
    main_entries: dict
    listed: Listed
    empties: set

    def own(self, top: str, files: list[str]) -> None:
        """Own an unowned directory and the files in it: wholesale (`dir/`) when
        they all go to one package and the spec lists nothing in it yet, else
        `%dir` and the same decision one level down."""
        targets = {id(self.target_of(f)): self.target_of(f) for f in files}
        mtop = macroize(top, self.name)
        if len(targets) == 1 and not self.listed.inside(top):
            target = next(iter(targets.values()))
            if top.startswith("/etc/"):
                target[f"%dir {mtop}"] = None
                if any(f not in self.empties for f in files):
                    target[f"%config(noreplace) {mtop}/*"] = None
            else:
                target[mtop + "/"] = None
            return
        if top not in self.listed.dirs_only:
            target = next(iter(targets.values())) if len(targets) == 1 else self.main_entries
            target[f"%dir {mtop}"] = None
        children: dict[str, list[str]] = defaultdict(list)
        for f in files:
            if f == top:
                continue        # the empty directory itself: the %dir above
            rel = PurePosixPath(f).relative_to(top)
            if len(rel.parts) == 1 and f not in self.empties:
                entry = macroize(f, self.name)
                self.target_of(f)[f"%config(noreplace) {entry}" if f.startswith("/etc/")
                                  else entry] = None
            else:
                children[f"{top}/{rel.parts[0]}"].append(f)
        for child, sub in children.items():
            self.own(child, sub)


def _directory_requires(paths: list[str], owners: Owners, name: str, target_of,
                        main_entries, h: Harvest) -> None:
    """Requires for the owners of directories the files go into (Fedora: a
    package must own its directories or require a package that does)."""
    wanted: dict[str, dict[str, None]] = {"main": {}, "devel": {}}
    unclear: dict[str, set[str]] = {}
    for path in paths:
        key = "main" if target_of(path) is main_entries else "devel"
        for parent in PurePosixPath(path).parents:
            d = str(parent)
            others = _foreign(owners.get(d, set()), name)
            if d == "/" or not others or "filesystem" in others:
                continue
            if (owner := _pick_owner(d, others)):
                wanted[key][owner] = None
            else:
                unclear[d] = others
    # -devel requires the base package, which already brings these in.
    wanted["devel"] = {o: None for o in wanted["devel"] if o not in wanted["main"]}
    h.requires = {k: sorted(v) for k, v in wanted.items() if v}
    for d, others in sorted(unclear.items()):
        shown = ", ".join(sorted(others)[:3]) + (", ..." if len(others) > 3 else "")
        h.notes.append(f"{d} is owned by {len(others)} packages ({shown}); Require one "
                       "of them, or co-own the directory with %dir")


def _classify_header_only(h: Harvest) -> None:
    """Headers (plus pkg-config/CMake files and docs) and nothing else.

    Fedora treats header-only libraries like static libraries: everything goes
    in -devel, which Provides %{name}-static, and the base package has no
    %files (https://docs.fedoraproject.org/en-US/packaging-guidelines/
    #_packaging_header_only_libraries).
    """
    docs = [e for e in h.main
            if e.startswith(("%{_pkgdocdir}", "%{_docdir}", "%{_defaultdocdir}"))]
    if len(docs) != len(h.main) or h.lang_domains or h.scriptlets:
        return
    if not any(e.startswith("%{_includedir}") for e in h.devel):
        return
    if any(".so" in e for e in h.devel):
        return
    h.header_only = True
    h.moved_docs = docs
    h.devel = sorted(h.devel + docs, key=_sort_key)
    h.main = []
    if h.requires:
        h.requires = {"devel": sorted(set(h.requires.get("main", []))
                                      | set(h.requires.get("devel", [])))}
    h.devel_noarch = not any(e.startswith("%{_libdir}") for e in h.devel)
    h.notes.append("header-only library: all files go to %{name}-devel, which provides "
                   "%{name}-static; there is no base package")
    if not h.devel_noarch:
        h.notes.append("-devel installs files in %{_libdir} (pkg-config/CMake files), so "
                       "it can't be noarch; if upstream allows it, install them under "
                       "%{_datadir} instead")


def undo_header_only(h: Harvest) -> None:
    """A later harvest round can look header-only (only new headers) for a
    package whose spec already ships a library; keep the normal layout."""
    if not h.header_only:
        return
    h.header_only = h.devel_noarch = False
    h.main = sorted(h.moved_docs, key=_sort_key)
    h.devel = [e for e in h.devel if e not in h.moved_docs]
    h.moved_docs = []
    h.notes = [n for n in h.notes if not n.startswith(("header-only library", "-devel installs"))]
    if "devel" in h.requires:
        h.requires = {"main": h.requires["devel"]}


_MAN_ENTRY_RE = re.compile(r"^%\{_mandir\}/man(\w+)/(.+)\.\1\*$")


def _collapse_man(entries: list[str], threshold: int = 4) -> list[str]:
    """Many man pages in one section sharing the package prefix -> one glob."""
    by_section: dict[str, list[str]] = defaultdict(list)
    for e in entries:
        if (m := _MAN_ENTRY_RE.match(e)):
            by_section[m[1]].append(e)
    out = list(entries)
    for section, group in by_section.items():
        if len(group) < threshold:
            continue
        stems = [_MAN_ENTRY_RE.match(e)[2] for e in group]
        prefix = os.path.commonprefix(stems)
        if prefix.startswith("%{name}") or len(prefix) >= 3:
            out = [e for e in out if e not in group]
            out.append(f"%{{_mandir}}/man{section}/{prefix}*.{section}*")
    return out


_UNIT_RE = re.compile(r"^/usr/lib/systemd/(system|user)/([^/]+\.(service|socket|timer|path|"
                      r"mount|automount|target))$")


def _unit_name(base: str, name: str) -> str:
    return re.sub(rf"^{re.escape(name)}(?=[@.-])", "%{name}", base)


def _integration(paths: list[str], name: str, h: Harvest) -> None:
    """Scriptlets and %check validation for systemd units, desktop files, metainfo."""
    system, user = [], []
    for p in paths:
        if (m := _UNIT_RE.match(p)):
            (system if m[1] == "system" else user).append(_unit_name(m[2], name))
    if system or user:
        h.buildrequires.append("systemd-rpm-macros")
    post, preun, postun = [], [], []
    if system:
        units = " ".join(system)
        post.append(f"%systemd_post {units}")
        preun.append(f"%systemd_preun {units}")
        postun.append(f"%systemd_postun_with_restart {units}")
    if user:
        units = " ".join(user)
        post.append(f"%systemd_user_post {units}")
        preun.append(f"%systemd_user_preun {units}")
        postun.append(f"%systemd_user_postun_with_restart {units}")
    for section, lines in (("post", post), ("preun", preun), ("postun", postun)):
        if lines:
            h.scriptlets[section] = lines

    desktop = [p for p in paths if re.match(r"^/usr/share/applications/[^/]+\.desktop$", p)]
    if desktop:
        h.buildrequires.append("desktop-file-utils")
        h.check_lines += [f"desktop-file-validate %{{buildroot}}{macroize(p, name)}"
                          for p in desktop]
    metainfo = [p for p in paths if re.match(r"^/usr/share/(metainfo|appdata)/[^/]+\.xml$", p)]
    if metainfo:
        h.buildrequires.append("libappstream-glib")
        h.check_lines += [f"appstream-util validate-relax --nonet "
                          f"%{{buildroot}}{macroize(p, name)}" for p in metainfo]
