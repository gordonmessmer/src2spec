"""Gather package metadata from the source tree into session facts."""

from __future__ import annotations

import json
import re
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

from ..state import Confidence as C
from ..state import Facts
from .buildsys import Detection
from .license import detect_licenses, find_license_files, or_later_hint

H, M, L = C.HIGH, C.MEDIUM, C.LOW


def gather(tree: Path, facts: Facts, detections: list[Detection]) -> None:
    """Populate facts from every metadata source we understand."""
    _from_metainfo(tree, facts)
    for det in detections:
        md = det.metadata
        src = f"{det.name} project definition"
        facts.propose("name", md.get("name"), src, M)
        facts.propose("version", md.get("version"), src, H)
        facts.propose("license", md.get("license"), src, M)
        facts.propose("summary", md.get("summary"), src, M)
        facts.propose("url", md.get("url"), src, M)
    _from_pyproject(tree, facts)
    _from_cargo(tree, facts)
    _from_package_json(tree, facts)
    _licenses(tree, facts)
    _from_readme(tree, facts)


def _from_metainfo(tree: Path, facts: Facts) -> None:
    paths = sorted(tree.rglob("*.metainfo.xml*")) + sorted(tree.rglob("*.appdata.xml*"))
    for p in paths:
        if p.suffix not in {".xml", ".in"} or "test" in p.parts:
            continue
        try:
            root = ET.parse(p).getroot()
        except (ET.ParseError, OSError):
            continue
        rel = p.relative_to(tree)
        summary = root.findtext("summary")
        if summary:
            facts.propose("summary", summary.strip(), f"AppStream {rel}", H)
        desc = root.find("description")
        if desc is not None:
            paras = [" ".join("".join(e.itertext()).split()) for e in desc
                     if e.tag == "p"]
            if paras:
                facts.propose("description", "\n\n".join(paras), f"AppStream {rel}", M)
        url = root.find("url[@type='homepage']")
        if url is not None and url.text:
            facts.propose("url", url.text.strip(), f"AppStream {rel}", M)
        lic = root.findtext("project_license")
        if lic:
            facts.propose("license", lic.strip(), f"AppStream {rel}", M)
        return


def _from_pyproject(tree: Path, facts: Facts) -> None:
    p = tree / "pyproject.toml"
    if not p.is_file():
        return
    try:
        proj = tomllib.loads(p.read_text()).get("project", {})
    except (tomllib.TOMLDecodeError, OSError):
        return
    facts.propose("name", proj.get("name"), "pyproject.toml", M)
    if isinstance(proj.get("version"), str):
        facts.propose("version", proj["version"], "pyproject.toml", H)
    facts.propose("summary", proj.get("description"), "pyproject.toml", M)
    lic = proj.get("license")
    if isinstance(lic, str):
        facts.propose("license", lic, "pyproject.toml", M)
    urls = proj.get("urls", {})
    for key in ("Homepage", "homepage", "Source", "Repository"):
        if key in urls:
            facts.propose("url", urls[key], "pyproject.toml", M)
            break


def _from_cargo(tree: Path, facts: Facts) -> None:
    p = tree / "Cargo.toml"
    if not p.is_file():
        return
    try:
        pkg = tomllib.loads(p.read_text()).get("package", {})
    except (tomllib.TOMLDecodeError, OSError):
        return
    facts.propose("name", pkg.get("name"), "Cargo.toml", M)
    if isinstance(pkg.get("version"), str):
        facts.propose("version", pkg["version"], "Cargo.toml", H)
    facts.propose("summary", pkg.get("description"), "Cargo.toml", M)
    if isinstance(pkg.get("license"), str):
        facts.propose("license", pkg["license"].replace("/", " OR "), "Cargo.toml", M)
    facts.propose("url", pkg.get("homepage") or pkg.get("repository"), "Cargo.toml", M)


def _from_package_json(tree: Path, facts: Facts) -> None:
    p = tree / "package.json"
    if not p.is_file():
        return
    try:
        pkg = json.loads(p.read_text())
    except (json.JSONDecodeError, OSError):
        return
    facts.propose("summary", pkg.get("description"), "package.json", M)
    if isinstance(pkg.get("license"), str):
        facts.propose("license", pkg["license"], "package.json", M)
    if isinstance(pkg.get("homepage"), str):
        facts.propose("url", pkg["homepage"], "package.json", M)


def _licenses(tree: Path, facts: Facts) -> None:
    files = find_license_files(tree)
    facts.propose("license_files", files, "top-level license files", H)
    matches = detect_licenses(tree)
    if not matches:
        return
    ids = []
    any_ambiguous = False
    for m in matches:
        spdx = m.spdx
        if m.ambiguous and or_later_hint(tree):
            spdx = spdx.replace("-only", "-or-later")
        any_ambiguous |= m.ambiguous
        if spdx not in ids:
            ids.append(spdx)
    expr = " AND ".join(ids)
    src = "license text in " + ", ".join(m.file for m in matches)
    declared = facts.get("license")
    if declared and declared.value == expr:
        # Declared metadata and license text agree.
        facts.propose("license", expr, f"{declared.source} + {src}", H)
    elif declared:
        facts.get("license").confidence = L
        facts.get("license").source += f" (license text suggests {expr})"
    else:
        facts.propose("license", expr, src, L if any_ambiguous else M)


def _from_readme(tree: Path, facts: Facts) -> None:
    readmes = sorted(p for p in tree.iterdir() if p.is_file()
                     and re.match(r"^readme(\.(md|rst|txt|markdown))?$", p.name, re.I))
    if not readmes:
        return
    p = readmes[0]
    facts.propose("readme", p.name, "top-level README", H)
    try:
        text = p.read_text(errors="replace")
    except OSError:
        return
    tagline = _heading_tagline(text)
    if tagline:
        facts.propose("summary", tagline, f"{p.name} title", L)
    para = _first_paragraph(text, facts.value("name"))
    if para:
        facts.propose("description", para, p.name, L)
        first_sentence = re.split(r"(?<=[.!?])\s", para, maxsplit=1)[0]
        facts.propose("summary", first_sentence, p.name, L)


def _first_paragraph(text: str, name: str | None = None) -> str | None:
    """First prose paragraph of a Markdown/RST README, skipping headings/badges.

    Prefers the first paragraph that mentions the project name, since
    build instructions often come before the actual description.
    """
    candidates = list(_prose_paragraphs(text))
    if name:
        key = name.lower().removeprefix("lib")
        # Best: "<Name> is ..."; next: any paragraph mentioning the project.
        for para in candidates:
            first = para.split(None, 1)[0].lower().strip(",:()") if para else ""
            if key and first.removeprefix("lib") == key:
                return para
        for para in candidates:
            if key and key in para.lower():
                return para
    return candidates[0] if candidates else None


def _prose_paragraphs(text: str):
    paras = re.split(r"\n\s*\n", text)
    for para in paras:
        lines = [ln for ln in para.strip().splitlines()
                 if not re.match(r"^\s*(#|=+$|-+$|\*+$|\[!\[|!\[|<|\.\.|```|\|)", ln)]
        if any(re.match(r"^(\s{4,}|\t|\$ |>>> |% )", ln) for ln in lines):
            continue   # code block or shell session
        if re.search(r"\b(released under|licen[cs]ed under|see the file|copyright)\b",
                     " ".join(lines), re.I):
            continue   # licensing boilerplate
        prose = " ".join(ln.strip() for ln in lines).strip()
        prose = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", prose)   # md links
        prose = re.sub(r"`([^`]+)`", r"\1", prose)                # code spans
        prose = re.sub(r"\*{1,2}([^*]+)\*{1,2}", r"\1", prose)     # *em*, **strong**
        prose = re.sub(r"(?<!\w)_{1,2}([^_]+)_{1,2}(?!\w)", r"\1", prose)  # _em_
        words = re.findall(r"[A-Za-z]{2,}", prose)
        if len(prose) >= 20 and len(words) >= 4 and not prose.endswith(":"):
            yield prose


def _heading_tagline(text: str) -> str | None:
    """'# LibYAML - A C library for parsing YAML' -> 'A C library for parsing YAML'"""
    for line in text.splitlines()[:15]:
        m = re.match(r"^\s*(?:#{1,2}\s*)?[\w.+-]+\s+[-–—:]\s+(.{10,})$", line.strip())
        if m and line.lstrip().startswith("#"):
            return m[1].strip()
    # Setext heading: "Title - tagline" followed by ==== underline
    lines = text.splitlines()
    for a, b in zip(lines[:15], lines[1:16]):
        if re.match(r"^=+$", b.strip()):
            m = re.match(r"^[\w.+-]+\s+[-–—:]\s+(.{10,})$", a.strip())
            if m:
                return m[1].strip()
    return None


def tidy_summary(summary: str, name: str | None = None) -> tuple[str, list[str]]:
    """Apply Fedora summary conventions; return (summary, warnings)."""
    warnings = []
    s = " ".join(summary.split()).rstrip(".")
    if name:
        # "foo is ...", "foo - ...", "foo: ...", "foo (Long Name) is ..."
        s = re.sub(rf"^{re.escape(name)}\b(\s*\([^)]{{0,60}}\))?\s*(\bis\b|-|–|:)\s*",
                   "", s, flags=re.I)
    s = re.sub(r"^(a|an|the)\s+", "", s, flags=re.I)
    # Don't capitalize a leading lowercase project name ("inih" stays "inih").
    first = s.split(" ", 1)[0] if s else ""
    if s and s[0].islower() and not (name and first.lower() == name.lower()):
        s = s[0].upper() + s[1:]
    if len(s) > 79:
        s = _shorten(s)
    if len(s) > 79:
        warnings.append(f"summary is {len(s)} characters; rpmlint's limit is 79")
    return s, warnings


def _shorten(s: str) -> str:
    """Cut an over-long summary at the first clause boundary that leaves 2+ words."""
    for sep in (": ", " - ", " – ", "; ", ", which ", " which ", " with ", " that ",
                ", "):
        head = s.split(sep, 1)[0].strip()
        if head != s and len(head.split()) >= 2 and len(head) <= 79:
            return head
    return s
