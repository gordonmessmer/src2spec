from pathlib import Path

import pytest

from src2spec import prompt
from src2spec.prompt import Prompter


def _answers(monkeypatch, *answers):
    it = iter(answers)
    monkeypatch.setattr("builtins.input", lambda *a: next(it))


def test_review_list_accept_reject_edit(monkeypatch):
    p = Prompter(interactive=True)
    _answers(monkeypatch, "", "r", "e")
    assert p.review_list("Add?", ["a", "b"]) == ["a", "b"]       # Enter = default accept
    assert p.review_list("Add?", ["a", "b"]) is None
    monkeypatch.setattr(prompt, "edit_text", lambda text, label: "b\n\n  c  \n")
    assert p.review_list("Add?", ["a", "b"]) == ["b", "c"]


def test_review_list_without_terminal_uses_default():
    p = Prompter(interactive=False)
    assert p.review_list("Add?", ["a"]) == ["a"]
    assert p.review_list("Filter?", ["word"], default="r") is None


def test_review_list_reask_on_unknown_answer(monkeypatch):
    p = Prompter(interactive=True)
    _answers(monkeypatch, "x", "r", "a")   # unknown, then reject (not offered here)
    assert p.review_list("BuildRequires", ["a"], allow_reject=False) == ["a"]


def _changed(tmp_path: Path) -> tuple[Path, str]:
    spec = tmp_path / "x.spec"
    before = "Name: x\n"
    spec.write_text("Name: x\nBuildRequires: gcc\n")
    return spec, before


def test_review_change_accept_reject_edit(tmp_path, monkeypatch, capsys):
    p = Prompter(interactive=True)
    spec, before = _changed(tmp_path)
    _answers(monkeypatch, "a")
    assert p.review_change(spec, before, "Apply?")
    assert "+BuildRequires: gcc" in capsys.readouterr().err   # the diff was shown

    spec, before = _changed(tmp_path)
    _answers(monkeypatch, "r")
    assert not p.review_change(spec, before, "Apply?")
    assert spec.read_text() == before

    spec, before = _changed(tmp_path)
    _answers(monkeypatch, "e")
    monkeypatch.setattr(prompt, "edit_raw",
                        lambda text, suffix: text.replace("gcc", "gcc-c++"))
    assert p.review_change(spec, before, "Apply?")
    assert spec.read_text() == "Name: x\nBuildRequires: gcc-c++\n"


def test_review_change_routine_only_asked_with_review_all(tmp_path, monkeypatch):
    spec, before = _changed(tmp_path)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("asked"))
    assert Prompter(interactive=True).review_change(spec, before, "Apply?", routine=True)
    _answers(monkeypatch, "r")
    assert not Prompter(interactive=True, review_all=True).review_change(
        spec, before, "Apply?", routine=True)
    assert spec.read_text() == before


def test_review_change_unchanged(tmp_path):
    spec = tmp_path / "x.spec"
    spec.write_text("same\n")
    assert not Prompter(interactive=True).review_change(spec, "same\n", "Apply?")


def test_offer(monkeypatch):
    assert Prompter(interactive=False).offer("Summary", "A tool.", "Tool", "tidied") == "Tool"
    p = Prompter(interactive=True)
    _answers(monkeypatch, "", "bad.", "Better tool")
    assert p.offer("Summary", "A tool.", "Tool", "tidied") == "Tool"
    no_dot = lambda v: "no period" if v.endswith(".") else None   # noqa: E731
    assert p.offer("Summary", "A tool.", "Tool", "tidied", validate=no_dot) == "Better tool"


def test_review_buildrequires_meson_options(monkeypatch):
    from src2spec.cli import _review_buildrequires
    from src2spec.detect.buildsys import Detection
    det = Detection(name="meson", score=90, reason="")
    det.extra["meson_args"] = ["-Dold=disabled", "-Dfoo=disabled", "-Dbar=disabled"]
    det.buildrequires = ["gcc"]
    monkeypatch.setattr(prompt, "edit_text", lambda text, label: "-Dbar=disabled\n")
    _answers(monkeypatch, "e")
    _review_buildrequires(det, Prompter(interactive=True), ["-Dold=disabled"])
    assert det.extra["meson_args"] == ["-Dold=disabled", "-Dbar=disabled"]
    assert det.buildrequires == ["gcc"]
