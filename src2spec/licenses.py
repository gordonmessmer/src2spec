"""Validate SPDX expressions against fedora-license-data."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA_PATHS = [
    Path("/usr/share/fedora-license-data/licenses/fedora-licenses.json"),
]

_TOKEN_RE = re.compile(r"\(|\)|[A-Za-z0-9.+:-]+")
_OPERATORS = {"AND", "OR", "WITH"}


@dataclass
class LicenseDB:
    status: dict[str, set[str]]          # expression -> statuses
    legacy: dict[str, str]               # legacy abbreviation/name -> SPDX
    lower: dict[str, str]                # lowercase expression -> expression

    @classmethod
    def load(cls, path: Path) -> LicenseDB:
        data = json.loads(path.read_text())
        status, legacy, lower = {}, {}, {}
        for entry in data.values():
            lic = entry.get("license") or {}
            expr = lic.get("expression")
            if not expr:
                continue
            status.setdefault(expr, set()).update(lic.get("status") or [])
            lower[expr.lower()] = expr
            fed = entry.get("fedora") or {}
            for key in ("legacy-abbreviation", "legacy-name"):
                for old in fed.get(key) or []:
                    # Only map legacy names that identify one SPDX expression.
                    if old in legacy and legacy[old] != expr:
                        legacy[old] = ""
                    else:
                        legacy.setdefault(old, expr)
        return cls(status=status, legacy={k: v for k, v in legacy.items() if v},
                   lower=lower)


@lru_cache(maxsize=1)
def default_db() -> LicenseDB | None:
    for p in DATA_PATHS:
        if p.is_file():
            return LicenseDB.load(p)
    return None


@dataclass
class LicenseProblem:
    message: str
    severity: str  # "error" | "warning"


def _terms(expr: str) -> tuple[list[str], list[LicenseProblem]]:
    """Split an SPDX expression into terms ("ID" or "ID WITH EXC")."""
    tokens = _TOKEN_RE.findall(expr)
    problems = []
    leftover = _TOKEN_RE.sub("", expr).strip()
    if leftover:
        problems.append(LicenseProblem(
            f"unexpected characters {leftover!r} in license expression", "error"))
    terms, i, depth = [], 0, 0
    expect_term = True
    while i < len(tokens):
        t = tokens[i]
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
            if depth < 0:
                problems.append(LicenseProblem("unbalanced parentheses", "error"))
                depth = 0
        elif t.upper() in _OPERATORS and t not in _OPERATORS:
            problems.append(LicenseProblem(
                f"SPDX operators must be upper case: use {t.upper()!r}, not {t!r}",
                "error"))
            expect_term = True
        elif t in ("AND", "OR"):
            expect_term = True
        elif t == "WITH":
            if terms and i + 1 < len(tokens):
                terms[-1] = f"{terms[-1]} WITH {tokens[i + 1]}"
                i += 1
        else:
            if not expect_term:
                problems.append(LicenseProblem(
                    f"missing AND/OR before {t!r}", "error"))
            terms.append(t)
            expect_term = False
        i += 1
    if depth:
        problems.append(LicenseProblem("unbalanced parentheses", "error"))
    return terms, problems


def check(expr: str, db: LicenseDB | None = None) -> list[LicenseProblem]:
    """Return problems with an SPDX expression for a Fedora package."""
    db = db or default_db()
    if db is None:
        return []
    if expr in db.legacy and expr not in db.status:
        return [LicenseProblem(f"{expr!r} is a legacy Fedora abbreviation; use the "
                               f"SPDX identifier {db.legacy[expr]!r}", "error")]
    terms, problems = _terms(expr)
    for term in terms:
        base = term.split(" WITH ")[0]
        statuses = db.status.get(term) or db.status.get(base)
        if statuses is None:
            hint = suggest(base, db)
            msg = f"{term!r} is not a known license identifier"
            if hint:
                msg += f" (did you mean {hint!r}?)"
            problems.append(LicenseProblem(msg, "error"))
            continue
        if " WITH " in term and term not in db.status:
            problems.append(LicenseProblem(
                f"exception in {term!r} is not in fedora-license-data", "warning"))
        if statuses == {"not-allowed"}:
            problems.append(LicenseProblem(
                f"{term!r} is not allowed in Fedora", "error"))
        elif "allowed" not in statuses:
            kinds = ", ".join(sorted(s.removeprefix("allowed-") for s in statuses
                                     if s.startswith("allowed-")))
            problems.append(LicenseProblem(
                f"{term!r} is only allowed for {kinds}", "warning"))
    return problems


def suggest(term: str, db: LicenseDB | None = None) -> str | None:
    db = db or default_db()
    if db is None:
        return None
    if term in db.legacy:
        return db.legacy[term]
    if term.lower() in db.lower:
        return db.lower[term.lower()]
    # Bare GPL-2.0 / LGPL-2.1 style ids are deprecated in SPDX.
    for suffix in ("-only", "-or-later"):
        if (term + suffix) in db.status:
            return term + suffix
    if term.endswith("+") and (term[:-1] + "-or-later") in db.status:
        return term[:-1] + "-or-later"
    return None


def first_error(expr: str) -> str | None:
    """Prompt validator: the first blocking problem, or None."""
    for p in check(expr):
        if p.severity == "error":
            return p.message
    return None


def license_validate(expr: str, run=subprocess.run) -> bool | None:
    """Ask license-validate (what fedora-review uses); None if it isn't installed."""
    if run is subprocess.run and shutil.which("license-validate") is None:
        return None
    try:
        proc = run(["license-validate", expr], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.returncode == 0
