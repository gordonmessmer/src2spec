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
