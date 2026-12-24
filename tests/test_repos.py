import json

import pytest

from src2spec import review as rv
from src2spec import cli
from src2spec.cli import _resolve_buildrequires, main
from src2spec.detect.buildsys import Detection
from src2spec.mock import MockRunner
from src2spec.prompt import Prompter
from src2spec.repos import ExtraRepo, RepoError, copr_url, describe, resolve_repo
from src2spec.resolve import Resolver


@pytest.fixture
def fresh_report(monkeypatch):
    from src2spec.report import Report
    monkeypatch.setattr(cli, "REPORT", Report())


class _Report:
    """cli.REPORT as it is when a test runs (fresh_report replaces it)."""
    def __getattr__(self, name):
        return getattr(cli.REPORT, name)


REPORT = _Report()


def test_copr_url():
    assert copr_url("owner/proj", "fedora-rawhide-x86_64") == \
        "https://download.copr.fedorainfracloud.org/results/owner/proj/fedora-rawhide-x86_64/"
    assert copr_url("@grp/proj", "/etc/mock/fedora-43-aarch64.cfg").endswith(
        "/results/@grp/proj/fedora-43-aarch64/")
    with pytest.raises(RepoError):
        copr_url("just-a-name", "fedora-rawhide-x86_64")
    with pytest.raises(RepoError):
        copr_url("o/p", "my-custom-config")


def test_resolve_repo_urls_and_dirs(tmp_path):
    assert resolve_repo("https://e.org/repo/", 1) == \
        ExtraRepo("src2spec-extra-1", "https://e.org/repo/", "https://e.org/repo/",
                  source="https://e.org/repo/")
    (tmp_path / "repo" / "repodata").mkdir(parents=True)
    (tmp_path / "repo" / "repodata" / "repomd.xml").write_text("<repomd/>")
    r = resolve_repo(str(tmp_path / "repo"), 2)
    assert r.url == f"file://{tmp_path / 'repo'}" and r.mock_arg == str(tmp_path / "repo")
    (tmp_path / "plain").mkdir()
    with pytest.raises(RepoError, match="createrepo_c"):
        resolve_repo(str(tmp_path / "plain"), 3)
    with pytest.raises(RepoError):
        resolve_repo(str(tmp_path / "missing"), 3)


def test_resolve_repo_from_session(tmp_path):
    session = tmp_path / "libfoo"
    result = session / ".src2spec" / "mock" / "3"
    result.mkdir(parents=True)
    (result / "libfoo-1.0-1.fc46.x86_64.rpm").write_text("")
    state = {"facts": {}, "stages_done": [], "data": {"builds": [
        {"resultdir": str(session / ".src2spec" / "mock" / "2"), "outcome": "failed"},
        {"resultdir": str(result), "outcome": "success"}]}}
    (session / ".src2spec" / "state.json").write_text(json.dumps(state))
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return type("P", (), {"returncode": 0, "stderr": ""})()

    r = resolve_repo(str(session), 1, run=run)
    assert calls == [["createrepo_c", "--quiet", str(result)]]
    assert r.url == f"file://{result}" and "src2spec session" in r.label
    state["data"]["builds"] = state["data"]["builds"][:1]
    (session / ".src2spec" / "state.json").write_text(json.dumps(state))
    with pytest.raises(RepoError, match="no successful build"):
        resolve_repo(str(session), 1, run=run)


def test_describe():
    assert describe([]) == "Rawhide"
    assert describe([ExtraRepo("a", "u", "l")]) == "Rawhide and 1 extra repository"


def test_resolver_repo_args():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return type("P", (), {"returncode": 0, "stdout": "pkg\n"})()

    r = Resolver(run=run, available=True,
                 extra_repos=[ExtraRepo("src2spec-extra-1", "https://e.org/r/", "x")])
    r.whatprovides("foo")
    assert "--repofrompath=src2spec-extra-1,https://e.org/r/" in calls[0]
    assert "--repo=src2spec-extra-1" in calls[0] and "--repo=rawhide" in calls[0]


def test_mock_and_fedora_review_get_repos(tmp_path, monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return type("P", (), {"returncode": 1})()
    monkeypatch.setattr("src2spec.mock.subprocess.run", run)
    monkeypatch.setattr("src2spec.mock.shutil.which", lambda _: "/usr/bin/mock")
    MockRunner(log=lambda m: None, addrepos=["/repo", "https://e.org/r/"]).build(
        tmp_path / "x.spec", tmp_path, tmp_path / "out")
    assert calls[0][-4:] == ["--addrepo", "/repo", "--addrepo", "https://e.org/r/"]

    spec = tmp_path / "x.spec"
    spec.write_text("Name: x\n")
    calls.clear()
    rv.run_fedora_review("x", spec, [], tmp_path / "review", "fedora-rawhide-x86_64",
                         lambda m: None, run=lambda cmd, **kw: calls.append(cmd) or run(cmd),
                         addrepos=["/repo"])
    opts = calls[0][calls[0].index("--mock-options") + 1]
    assert opts.startswith("--no-cleanup-after --no-clean") and opts.endswith("--addrepo=/repo")


class FakeResolver:
    def __init__(self, missing, extra=()):
        self.missing, self.extra_repos = set(missing), list(extra)

    def check_available(self):
        return True

    def exists(self, cap):
        return cap not in self.missing

    def describe(self):
        return "Rawhide"

    def whatprovides(self, cap):
        return [] if cap in self.missing else ["pkg"]


def _det():
    det = Detection(name="meson", score=90, reason="")
    det.buildrequires = ["gcc", "pkgconfig(libfoo)", "pkgconfig(glib-2.0)"]
    det.extra["feature_options"] = {"pkgconfig(libfoo)": "foo"}
    return det


def test_missing_buildrequires_removed_for_plain_rawhide():
    det = _det()
    _resolve_buildrequires(det, FakeResolver({"pkgconfig(libfoo)"}), Prompter(interactive=False))
    assert det.buildrequires == ["gcc", "pkgconfig(glib-2.0)"]
    assert det.extra["meson_args"] == ["-Dfoo=disabled"]


def test_missing_buildrequires_kept_with_extra_repos():
    det = _det()
    _resolve_buildrequires(det, FakeResolver({"pkgconfig(libfoo)"}, extra=[object()]),
                           Prompter(interactive=False))
    assert "pkgconfig(libfoo)" in det.buildrequires
    assert "meson_args" not in det.extra


def test_missing_buildrequires_user_keeps_them(monkeypatch):
    det = _det()
    monkeypatch.setattr("builtins.input", lambda *a: "a")
    _resolve_buildrequires(det, FakeResolver({"pkgconfig(libfoo)"}), Prompter(interactive=True))
    assert "pkgconfig(libfoo)" in det.buildrequires


def test_repos_saved_in_session(meson_tree, tmp_path):
    from src2spec.state import Session
    repo = tmp_path / "repo"
    (repo / "repodata").mkdir(parents=True)
    (repo / "repodata" / "repomd.xml").write_text("<repomd/>")
    out = tmp_path / "out"
    assert main(["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
                 "--summary", "S", "--url", "https://e.org", "--addrepo", str(repo),
                 "--copr", "me/stack"]) == 0
    repos = Session.load(out).data["repos"]
    assert [r["url"] for r in repos] == [
        f"file://{repo}",
        "https://download.copr.fedorainfracloud.org/results/me/stack/fedora-rawhide-x86_64/"]
    assert main(["new", str(meson_tree), "-o", str(tmp_path / "bad"), "-y", "--no-build",
                 "--addrepo", str(tmp_path / "nope")]) == 1


def test_session_repo_reindexed_and_not_duplicated(meson_tree, tmp_path, monkeypatch):
    """A session used as a repository follows its latest successful build."""
    from src2spec import repos as repos_mod
    from src2spec.state import Session
    lib = tmp_path / "libfoo"
    builds = []
    for n in (1, 2):
        d = lib / ".src2spec" / "mock" / str(n)
        d.mkdir(parents=True)
        (d / f"libfoo-1.{n}-1.x86_64.rpm").write_text("")
        builds.append({"resultdir": str(d), "outcome": "success"})
    state = {"facts": {}, "stages_done": [], "data": {"builds": builds[:1]}}
    (lib / ".src2spec" / "state.json").write_text(json.dumps(state))
    monkeypatch.setattr(repos_mod.shutil, "which", lambda _: "/usr/bin/createrepo_c")
    monkeypatch.setattr(repos_mod.subprocess, "run",
                        lambda *a, **k: type("P", (), {"returncode": 0, "stderr": ""})())
    out = tmp_path / "out"
    args = ["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
            "--summary", "S", "--url", "https://e.org", "--addrepo", str(lib)]
    assert main(args) == 0
    assert Session.load(out).data["repos"][0]["url"].endswith("/mock/1")
    # libfoo is rebuilt; Bar is rebuilt with the same --addrepo.
    state["data"]["builds"] = builds
    (lib / ".src2spec" / "state.json").write_text(json.dumps(state))
    # (review loads the repositories, then stops: there's no build to review)
    assert main(["review", str(out), "-y", "--addrepo", str(lib)]) == 1
    repos = Session.load(out).data["repos"]
    assert len(repos) == 1 and repos[0]["url"].endswith("/mock/2")


def test_missing_buildrequires_disable_cmake_and_configure_options(fresh_report):
    for name, key, option, arg in (
            ("cmake", "cmake_args", "WITH_FOO", "-DWITH_FOO=OFF"),
            ("autotools", "configure_args", "with-foo", "--without-foo")):
        det = Detection(name=name, score=90, reason="")
        det.buildrequires = ["gcc", "pkgconfig(libfoo)"]
        det.extra["feature_options"] = {"pkgconfig(libfoo)": option}
        _resolve_buildrequires(det, FakeResolver({"pkgconfig(libfoo)"}),
                               Prompter(interactive=False))
        assert det.buildrequires == ["gcc"]
        assert det.extra[key] == [arg]
        assert REPORT.unavailable[-1] == {
            "capability": "pkgconfig(libfoo)", "origin": "detection",
            "evidence": "BuildRequires", "action": "option disabled", "option": arg}


def test_log_error_disables_configure_option(tmp_path, fresh_report):
    from src2spec.cli import _suggest_from_log
    from src2spec.mock import BuildResult, Outcome
    tree = tmp_path / "src"
    tree.mkdir()
    (tree / "configure.ac").write_text(
        "AC_INIT([foo], [1.0])\nAC_ARG_WITH([foo], [x])\n"
        "AS_IF([test \"x$with_foo\" != xno], [PKG_CHECK_MODULES([FOO], [libfoo])])\n")
    spec = tmp_path / "foo.spec"
    spec.write_text("Name: foo\n%build\n%configure\n%make_build\n")
    resultdir = tmp_path / "out"
    resultdir.mkdir()
    (resultdir / "build.log").write_text("configure: error: Package requirements "
                                         "(libfoo) were not met:\nNo package 'libfoo' found\n")
    result = BuildResult(Outcome.FAILED, resultdir, 1)
    tried = []
    assert _suggest_from_log(result, spec, tree, FakeResolver({"pkgconfig(libfoo)"}),
                             Prompter(interactive=False), tried, "autotools")
    assert "%configure --without-foo\n" in spec.read_text()
    [entry] = REPORT.unavailable
    assert entry["capability"] == "pkgconfig(libfoo)" and entry["origin"] == "build log"
    assert entry["action"] == "option disabled" and entry["option"] == "--without-foo"
    # Not offered again.
    assert not _suggest_from_log(result, spec, tree, FakeResolver({"pkgconfig(libfoo)"}),
                                 Prompter(interactive=False), tried, "autotools")


DEBUG_CONFIG = r"""config_opts['root'] = 'fedora-43-x86_64'
config_opts['dnf.conf'] = ('\n'
 '[main]\n'
 'reposdir=/dev/null\n'
 '\n'
 '[local]\n'
 'name=local\n'
 'baseurl=https://kojipkgs.fedoraproject.org/repos/f43-build/latest/$basearch/\n'
 'enabled=False\n'
 '\n'
 '[fedora]\n'
 'name=fedora\n'
 'metalink=https://mirrors.fedoraproject.org/metalink?repo=fedora-$releasever&arch=$basearch\n'
 'gpgkey=file:///usr/share/distribution-gpg-keys/fedora/RPM-GPG-KEY-fedora-43-primary\n'
 '\n'
 '[updates]\n'
 'name=updates\n'
 'metalink=https://mirrors.fedoraproject.org/metalink?repo=updates-released-f$releasever&arch=$basearch\n'
 '\n'
 '[updates-testing]\n'
 'name=updates-testing\n'
 'enabled=0\n')
config_opts['releasever'] = '43'
config_opts['target_arch'] = 'aarch64'
"""


def test_mock_repos_from_debug_config(tmp_path):
    from src2spec.mock import mock_repos
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return type("P", (), {"returncode": 0, "stdout": DEBUG_CONFIG})()
    base = mock_repos("fedora-43-aarch64", tmp_path / "repos", run=run)
    assert calls == [["mock", "-r", "fedora-43-aarch64", "--debug-config-expanded"]]
    assert base.ids == ["fedora", "updates"] and base.releasever == "43"
    text = (tmp_path / "repos" / "mock.repo").read_text()
    assert "[fedora]" in text and "fedora-$releasever" in text and "[local]" not in text

    r = Resolver(available=True, base=base,
                 extra_repos=[ExtraRepo("src2spec-extra-1", "https://e.org/r/", "x")])
    args = r._repo_args()
    assert f"--setopt=reposdir={tmp_path / 'repos'}" in args
    assert "--releasever=43" in args and "--repo=fedora" in args and "--repo=updates" in args
    assert "--forcearch=aarch64" in args and "--repo=rawhide" not in args
    assert "--repo=src2spec-extra-1" in args
    assert r.describe() == "fedora-43-aarch64 and 1 extra repository"

    fail = lambda cmd, **kw: type("P", (), {"returncode": 1, "stdout": ""})()
    assert mock_repos("nope", tmp_path / "x", run=fail) is None
