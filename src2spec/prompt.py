"""Interactive confirmation of facts.

Facts at or above the auto-accept threshold are shown but not asked about,
unless review_all is set. USER facts are never asked about.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .state import Confidence, Facts

Validator = Callable[[str], str | None]   # returns an error message or None


class PromptError(Exception):
    pass


@dataclass
class Prompter:
    interactive: bool = True
    review_all: bool = False
    threshold: Confidence = Confidence.MEDIUM

    def say(self, msg: str = "") -> None:
        print(msg, file=sys.stderr)

    def confirm_fact(self, facts: Facts, key: str, label: str, *,
                     required: bool = True, multiline: bool = False,
                     validate: Validator | None = None,
                     choices: list[str] | None = None) -> str | None:
        fact = facts.get(key)
        needs_prompt = (fact is None or self.review_all
                        or fact.confidence < self.threshold)
        if fact is not None and fact.confidence == Confidence.USER:
            needs_prompt = False

        if not needs_prompt:
            self.say(f"  {label}: {_oneline(fact.value)}  [{fact.source}]")
            return fact.value

        if not self.interactive:
            if fact is not None:
                self.say(f"  {label}: {_oneline(fact.value)}  "
                         f"[{fact.source}; low confidence, accepted non-interactively]")
                return fact.value
            if required:
                raise PromptError(f"{label} could not be determined; pass it on the "
                                  "command line")
            return None

        current = fact.value if fact is not None else None
        if fact is not None:
            self.say(f"  {label} — detected from {fact.source} "
                     f"({fact.confidence.name.lower()} confidence)")
        if choices:
            self.say(f"    choices: {', '.join(choices)}")
        while True:
            if multiline:
                value = self._ask_multiline(label, current)
            else:
                value = self._ask_line(label, current)
            if not value:
                if required:
                    self.say("    a value is required")
                    continue
                return None
            if choices and value not in choices:
                self.say(f"    must be one of: {', '.join(choices)}")
                continue
            if validate and (err := validate(value)):
                self.say(f"    {err}")
                continue
            break
        if value != current or fact is None:
            facts.set_user(key, value)
        else:
            facts.set_user(key, value, source=f"{fact.source}, confirmed")
        return value

    def _ask_line(self, label: str, current: str | None) -> str:
        suffix = f" [{current}]" if current else ""
        try:
            answer = input(f"  {label}{suffix}: ").strip()
        except EOFError:
            raise PromptError("input closed") from None
        return answer or (current or "")

    def _ask_multiline(self, label: str, current: str | None) -> str:
        if current:
            self.say("    " + current.replace("\n", "\n    "))
        try:
            answer = input(f"  {label}: [Enter] accept, [e] edit in $EDITOR: ").strip()
        except EOFError:
            raise PromptError("input closed") from None
        if answer.lower() != "e" and current:
            return current
        return edit_text(current or "", label)

    def choose(self, question: str, options: list[tuple[str, str]], default: str) -> str:
        """Pick one of options [(key, label)]; non-interactive returns default."""
        if not self.interactive:
            return default
        self.say(question)
        for key, label in options:
            self.say(f"  [{key}] {label}" + ("  (default)" if key == default else ""))
        keys = {k for k, _ in options}
        while True:
            try:
                answer = input("Choice: ").strip().lower() or default
            except EOFError:
                return default
            if answer in keys:
                return answer

    def ask_text(self, label: str) -> str | None:
        """Free-text answer (None when non-interactive or empty)."""
        if not self.interactive:
            return None
        try:
            answer = input(f"{label}: ").strip()
        except EOFError:
            return None
        return answer or None

    def yes_no(self, question: str, default: bool = True) -> bool:
        if not self.interactive:
            return default
        hint = "[Y/n]" if default else "[y/N]"
        try:
            answer = input(f"{question} {hint} ").strip().lower()
        except EOFError:
            return default
        return default if not answer else answer.startswith("y")

    def offer(self, label: str, original: str, proposed: str, why: str,
              validate: Validator | None = None) -> str:
        """Propose a rewritten value; Enter accepts it, or type a replacement."""
        self.say(f"  {label}, {why}:\n    {original}\n  → {proposed}")
        if not self.interactive:
            return proposed
        while True:
            value = self._ask_line(f"{label} (Enter accepts)", proposed)
            if validate and (err := validate(value)):
                self.say(f"    {err}")
                continue
            return value

    def _accept_edit_reject(self, question: str, default: str, reject: bool = True) -> str:
        keys = "aer" if reject else "ae"
        labels = {"a": "accept", "e": "edit", "r": "reject"}
        hint = ", ".join(f"[{k}]{labels[k][1:]}" for k in keys)
        while True:
            try:
                answer = input(f"{question} {hint} [{default}] ").strip().lower() or default
            except EOFError:
                return default
            if answer[:1] in keys:
                return answer[:1]

    def review_list(self, question: str, items: list[str], *, ask: bool = True,
                    show: bool = True, default: str = "a",
                    allow_reject: bool = True) -> list[str] | None:
        """Propose a list: accept it, edit it in $EDITOR (one item per line), or
        reject it. Returns the accepted list, or None if rejected.

        Without a terminal (or with ask=False) the default decides: the list
        for "a", None for "r".
        """
        if show:
            for item in items:
                self.say(f"  {item}")
        if not ask or not self.interactive:
            return list(items) if default == "a" else None
        choice = self._accept_edit_reject(question, default, allow_reject)
        if choice == "r":
            return None
        if choice == "a":
            return list(items)
        edited = edit_text("\n".join(items), f"{question} One per line; delete lines "
                                             "to drop items, add lines to add them")
        return [ln.strip() for ln in edited.splitlines() if ln.strip()]

    def review_change(self, path: Path, before: str, question: str, *,
                      routine: bool = False) -> bool:
        """`path` already holds a proposed change from `before`: show the diff and
        accept it, edit the result in $EDITOR, or reject it (restoring `before`).
        Routine changes are applied with the diff shown, and only asked about
        with review_all. Returns True if the file differs from `before`."""
        after = path.read_text()
        if after == before:
            return False
        self.say("")
        self.say(unified_diff(before, after, path.name))
        if not self.interactive or (routine and not self.review_all):
            return True
        choice = self._accept_edit_reject(question, "a")
        if choice == "r":
            path.write_text(before)
            return False
        if choice == "e":
            path.write_text(edit_raw(after, suffix=path.suffix))
        return path.read_text() != before


def unified_diff(old: str, new: str, name: str) -> str:
    import difflib
    return "".join(difflib.unified_diff(old.splitlines(keepends=True),
                                        new.splitlines(keepends=True),
                                        f"a/{name}", f"b/{name}")).rstrip()


def _run_editor(path: str) -> None:
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
    subprocess.run([*shlex.split(editor), path], check=True)


def edit_raw(text: str, suffix: str = ".txt") -> str:
    """Edit text as-is (a spec file: '#' lines are kept)."""
    with tempfile.NamedTemporaryFile("w+", suffix=suffix, prefix="src2spec-",
                                     delete=False) as f:
        f.write(text)
        path = f.name
    try:
        _run_editor(path)
        with open(path) as f:
            return f.read()
    finally:
        os.unlink(path)


def edit_text(text: str, label: str) -> str:
    """Edit a value; '#' lines (including the instructions appended) are dropped."""
    with tempfile.NamedTemporaryFile("w+", suffix=".txt", prefix="src2spec-",
                                     delete=False) as f:
        f.write(text + "\n\n# " + label + ". Lines starting with '#' are ignored.\n")
        path = f.name
    try:
        _run_editor(path)
        with open(path) as f:
            lines = [ln for ln in f.read().splitlines() if not ln.startswith("#")]
    finally:
        os.unlink(path)
    return "\n".join(lines).strip()


def _oneline(value) -> str:
    s = ", ".join(value) if isinstance(value, list) else str(value)
    s = s.replace("\n", " ")
    return s if len(s) <= 70 else s[:67] + "..."
