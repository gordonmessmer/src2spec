import os

from src2spec.detect.buildsys import detect_build_systems
from src2spec.spec.render import render

from test_buildsys import _ctx


def _exe(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.chmod(path, 0o755)


def test_scripts_project(tmp_path):
    t = tmp_path / "tool-1.0"
    _exe(t / "tool", "#!/bin/bash\necho hi\n")
    _exe(t / "bin" / "tool-sync", "#!/usr/bin/env python3\nprint()\n")
    _exe(t / "install.sh", "#!/bin/sh\ncp tool /usr/local/bin\n")
    (t / "README.md").write_text("tool\n")
    (t / "tool.1").write_text(".TH TOOL 1\n")
    (t / "completions").mkdir()
    (t / "completions" / "tool.bash").write_text("complete -F _tool tool\n")
    (t / "completions" / "_tool").write_text("#compdef tool\n")
    (t / "completions" / "tool.fish").write_text("complete -c tool\n")
    (t / "test").mkdir()
    (t / "test" / "basic.bats").write_text("@test 'x' { true; }\n")
    [det] = detect_build_systems(t)
    assert det.name == "scripts" and det.arch_independent and det.has_tests
    assert det.extra["scripts"] == ["tool", "bin/tool-sync"]
    assert det.extra["python_scripts"] == ["bin/tool-sync"]
    assert det.buildrequires == ["python3-devel", "bats"]
    spec = render(_ctx(det))
    assert "BuildArch:      noarch" in spec
    assert "%install\ninstall -Dpm 0755 -t %{buildroot}%{_bindir} tool bin/tool-sync\n" in spec
    assert "install -Dpm 0644 -t %{buildroot}%{_mandir}/man1 tool.1\n" in spec
    assert "install -Dpm 0644 completions/tool.bash %{buildroot}%{bash_completions_dir}/tool\n" in spec
    assert "install -Dpm 0644 completions/_tool %{buildroot}%{zsh_completions_dir}/_tool\n" in spec
    assert "install -Dpm 0644 completions/tool.fish %{buildroot}%{fish_completions_dir}/tool.fish\n" in spec
    assert "%py3_shebang_fix %{buildroot}%{_bindir}/tool-sync\n" in spec
    assert "%check\nbats test\n" in spec


def test_scripts_not_used_with_a_build_system(tmp_path):
    t = tmp_path / "x"
    _exe(t / "helper", "#!/bin/sh\n")
    (t / "meson.build").write_text("project('x', 'c')\n")
    assert [d.name for d in detect_build_systems(t)] == ["meson"]


def test_no_scripts(tmp_path):
    t = tmp_path / "x"
    t.mkdir()
    (t / "README").write_text("nothing\n")
    assert detect_build_systems(t) == []
