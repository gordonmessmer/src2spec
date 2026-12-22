"""Turn upstream tags into Fedora versions."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Optional prefix (e.g. "v", "release-", "foo-"), then something starting with a digit.
_TAG_RE = re.compile(r"^(?P<prefix>.*?)(?P<raw>\d[0-9A-Za-z.+_~-]*)$")
_PRERELEASE_RE = re.compile(
    r"^(?P<base>\d+(?:\.\d+)*)[-_.]?(?P<pre>(?:alpha|beta|rc|pre|a|b)\.?\d*)$",
    re.IGNORECASE)
_PRERELEASE_WORDS = ("alpha", "beta", "rc", "pre", "dev")


@dataclass(frozen=True)
class TagVersion:
    tag: str        # the full upstream tag, e.g. "v1.2.0-rc1"
    prefix: str     # e.g. "v"
    raw: str        # upstream version string as in the tag, e.g. "1.2.0-rc1"
    version: str    # Fedora version, e.g. "1.2.0~rc1"

    @property
    def is_prerelease(self) -> bool:
        return "~" in self.version


def normalize_version(raw: str) -> str:
    """Convert an upstream version string into a valid Fedora Version.

    Pre-releases use '~' so they sort before the final release. Characters
    not allowed in Version ('-') become '.' or '~' as appropriate.
    """
    m = _PRERELEASE_RE.match(raw)
    if m:
        return f"{m['base']}~{m['pre'].replace('.', '')}"
    return raw.replace("-", ".").replace("_", ".")


def parse_tag(tag: str) -> TagVersion | None:
    m = _TAG_RE.match(tag)
    if not m:
        return None
    prefix, raw = m["prefix"], m["raw"]
    # Reject prefixes that themselves end in a digit-ish fragment, e.g.
    # "gtk4-1.0" is fine ("gtk4-" prefix) but a bare "4" tag prefix is not.
    if prefix and not re.search(r"[A-Za-z_-]$", prefix) and prefix != "v":
        return None
    return TagVersion(tag=tag, prefix=prefix, raw=raw, version=normalize_version(raw))


def _sort_key(v: str) -> tuple:
    """Approximate rpmvercmp: numeric segments compare numerically, '~' sorts low."""
    base, _, pre = v.partition("~")
    parts = tuple(int(p) if p.isdigit() else -1 for p in re.split(r"[.+^]", base))
    # A final release (no '~') sorts after any pre-release of the same base.
    return (parts, 0 if pre else 1, pre)


def pick_release(tags: list[str], name_hint: str | None = None) -> TagVersion | None:
    """Choose the most likely latest release tag.

    Prefers final releases over pre-releases. When tags use several prefixes
    (e.g. "v1.0" and "subproject-2.0"), prefers "", "v", or "<name>-".
    """
    parsed = [tv for t in tags if (tv := parse_tag(t)) is not None]
    if not parsed:
        return None
    good_prefixes = {"", "v", "V", "release-", "release_", "version-"}
    if name_hint:
        good_prefixes |= {f"{name_hint}-", f"{name_hint}_", f"{name_hint}-v"}
    preferred = [tv for tv in parsed if tv.prefix in good_prefixes] or parsed
    finals = [tv for tv in preferred if not tv.is_prerelease
              and not any(w in tv.raw.lower() for w in _PRERELEASE_WORDS)]
    candidates = finals or preferred
    return max(candidates, key=lambda tv: _sort_key(tv.version))
