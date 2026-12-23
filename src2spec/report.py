"""Machine-readable summary of a run (`--report FILE`), for CI and scripts."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import __version__

# Exit codes. argparse uses 2 for usage errors.
EXIT_OK = 0          # finished: spec written (and built/reviewed if requested)
EXIT_FAILED = 1      # something went wrong; see the log
EXIT_STOPPED = 3     # stopped on purpose before writing a spec (handoff, existing
                     # package, user quit)

STATUS = {EXIT_OK: "success", EXIT_FAILED: "failed", EXIT_STOPPED: "stopped"}


@dataclass
class Report:
    command: str = ""
    outdir: str | None = None
    spec: str | None = None
    build: dict[str, Any] | None = None
    rpmlint: dict[str, Any] | None = None
    fedora_review: dict[str, Any] | None = None
    handoff: dict[str, Any] | None = None
    license_scan: dict[str, Any] | None = None
    fedora_status: list[str] = field(default_factory=list)
    stopped_reason: str | None = None

    def record_build(self, result, nocheck: bool) -> None:
        self.build = {
            "outcome": result.outcome.value,
            "nocheck": nocheck,
            "resultdir": str(result.resultdir),
            "srpm": str(result.srpm) if result.srpm else None,
            "rpms": [str(p) for p in result.rpms],
        }

    def to_json(self, exit_code: int) -> dict[str, Any]:
        d = asdict(self)
        return {"src2spec_version": __version__, "format_version": 1,
                "exit_code": exit_code, "status": STATUS.get(exit_code, "failed"), **d}

    def write(self, path: Path, exit_code: int) -> None:
        path.write_text(json.dumps(self.to_json(exit_code), indent=2) + "\n")
