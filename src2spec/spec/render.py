"""First-pass spec generation from session facts."""

from __future__ import annotations

import datetime as _dt
import re
import subprocess
import textwrap
from dataclasses import dataclass, field

import jinja2

from ..detect.buildsys import available_names
from ..licscan import split_and, wrap_term


@dataclass
class SpecContext:
    name: str
    version: str
    summary: str
    license: str
    url: str
    source0: str
    description: str
    build_system: str
    buildrequires: list[str] = field(default_factory=list)
    license_files: list[str] = field(default_factory=list)
    doc_files: list[str] = field(default_factory=list)
    has_tests: bool = False
    noarch: bool = False
    globals: list[tuple[str, str]] = field(default_factory=list)
    setup_dir: str | None = None     # %autosetup -n argument, macroized
    tarbomb: bool = False            # archive has no top-level directory
    autospec: bool = True
    packager: str = ""
    changelog_date: str = ""
    bs: dict = field(default_factory=dict)   # detector-specific template inputs
    files_header: str = "%files"
    license_in_files: bool = True
    license_comment: list[str] = field(default_factory=list)   # lines above License:


def _env() -> jinja2.Environment:
    return jinja2.Environment(
        loader=jinja2.PackageLoader("src2spec.spec", "templates"),
        trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True,
        undefined=jinja2.StrictUndefined, autoescape=False)


def wrap_description(text: str, width: int = 79) -> str:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    out = []
    for p in paras:
        lines = p.splitlines()
        # Keep lists as-is (just wrap each item), reflow prose.
        if all(re.match(r"^\s*([-*•]|\d+\.)\s", ln) for ln in lines):
            out.append("\n".join(textwrap.fill(ln.strip(), width,
                                               subsequent_indent="  ")
                                 for ln in lines))
        else:
            out.append(_fill_prose(" ".join(p.split()), width))
    return "\n\n".join(out)


_TAG_LIKE = re.compile(r"^[A-Za-z][\w()-]*:")


def _fill_prose(text: str, width: int) -> str:
    """textwrap.fill, avoiding lines that start like a spec tag ("name: value"),
    which rpmlint reports as tag-in-description."""
    for w in range(width, width - 15, -1):
        filled = textwrap.fill(text, w)
        if not any(_TAG_LIKE.match(ln) for ln in filled.splitlines()[1:]):
            return filled
    return textwrap.fill(text, width)


TAG_INDENT = " " * 16


def license_tag_value(expr: str, width: int = 79) -> str:
    """The License: value; long AND lists become a multi-line %{shrink:...}."""
    terms = split_and(expr)
    if len(TAG_INDENT) + len(expr) <= width or len(terms) < 2:
        return expr
    body = " AND\n".join(TAG_INDENT + wrap_term(t) for t in terms)
    return "%{shrink:\n" + body + "\n" + TAG_INDENT + "}"


def _sort_buildrequires(brs: list[str]) -> list[str]:
    """Toolchain first, then the rest alphabetically (a common Fedora layout)."""
    toolchain = [b for b in brs if b in {"gcc", "gcc-c++", "gcc-gfortran", "make", "meson",
                                         "cmake", "ninja-build", "vala", "autoconf",
                                         "automake", "libtool", "python3-devel"}]
    rest = sorted((b for b in brs if b not in toolchain), key=str.lower)
    return list(dict.fromkeys(toolchain + rest))


def _normalize_blank_lines(text: str) -> str:
    # One blank line between sections, as rpmdev-newspec does.
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip("\n") + "\n"


def render(ctx: SpecContext) -> str:
    if ctx.build_system not in available_names():
        raise ValueError(f"no template for build system {ctx.build_system!r}")
    if not ctx.autospec and not ctx.changelog_date:
        ctx.changelog_date = _dt.date.today().strftime("%a %b %d %Y")
    setup_args = ""
    if ctx.tarbomb:
        setup_args = " -c"
    elif ctx.setup_dir and ctx.setup_dir != "%{name}-%{version}":
        setup_args = f" -n {ctx.setup_dir}"
    tmpl = _env().get_template(f"{ctx.build_system}.spec.j2")
    out = tmpl.render(
        **{k: v for k, v in vars(ctx).items()
           if k not in {"description", "buildrequires"}},
        description=wrap_description(ctx.description),
        buildrequires=_sort_buildrequires(ctx.buildrequires),
        setup_args=setup_args,
        license_value=license_tag_value(ctx.license),
    )
    return _normalize_blank_lines(out)


def default_packager() -> str:
    """Packager identity for a non-rpmautospec %changelog."""
    try:
        out = subprocess.run(["rpmdev-packager"], capture_output=True, text=True,
                             check=True).stdout.strip()
        if out:
            return out
    except (OSError, subprocess.CalledProcessError):
        pass
    parts = []
    for key in ("user.name", "user.email"):
        try:
            parts.append(subprocess.run(["git", "config", key], capture_output=True,
                                        text=True, check=True).stdout.strip())
        except (OSError, subprocess.CalledProcessError):
            parts.append("")
    name, email = parts
    if name and email:
        return f"{name} <{email}>"
    return name or "Packager <packager@example.com>"
