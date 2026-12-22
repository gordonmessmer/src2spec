"""Plain Makefile detector (no configure step)."""

from __future__ import annotations

import re
from pathlib import Path

from . import Detection, Detector
from .common import TOOLCHAIN_BR, languages_from_sources, read

# Makefile variable -> Fedora macro, passed on the make command line.
DIR_VARIABLES = {
    "PREFIX": "%{_prefix}", "prefix": "%{_prefix}",
    "BINDIR": "%{_bindir}", "bindir": "%{_bindir}",
    "SBINDIR": "%{_sbindir}", "sbindir": "%{_sbindir}",
    "LIBDIR": "%{_libdir}", "libdir": "%{_libdir}",
    "LIBEXECDIR": "%{_libexecdir}", "libexecdir": "%{_libexecdir}",
    "INCLUDEDIR": "%{_includedir}", "includedir": "%{_includedir}",
    "DATADIR": "%{_datadir}", "datadir": "%{_datadir}",
    "MANDIR": "%{_mandir}", "mandir": "%{_mandir}",
    "SYSCONFDIR": "%{_sysconfdir}", "sysconfdir": "%{_sysconfdir}",
    "SYSTEMDUNITDIR": "%{_unitdir}", "SYSTEMD_UNIT_DIR": "%{_unitdir}",
    "UNITDIR": "%{_unitdir}", "systemdunitdir": "%{_unitdir}",
    "systemdsystemunitdir": "%{_unitdir}", "SYSTEMDUSERUNITDIR": "%{_userunitdir}",
    "systemduserunitdir": "%{_userunitdir}",
}


class MakeDetector(Detector):
    name = "make"

    def detect(self, tree: Path) -> Detection | None:
        mk = next((tree / n for n in ("GNUmakefile", "Makefile", "makefile")
                   if (tree / n).is_file()), None)
        if mk is None:
            return None
        text = read(mk)
        # Include other top-level makefile fragments (config.mk, *.mk).
        for frag in sorted(tree.glob("*.mk")):
            text += "\n" + read(frag)
        det = Detection(name="make", score=40, reason=f"{mk.name} without a configure step")

        defined = set(re.findall(r"(?m)^\s*(?:export\s+)?([A-Za-z_]+)\s*[:?+!]?=", text))
        # PREFIX first, then the more specific directories it doesn't cover.
        args = []
        for var, macro in DIR_VARIABLES.items():
            if var in defined and not any(a.startswith(f"{var}=") for a in args):
                # Skip the lowercase twin if the uppercase variable is used.
                if var.islower() and var.upper() in defined:
                    continue
                args.append(f"{var}={macro}")
        # Versions computed with `git describe` fail in a tarball build.
        if re.search(r"(?m)^\s*VERSION\s*[:?]?=.*\bgit\b.*\bdescribe\b", text):
            args.insert(0, "VERSION=%{version}")
        det.extra["make_vars"] = args
        det.extra["destdir"] = bool(re.search(r"\$[({]DESTDIR[)}]", text))
        targets = set(re.findall(r"(?m)^([A-Za-z0-9_.-]+)\s*:(?!=)", text))
        det.extra["install_target"] = "install" in targets
        test_target = next((t for t in ("check", "test", "tests") if t in targets), None)
        det.extra["test_target"] = test_target
        det.has_tests = test_target is not None

        if not det.extra["install_target"]:
            det.notes.append("Makefile has no install target: %install needs manual "
                             "install commands")
        elif not det.extra["destdir"]:
            det.notes.append("install target does not use $(DESTDIR): files would be "
                             "installed outside the buildroot; patch the Makefile")
        if re.search(r"(?m)^\s*CFLAGS\s*:?=", text):
            det.notes.append("Makefile assigns CFLAGS with '=', which overrides Fedora's "
                             "build flags from the environment; consider patching it "
                             "to use '+=' or '?='")

        langs = languages_from_sources(tree)
        det.buildrequires = ["make"] + [TOOLCHAIN_BR[lang] for lang in langs]
        # %{_unitdir}/%{_userunitdir} are defined by systemd-rpm-macros.
        if any("unitdir}" in a for a in args):
            det.buildrequires.append("systemd-rpm-macros")
        det.arch_independent = not langs
        return det
