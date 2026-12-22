"""Build-system detector plugins.

Each detector inspects the source tree statically and returns a Detection
with a score; the highest-scoring detector wins (the user can override).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Detection:
    name: str                       # detector/template name, e.g. "meson"
    score: int                      # 0-100
    reason: str
    buildrequires: list[str] = field(default_factory=list)
    has_tests: bool = False
    arch_independent: bool = False
    # Metadata the build files declare: name/version/license/url...
    metadata: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    # Detector-specific template inputs (exposed to templates as `bs`).
    extra: dict = field(default_factory=dict)
    # Libraries/headers/programs to be mapped to packages by the resolver.
    wants: list = field(default_factory=list)


class Detector:
    name: str = ""

    def detect(self, tree: Path) -> Detection | None:  # pragma: no cover
        raise NotImplementedError


def all_detectors() -> list[Detector]:
    from .autotools import AutotoolsDetector
    from .cmake import CMakeDetector
    from .make import MakeDetector
    from .meson import MesonDetector
    from .python import PythonDetector
    from .qmake import QmakeDetector
    from .scripts import ScriptsDetector
    return [PythonDetector(), MesonDetector(), CMakeDetector(), AutotoolsDetector(),
            QmakeDetector(), MakeDetector(), ScriptsDetector()]


def detect_build_systems(tree: Path) -> list[Detection]:
    found = [d for det in all_detectors() if (d := det.detect(tree)) is not None]
    return sorted(found, key=lambda d: d.score, reverse=True)


def available_names() -> list[str]:
    return [d.name for d in all_detectors()]
