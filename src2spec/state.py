"""Session state: discovered facts with provenance, persisted between runs."""

from __future__ import annotations

import enum
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

STATE_DIR = ".src2spec"
STATE_FILE = "state.json"


class Confidence(enum.IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    USER = 4  # supplied by the user (CLI or prompt); never overridden


@dataclass
class Fact:
    value: Any
    source: str
    confidence: Confidence

    def to_json(self) -> dict:
        return {"value": self.value, "source": self.source,
                "confidence": self.confidence.name}

    @classmethod
    def from_json(cls, d: dict) -> Fact:
        return cls(d["value"], d["source"], Confidence[d["confidence"]])


class Facts:
    """Mapping of fact name -> Fact. Higher-confidence proposals win."""

    def __init__(self) -> None:
        self._facts: dict[str, Fact] = {}

    def propose(self, key: str, value: Any, source: str,
                confidence: Confidence) -> bool:
        """Record a candidate value; keep it only if it beats the current one.

        On equal confidence the first proposal wins, so detectors should run
        in order of preference.
        """
        if value is None or value == "" or value == []:
            return False
        current = self._facts.get(key)
        if current is not None and current.confidence >= confidence:
            return False
        self._facts[key] = Fact(value, source, confidence)
        return True

    def replace(self, key: str, value: Any, source: str, confidence: Confidence) -> None:
        """Set a fact regardless of the current confidence (e.g. after a
        correction lowers it), except that a user's answer is never replaced."""
        current = self._facts.get(key)
        if current is not None and current.confidence == Confidence.USER:
            return
        self._facts[key] = Fact(value, source, confidence)

    def set_user(self, key: str, value: Any, source: str = "user") -> None:
        self._facts[key] = Fact(value, source, Confidence.USER)

    def get(self, key: str) -> Fact | None:
        return self._facts.get(key)

    def value(self, key: str, default: Any = None) -> Any:
        f = self._facts.get(key)
        return f.value if f is not None else default

    def __contains__(self, key: str) -> bool:
        return key in self._facts

    def __iter__(self) -> Iterator[str]:
        return iter(self._facts)

    def to_json(self) -> dict:
        return {k: f.to_json() for k, f in self._facts.items()}

    @classmethod
    def from_json(cls, d: dict) -> Facts:
        facts = cls()
        facts._facts = {k: Fact.from_json(v) for k, v in d.items()}
        return facts


@dataclass
class Session:
    outdir: Path
    facts: Facts = field(default_factory=Facts)
    # Non-fact working data (source layout, chosen tag, etc.).
    data: dict[str, Any] = field(default_factory=dict)
    stages_done: list[str] = field(default_factory=list)

    @property
    def state_dir(self) -> Path:
        return self.outdir / STATE_DIR

    @property
    def src_dir(self) -> Path:
        """Where untrusted upstream sources are extracted."""
        return self.state_dir / "src"

    @property
    def sources_dir(self) -> Path:
        """Where Source files referenced by the spec are kept (mock --sources)."""
        return self.outdir

    def mark_done(self, stage: str) -> None:
        if stage not in self.stages_done:
            self.stages_done.append(stage)
        self.save()

    def save(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "facts": self.facts.to_json(),
            "data": self.data,
            "stages_done": self.stages_done,
        }
        tmp = self.state_dir / (STATE_FILE + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        tmp.replace(self.state_dir / STATE_FILE)

    @classmethod
    def load(cls, outdir: Path) -> Session:
        payload = json.loads((outdir / STATE_DIR / STATE_FILE).read_text())
        return cls(outdir=outdir,
                   facts=Facts.from_json(payload["facts"]),
                   data=payload.get("data", {}),
                   stages_done=payload.get("stages_done", []))
