import subprocess

from src2spec import cli
from src2spec.cli import main
from src2spec.detect import fedora, registry
from src2spec.net import normalize_repo_url, same_project


def fetcher(table):
    """Fake get_json: URL -> (status, data); unknown URLs are 404."""
    calls = []
    def fetch(url):
        calls.append(url)
        return table.get(url, (404, None))
    fetch.calls = calls
    return fetch


def test_normalize_and_same_project():
    assert normalize_repo_url("git+https://www.GitHub.com/Owner/Repo.git/") == "github.com/owner/repo"
    assert normalize_repo_url("git@github.com:owner/repo.git") == "github.com/owner/repo"
    assert normalize_repo_url("https://github.com/owner/repo/issues") == "github.com/owner/repo"
    assert same_project("https://github.com/python-attrs/attrs",
                        "https://github.com/python-attrs/attrs/blob/main/CHANGELOG.md")
    assert not same_project("https://github.com/a/b", "https://github.com/a/c")
    assert same_project("https://htop.dev/", "https://htop.dev")
    assert not same_project("https://htop.dev/", "https://htop.dev/downloads")
    assert not same_project(None, "https://github.com/a/b")


def test_candidates(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "attrs"\n')
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "ripgrep"\nversion = "14.1.0"\n')
    (tmp_path / "go.mod").write_text("module github.com/junegunn/fzf\n\ngo 1.23\n")
    (tmp_path / "Makefile.PL").write_text("WriteMakefile(NAME => 'Foo::Bar', VERSION => 1);\n")
    (tmp_path / "foo.gemspec").write_text('Gem::Specification.new do |s|\n  s.name = "foo"\nend\n')
    (tmp_path / "DESCRIPTION").write_text("Package: ggplot2\nVersion: 3.5.0\n")
    got = [(c.registry, c.name) for c in registry.candidates(tmp_path)]
    assert got == [("crates.io", "ripgrep"), ("Go modules", "github.com/junegunn/fzf"),
                   ("PyPI", "attrs"), ("CPAN", "Foo-Bar"), ("RubyGems", "foo"),
                   ("CRAN", "ggplot2")]


def test_unpublished_crate_and_plain_c(tmp_path):
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "x"\npublish = false\n')
    (tmp_path / "meson.build").write_text("project('x', 'c')\n")
    assert registry.candidates(tmp_path) == []


def test_pypi_same_repo(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "attrs"\n')
    fetch = fetcher({"https://pypi.org/pypi/attrs/json": (200, {"info": {
        "version": "25.1.0", "home_page": None,
        "project_urls": {"Source Code": "https://github.com/python-attrs/attrs"}}})})
    [m] = registry.find_registry_matches(tmp_path, "https://github.com/python-attrs/attrs",
                                         "25.1.0", fetch=fetch)
    assert m.same_repo and m.tool == "pyp2spec"
    assert m.command == ["pyp2spec", "attrs", "-v", "25.1.0"]


def test_crate_name_only_and_versions(tmp_path):
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "hello"\n')
    fetch = fetcher({"https://crates.io/api/v1/crates/hello": (200, {"crate": {
        "repository": "https://github.com/someone-else/hello", "max_stable_version": "0.1.0"}})})
    [m] = registry.find_registry_matches(tmp_path, "https://github.com/me/hello", "2.0",
                                         autospec=False, fetch=fetch)
    assert not m.same_repo and m.confidence == "name only"
    # Our version isn't the registry's latest: let rust2rpm pick.
    assert m.command == ["rust2rpm", "hello", "--no-rpmautospec"]


def test_go_proxy_escaping(tmp_path):
    (tmp_path / "go.mod").write_text("module github.com/BurntSushi/toml\n")
    fetch = fetcher({"https://proxy.golang.org/github.com/!burnt!sushi/toml/@latest":
                     (200, {"Version": "v1.4.0"})})
    [m] = registry.find_registry_matches(tmp_path, "https://github.com/BurntSushi/toml",
                                         "1.4.0", fetch=fetch)
    assert m.same_repo and m.command == ["go2rpm", "-L", "-v", "1.4.0",
                                         "github.com/BurntSushi/toml"]


def test_registry_offline_is_not_a_match(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "attrs"\n')
    assert registry.find_registry_matches(tmp_path, None, None,
                                          fetch=lambda url: (None, None)) == []


def test_fedora_status():
    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout=(
            "inih https://github.com/benhoyt/inih\n"
            "mingw-inih https://github.com/benhoyt/inih/\n"
            "other https://github.com/benhoyt/other\n"), stderr="")
    D = fedora.DIST_GIT
    fetch = fetcher({
        f"{D}/api/0/rpms/inih": (200, {}),
        f"{D}/rpms/inih/raw/rawhide/f/dead.package": (404, None),
        f"{D}/api/0/rpms/libinih": (200, {}),
        f"{D}/rpms/libinih/raw/rawhide/f/dead.package": (200, None),
    })
    bz = {"bugs": [{"id": 7, "summary": "Review Request: inih - INI parser"},
                   {"id": 8, "summary": "Review Request: inih-extras - more"}]}
    def fetch2(url):
        if url.startswith(fedora.BUGZILLA):
            assert "Package+Review" in url and "resolution=---" in url
            return 200, bz
        return fetch(url)
    st = fedora.check_fedora("inih", "https://github.com/benhoyt/inih", fetch=fetch2, run=run)
    assert st.by_url == ["inih", "mingw-inih"]
    assert st.dist_git == ["inih"] and st.retired == ["libinih"]
    assert st.reviews == [(7, "Review Request: inih - INI parser")]
    assert st.packaged == ["inih", "mingw-inih"]
    text = "\n".join(st.describe())
    assert "inih is already packaged (same upstream URL, dist-git)" in text
    assert "retired" in text and "show_bug.cgi?id=7" in text


def test_fedora_offline():
    st = fedora.check_fedora("x", "https://github.com/a/x", fetch=lambda u: (None, None),
                             run=lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert not st.anything


def test_cli_handoff_non_interactive(meson_tree, tmp_path, monkeypatch):
    m = registry.RegistryMatch("PyPI", "hello", "pyp2spec", "pyp2spec",
                               ["pyp2spec", "hello"], "https://pypi.org/project/hello/", True)
    monkeypatch.setattr(cli, "find_registry_matches", lambda *a, **k: [m])
    out = tmp_path / "out"
    args = ["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
            "--summary", "S", "--url", "https://e.org"]
    assert main(args + ["--report", str(tmp_path / "r.json")]) == 3
    assert not (out / "hello.spec").exists()
    import json
    r = json.loads((tmp_path / "r.json").read_text())
    assert r["status"] == "stopped" and r["exit_code"] == 3
    assert r["handoff"]["tool"] == "pyp2spec" and r["spec"] is None
    assert main(args + ["--no-registry-check"]) == 0
    assert (out / "hello.spec").exists()


def test_cli_fedora_check_interactive_stop(meson_tree, tmp_path, monkeypatch):
    st = fedora.FedoraStatus(dist_git=["hello"])
    monkeypatch.setattr(cli, "check_fedora", lambda *a, **k: st)
    answers = iter(["", "", "n"])      # accept build system and name, then decline
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    out = tmp_path / "out"
    rc = main(["new", str(meson_tree), "-o", str(out), "--no-build", "--no-resolve",
               "--review-all", "--summary", "S", "--url", "https://e.org"])
    assert rc == 3 and not (out / "hello.spec").exists()


def test_cli_handoff_runs_tool(meson_tree, tmp_path, monkeypatch):
    m = registry.RegistryMatch("crates.io", "hello", "rust2rpm", "rust2rpm",
                               ["rust2rpm", "hello@1.2.3"], "https://crates.io/crates/hello",
                               True, latest="1.2.3")
    monkeypatch.setattr(cli, "find_registry_matches", lambda *a, **k: [m])
    monkeypatch.setattr(cli.shutil, "which", lambda t: f"/usr/bin/{t}")
    ran = []
    def fake_run(cmd, cwd=None, **kw):
        ran.append((cmd, cwd))
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr("builtins.input", lambda *a: "")     # default: run it
    out = tmp_path / "out"
    rc = main(["new", str(meson_tree), "-o", str(out), "--no-build", "--no-resolve"])
    assert rc == 0
    assert ran == [(["rust2rpm", "hello@1.2.3"], out)]
    assert not (out / "hello.spec").exists()


def test_fedora_names():
    assert registry.fedora_name("PyPI", "Foo_Bar.baz") == "python-foo-bar-baz"
    assert registry.fedora_name("crates.io", "ripgrep") == "rust-ripgrep"
    assert registry.fedora_name("Go modules", "github.com/junegunn/fzf") == \
        "golang-github-junegunn-fzf"
    for path, want in [("golang.org/x/tools", "golang-x-tools"),
                       ("google.golang.org/grpc", "golang-google-grpc"),
                       ("gopkg.in/yaml.v3", "golang-gopkg-yaml3"),
                       ("github.com/BurntSushi/toml", "golang-github-burntsushi-toml"),
                       ("gitlab.com/foo/bar-baz", "golang-gitlab-foo-bar-baz")]:
        assert registry.fedora_name("Go modules", path) == want
    assert registry.fedora_name("CRAN", "ggplot2") == "R-ggplot2"
