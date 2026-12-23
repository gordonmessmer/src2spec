import tarfile

from src2spec.cli import main


def test_new_from_local_archive(meson_tree, tmp_path):
    arc = tmp_path / "hello-1.2.3.tar.gz"
    with tarfile.open(arc, "w:gz") as tf:
        tf.add(meson_tree, arcname="hello-1.2.3")
    out = tmp_path / "out"
    rc = main(["new", str(arc), "-o", str(out), "-y", "--no-build", "--no-resolve",
               "--summary", "Friendly greeter", "--url", "https://example.org/hello"])
    assert rc == 0
    spec = (out / "hello.spec").read_text()
    assert "Name:           hello\n" in spec
    assert "Version:        1.2.3\n" in spec
    assert "Release:        %autorelease\n" in spec
    assert "License:        MIT\n" in spec
    assert "BuildRequires:  meson\n" in spec
    assert "BuildRequires:  pkgconfig(glib-2.0)\n" in spec
    assert "%autosetup -p1\n" in spec
    assert "%meson\n%meson_build\n" in spec
    assert "%meson_install\n" in spec
    assert "%check\n%meson_test\n" in spec
    assert "%license LICENSE\n" in spec
    assert "%doc NEWS README.md\n" in spec
    assert spec.rstrip().endswith("%autochangelog")
    assert "BuildArch" not in spec
    assert "\n\n\n" not in spec
    assert (out / "hello-1.2.3.tar.gz").exists()
    assert (out / ".src2spec" / "state.json").exists()


def test_new_no_autospec(meson_tree, tmp_path):
    out = tmp_path / "out"
    rc = main(["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve", "--no-autospec",
               "--summary", "Friendly greeter", "--url", "https://example.org/hello"])
    assert rc == 0
    spec = (out / "hello.spec").read_text()
    assert "Release:        1%{?dist}\n" in spec
    assert "- Initial package" in spec
    assert (out / "hello-1.2.3.tar.gz").exists()


def test_refuses_existing_session(meson_tree, tmp_path):
    out = tmp_path / "out"
    args = ["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve", "--summary", "S",
            "--url", "https://e.org"]
    assert main(args) == 0
    assert main(args) == 1
    assert main(args + ["--force"]) == 0


def test_name_agreement():
    from src2spec.acquire import Acquired
    from src2spec.cli import _check_name_agreement
    from src2spec.state import Confidence, Facts

    def pick(declared, repo):
        facts = Facts()
        facts.propose("name", declared, "build files", Confidence.MEDIUM)
        acq = Acquired(kind="git", tree="", archive=None, project_url=None,
                       source0=None, setup_dir=None, name_hint=repo)
        _check_name_agreement(facts, acq)
        return facts.value("name"), facts.get("name").confidence

    assert pick("waybar", "Waybar") == ("waybar", Confidence.MEDIUM)
    assert pick("YAML_CPP", "yaml-cpp")[0] == "yaml-cpp"
    assert pick("yaml", "libyaml")[0] == "libyaml"
    assert pick("cJSON", "cJSON")[0] == "cJSON"
    assert pick("foo", "bar") == ("foo", Confidence.LOW)


def test_resume_unfinished_session(meson_tree, tmp_path):
    from src2spec.state import Session
    out = tmp_path / "out"
    args = ["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
            "--url", "https://e.org"]
    # No summary on the command line and -y: summary is detected, so this succeeds;
    # simulate an interruption after acquire/detect instead.
    assert main(args + ["--summary", "S"]) == 0
    s = Session.load(out)
    s.stages_done = ["acquire", "detect"]
    s.data.pop("spec")
    s.facts.set_user("summary", "Answer given before the interruption")
    s.save()
    (out / "hello.spec").unlink()
    assert main(args) == 0
    spec = (out / "hello.spec").read_text()
    assert "Summary:        Answer given before the interruption\n" in spec


def test_user_facts_not_replaced():
    from src2spec.state import Confidence, Facts
    f = Facts()
    f.set_user("name", "mine")
    f.replace("name", "other", "detector", Confidence.LOW)
    assert f.value("name") == "mine"


def test_competing_build_systems_are_asked(meson_tree, tmp_path, monkeypatch):
    (meson_tree / "CMakeLists.txt").write_text("project(hello C)\n")
    prompts = []
    answers = iter(["cmake"])
    def fake_input(prompt=""):
        prompts.append(prompt)
        return next(answers, "")
    monkeypatch.setattr("builtins.input", fake_input)
    out = tmp_path / "out"
    rc = main(["new", str(meson_tree), "-o", str(out), "--no-build", "--no-resolve",
               "--summary", "S", "--url", "https://e.org"])
    assert rc == 0
    assert prompts[0].startswith("  Build system [meson]")
    assert "%cmake" in (out / "hello.spec").read_text()


def test_competing_build_systems_non_interactive(meson_tree, tmp_path):
    (meson_tree / "CMakeLists.txt").write_text("project(hello C)\n")
    out = tmp_path / "out"
    assert main(["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
                 "--summary", "S", "--url", "https://e.org"]) == 0
    assert "%meson" in (out / "hello.spec").read_text()


def test_non_tty_requires_non_interactive(meson_tree, tmp_path, monkeypatch, capsys):
    from src2spec import cli
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: False)
    out = tmp_path / "out"
    args = ["new", str(meson_tree), "-o", str(out), "--no-build", "--no-resolve",
            "--summary", "S", "--url", "https://e.org"]
    assert main(args) == 1
    assert "pass -y/--non-interactive" in capsys.readouterr().err
    assert main(args + ["-y"]) == 0


def test_report_success(meson_tree, tmp_path):
    import json
    out = tmp_path / "out"
    rep = tmp_path / "report.json"
    assert main(["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
                 "--summary", "S", "--url", "https://e.org", "--report", str(rep)]) == 0
    r = json.loads(rep.read_text())
    assert r["status"] == "success" and r["command"] == "new"
    assert r["spec"] == str(out / "hello.spec") and r["build"] is None
    assert r["format_version"] == 1


def _computed_version_archive(tmp_path, filename, top):
    """An autotools tarball whose configure.ac computes the version (like htop)."""
    tree = tmp_path / "src" / top
    tree.mkdir(parents=True)
    (tree / "configure.ac").write_text(
        "AC_INIT([prog], [m4_defn([prog_version])], [], [], [https://example.org/prog])\n"
        "AC_PROG_CC\n")
    (tree / "configure").write_text("#! /bin/sh\n# Generated by GNU Autoconf 2.72\n")
    (tree / "prog.c").write_text("int main(void) { return 0; }\n")
    (tree / "README").write_text("prog does a small thing well.\n")
    (tree / "COPYING").write_text("Permission is hereby granted, free of charge, to any "
                                  "person obtaining a copy\n")
    arc = tmp_path / filename
    with tarfile.open(arc, "w:gz") as tf:
        tf.add(tree, arcname=top)
    return arc


def test_version_from_archive_name(tmp_path):
    from src2spec.state import Session
    arc = _computed_version_archive(tmp_path, "prog-3.4.1.tar.gz", "prog-3.4.1")
    out = tmp_path / "out"
    assert main(["new", str(arc), "-o", str(out), "-y", "--no-build", "--no-resolve",
                 "--summary", "S"]) == 0
    spec = (out / "prog.spec").read_text()
    assert "Version:        3.4.1\n" in spec
    assert "%autosetup -p1\n" in spec   # top directory is %{name}-%{version}
    assert Session.load(out).facts.get("version").source == "archive name"


def test_archive_version_conflict_is_low_confidence(tmp_path):
    from src2spec.state import Session
    arc = _computed_version_archive(tmp_path, "prog-1.2.tar.gz", "prog-1.3")
    out = tmp_path / "out"
    assert main(["new", str(arc), "-o", str(out), "-y", "--no-build", "--no-resolve",
                 "--summary", "S"]) == 0
    fact = Session.load(out).facts.get("version")
    assert fact.value == "1.2"
    assert "its top directory 1.3" in fact.source


def test_local_file_name_for_tag_archives():
    from src2spec.cli import _local_file_name
    m = {"name": "htop", "version": "3.4.1", "url": "https://htop.dev/"}
    tag = "https://github.com/htop-dev/htop/archive/refs/tags/%{version}.tar.gz"
    assert _local_file_name(tag, m) == tag + "#/%{name}-%{version}.tar.gz"
    release = ("https://github.com/htop-dev/htop/releases/download/%{version}/"
               "%{name}-%{version}.tar.xz")
    assert _local_file_name(release, m) == release
    assert _local_file_name("https://e.org/dl/%{version}.zip", m) == \
        "https://e.org/dl/%{version}.zip#/%{name}-%{version}.zip"
    assert _local_file_name(tag + "#/x.tar.gz", m) == tag + "#/x.tar.gz"


def test_description_options(meson_tree, tmp_path):
    out = tmp_path / "out"
    assert main(["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
                 "--summary", "S", "--url", "https://e.org",
                 "--description", "A greeter that says hello."]) == 0
    assert "%description\nA greeter that says hello.\n" in (out / "hello.spec").read_text()
    f = tmp_path / "desc.txt"
    f.write_text("From a file.\n")
    out2 = tmp_path / "out2"
    assert main(["new", str(meson_tree), "-o", str(out2), "-y", "--no-build", "--no-resolve",
                 "--summary", "S", "--url", "https://e.org", "--description-file", str(f)]) == 0
    assert "%description\nFrom a file.\n" in (out2 / "hello.spec").read_text()


def test_tidied_summary_is_shown(meson_tree, tmp_path, capsys):
    out = tmp_path / "out"
    assert main(["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
                 "--summary", "A friendly greeter.", "--url", "https://e.org"]) == 0
    err = capsys.readouterr().err
    assert "A friendly greeter.\n  → Friendly greeter" in err
    assert "Summary:        Friendly greeter\n" in (out / "hello.spec").read_text()
