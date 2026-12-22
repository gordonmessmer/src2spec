import json
from pathlib import Path

from src2spec import review as rv
from src2spec.prompt import Prompter

SPEC = """\
Name:           hello
Version:        1.0
Release:        %autorelease
Summary:        hello is a friendly greeter.

License:        MIT
Source0:        hello-1.0.tar.gz

%description
Says hello. This is a deliberately long line that goes on and on past the rpmlint limit of seventy-nine characters.

%prep
%autosetup -p1

%build
# run %configure here
%cmake
%cmake_build

%install
%cmake_install

%files
%license LICENSE
%doc README.md

%changelog
%autochangelog
"""

LINT = """\
============================ rpmlint session starts ============================
hello.spec: W: specfile-warning sh: warning: setlocale: LC_ALL: cannot change locale
hello.src: W: summary-ended-with-dot C hello is a friendly greeter.
hello.x86_64: W: summary-ended-with-dot C hello is a friendly greeter.
hello.src: W: name-repeated-in-summary C hello
hello.src: E: description-line-too-long C Says hello. This is a deliberately long line
hello.spec:16: W: macro-in-comment %configure
hello.x86_64: E: binary-or-shlib-defines-rpath /usr/bin/hello ['/usr/lib64']
hello.x86_64: W: wrong-file-end-of-line-encoding /usr/share/doc/hello/README.md
hello.x86_64: E: spelling-error ('stylesheet', '%description -l en_US stylesheet -> style sheet')
hello-devel.x86_64: W: no-documentation
hello.x86_64: W: no-manual-page-for-binary hello
hello.x86_64: W: some-new-check detail
 2 packages and 1 specfiles checked; 4 errors, 8 warnings, 0 badness
"""


def test_parse_rpmlint():
    fs = rv.parse_rpmlint(LINT)
    assert len(fs) == 12
    assert fs[5] == rv.LintFinding("hello.spec", 16, "W", "macro-in-comment", "%configure")
    assert fs[6].check == "binary-or-shlib-defines-rpath"
    assert fs[9] == rv.LintFinding("hello-devel.x86_64", None, "W", "no-documentation", "")


def test_apply_rules(tmp_path):
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC)
    ctx = rv.FixContext(spec=spec, name="hello", build_system="cmake",
                        prompter=Prompter(interactive=False),
                        rpmlintrc=tmp_path / "hello.rpmlintrc")
    report = rv.apply_rules(rv.parse_rpmlint(LINT), ctx, explainer=lambda c: f"about {c}")
    text = spec.read_text()
    assert "Summary:        Friendly greeter\n\nLicense:" in text
    assert "# run %%configure here\n" in text
    assert "%cmake -DCMAKE_SKIP_INSTALL_RPATH=ON\n" in text
    assert "%autosetup -p1\nsed -i 's/\\r$//' README.md\n" in text
    desc = text.split("%description\n", 1)[1].split("\n%prep", 1)[0]
    assert all(len(ln) <= 79 for ln in desc.splitlines())
    assert desc.endswith("characters.\n")
    assert report.rebuild
    advice = {c: a for c, a, _ in report.advice}
    assert advice["some-new-check"] == "about some-new-check"
    assert "spelling-error" in advice        # non-interactive: not filtered
    assert "no-manual-page-for-binary" in advice
    assert {f.check for f in report.ignored} == {"specfile-warning", "no-documentation"}
    assert not ctx.rpmlintrc.exists()


def test_spelling_filter(tmp_path, monkeypatch):
    spec = tmp_path / "hello.spec"
    spec.write_text(SPEC)
    p = Prompter(interactive=True)
    monkeypatch.setattr(p, "yes_no", lambda q, default=True: True)
    ctx = rv.FixContext(spec=spec, name="hello", build_system="meson", prompter=p,
                        rpmlintrc=tmp_path / "hello.rpmlintrc")
    fs = [f for f in rv.parse_rpmlint(LINT) if f.check == "spelling-error"]
    report = rv.apply_rules(fs, ctx)
    assert not report.rebuild
    rc = ctx.rpmlintrc.read_text()
    assert 'addFilter("spelling-error \\\\(\'stylesheet\'")' in rc
    # The filter is a regex that matches rpmlint's output line.
    import re
    pattern = re.search(r'addFilter\("(.*)"\)', rc)[1].replace("\\\\", "\\")
    assert re.search(pattern, "hello.x86_64: E: spelling-error ('stylesheet', 'x')")


def test_rpath_autotools(tmp_path):
    spec = tmp_path / "x.spec"
    spec.write_text("%build\n%configure --disable-static\n%make_build\n\n%files\n"
                    "%{_libdir}/libx.so.1\n# libtool\n")
    ctx = rv.FixContext(spec=spec, name="x", build_system="autotools",
                        prompter=Prompter(interactive=False), rpmlintrc=tmp_path / "r")
    assert rv.fix_rpath(ctx, [])
    text = spec.read_text()
    assert text.startswith("%build\n%configure --disable-static\n# Don't embed an rpath")
    assert "runpath_var=DIE_RPATH_DIE" in text and text.index("%make_build") > text.index("DIE")
    assert not rv.fix_rpath(ctx, [])


def test_review_json(tmp_path):
    data = {"issues": [], "results": {"MUST": {"Generic": [
        {"result": "fail", "name": "CheckNoNameConflict", "text": "Name is new.",
         "note": "exists", "url": None},
        {"result": "pending", "name": "CheckApprovedLicense", "text": "License ok.",
         "note": None, "url": None}]},
        "SHOULD": {"Generic": [
            {"result": "fail", "name": "CheckBuildInMock", "text": "Builds in mock.",
             "note": None, "url": None}]}}}
    items, problems = rv.parse_review_json(data)
    assert not problems
    assert [i.name for i in rv.review_failures(items)] == ["CheckNoNameConflict"]


def test_review_json_layout_changes():
    assert rv.parse_review_json({"checks": []})[1] == [
        "review.json has no 'results' mapping; its format may have changed"]
    items, problems = rv.parse_review_json({"results": {"MUST": {"Generic": [
        {"result": "passed", "name": "A"}, {"text": "no name"}]}}})
    assert [i.name for i in items] == ["A"]
    assert any("lacks 'result' or 'name'" in p for p in problems)
    assert any("unknown result values: passed" in p for p in problems)
    assert rv.parse_review_json({"results": {}})[1] == ["review.json contains no check results"]


def test_wrap_avoids_tag_like_lines(tmp_path):
    from src2spec.spec.render import wrap_description
    text = ("inih (INI Not Invented Here) is a simple .INI file parser written in C. "
            "It's only a couple of pages of code, and it was designed to be small and "
            "simple, so it's good for embedded systems. It's also more or less compatible "
            "with Python's ConfigParser style of .INI files, including RFC 822-style "
            "multi-line syntax and name: value entries.")
    out = wrap_description(text)
    assert not any(ln.startswith("name:") for ln in out.splitlines())
    assert all(len(ln) <= 79 for ln in out.splitlines())

    spec = tmp_path / "inih.spec"
    spec.write_text(SPEC.replace(
        "Says hello. This is a deliberately long line that goes on and on past the "
        "rpmlint limit of seventy-nine characters.\n",
        "including RFC 822-style multi-line syntax and\nname: value entries.\n"))
    ctx = rv.FixContext(spec=spec, name="hello", build_system="cmake",
                        prompter=Prompter(interactive=False), rpmlintrc=tmp_path / "r")
    f = rv.LintFinding("hello.src", None, "W", "tag-in-description", "name:")
    report = rv.apply_rules([f], ctx)
    assert report.rebuild and "\nname: value" not in spec.read_text()


def test_badness_suffix():
    [f] = rv.parse_rpmlint("hello.x86_64: E: non-standard-dir-perm (Badness: 50) "
                           "/usr/share/hello 0775")
    assert (f.check, f.badness, f.detail) == ("non-standard-dir-perm", 50,
                                              "/usr/share/hello 0775")
    [g] = rv.parse_rpmlint("hello.spec:3: W: macro-in-comment %foo")
    assert g.badness is None and g.line == 3


def test_rpmlint_count_cross_check():
    fs = rv.parse_rpmlint(LINT)
    errors = sum(f.severity == "E" for f in fs)
    warnings = sum(f.severity == "W" for f in fs)
    good = LINT.replace("4 errors, 8 warnings", f"{errors} errors, {warnings} warnings")
    assert rv.check_rpmlint_output(good, fs, 64) == []
    # A line in an unrecognised format: parsed counts fall short of the summary.
    assert "output format may have changed" in rv.check_rpmlint_output(
        good, fs[1:], 64)[0]
    assert "summary line is missing" in rv.check_rpmlint_output("", [], 0)[0]
    assert rv.check_rpmlint_output("", [], 2, "error: bad config\n") == [
        "rpmlint exited with status 2: error: bad config"]


def test_run_rpmlint_reports_problems():
    import subprocess
    def fake(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout="weird output\n", stderr="")
    res = rv.run_rpmlint([Path("x.spec")], run=fake)
    assert res.findings == [] and "summary line is missing" in res.problems[0]
