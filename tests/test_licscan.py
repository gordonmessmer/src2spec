import json

from src2spec import licscan
from src2spec.cli import main
from src2spec.licscan import run_scancode as real_run_scancode  # before conftest's stub
from src2spec.licscan import (FileLicense, excluded_reason, findings, parse_scancode,
                              split_and, summarize)
from src2spec.spec.render import license_tag_value


def _match(spdx, from_file, coverage=100.0):
    return {"license_expression_spdx": spdx, "from_file": from_file,
            "match_coverage": coverage}


def _file(path, *matches):
    return {"path": path, "type": "file",
            "license_detections": [{"matches": list(matches)}] if matches else []}


def test_parse_keeps_only_own_full_matches():
    data = {"files": [
        {"path": "src", "type": "directory"},
        # "GPLv2+, see COPYING": scancode follows the reference into COPYING.
        _file("src/a.c", _match("GPL-2.0-or-later", "scan-src/src/a.c"),
              _match("GPL-2.0-only", "scan-src/COPYING"),
              _match("bzip2-1.0.6", "scan-src/src/a.c", coverage=25.6)),
        _file("src/b.c"),
    ]}
    files = parse_scancode(data)
    assert files == [FileLicense("src/a.c", ("GPL-2.0-or-later",)),
                     FileLicense("src/b.c", ())]


def test_excluded_reason():
    assert excluded_reason("src/main.c") is None
    assert excluded_reason("third_party/zlib/inflate.c") is None   # bundled code counts
    assert excluded_reason("tests/test_x.c") == "tests, docs, CI and build machinery"
    assert excluded_reason("build-aux/config.guess") == "tests, docs, CI and build machinery"
    assert excluded_reason("configure") == "tests, docs, CI and build machinery"
    assert excluded_reason("README.md") == "tests, docs, CI and build machinery"
    assert excluded_reason("COPYING") == "license texts"
    assert excluded_reason("LICENSES/MIT.txt") == "tests, docs, CI and build machinery"
    assert excluded_reason("openbsd/Machine.c") == "other operating systems"
    assert excluded_reason(".github/workflows/ci.yml") == "tests, docs, CI and build machinery"


def test_split_and():
    assert split_and("A AND B") == ["A", "B"]
    assert split_and("(A AND B) AND C") == ["A", "B", "C"]
    assert split_and("A AND (B OR C)") == ["A", "(B OR C)"]
    assert split_and("GPL-2.0-or-later WITH Autoconf-exception-generic") == \
        ["GPL-2.0-or-later WITH Autoconf-exception-generic"]


def _htop_like():
    files = [FileLicense(f"src/f{i}.c", ("GPL-2.0-or-later",)) for i in range(20)]
    files += [FileLicense("linux/IOPriority.h", ("GPL-2.0-only", "GPL-2.0-or-later")),
              FileLicense("vendor/lib/x.c", ("MIT",)), FileLicense("vendor/lib/y.c", ("MIT",)),
              FileLicense("src/plain.c", ()), FileLicense("COPYING", ("GPL-2.0-only",)),
              FileLicense("tests/t.c", ("Apache-2.0",)),
              FileLicense("src/odd.c", ("LicenseRef-scancode-public-domain",
                                        "LicenseRef-scancode-warranty-disclaimer"))]
    return summarize(files)


def test_summarize_groups_and_expression():
    s = _htop_like()
    assert [(g.expression, len(g.files)) for g in s.groups] == [
        ("GPL-2.0-or-later", 20), ("MIT", 2), ("GPL-2.0-only AND GPL-2.0-or-later", 1)]
    assert s.expression == "GPL-2.0-or-later AND MIT AND GPL-2.0-only"
    assert s.unlicensed == ["src/odd.c", "src/plain.c"]
    assert s.notices == {"LicenseRef-scancode-public-domain": ["src/odd.c"]}
    assert s.excluded == {"license texts": 1, "tests, docs, CI and build machinery": 1}


def test_comment_lines_name_only_new_terms():
    assert _htop_like().comment_lines() == [
        "GPL-2.0-or-later: most of the source",
        "MIT: vendor/lib/",
        "GPL-2.0-only: linux/IOPriority.h",
    ]
    single = summarize([FileLicense("a.c", ("MIT",))])
    assert single.comment_lines() == []


def test_findings():
    out = findings(_htop_like(), [("GPL-2.0-only", "COPYING")])
    assert any("COPYING is the GPL-2.0 text" in f and "GPL-2.0-or-later" in f for f in out)
    assert any(f.startswith("linux/IOPriority.h: GPL-2.0-only") for f in out)
    assert any("LicenseRef-scancode-public-domain" in f for f in out)
    assert any("2 shipped file(s) have no license notice" in f for f in out)


def test_license_tag_value_shrinks_long_expressions():
    assert license_tag_value("MIT AND BSD-3-Clause") == "MIT AND BSD-3-Clause"
    long = "GPL-2.0-or-later AND LGPL-2.1-or-later AND MIT AND BSD-3-Clause AND (Apache-2.0 OR MIT)"
    assert license_tag_value(long) == (
        "%{shrink:\n"
        "                GPL-2.0-or-later AND\n"
        "                LGPL-2.1-or-later AND\n"
        "                MIT AND\n"
        "                BSD-3-Clause AND\n"
        "                (Apache-2.0 OR MIT)\n"
        "                }")


def test_run_scancode_commands(tmp_path):
    calls = []
    out = tmp_path / "state" / "scancode.json"

    def run(cmd, **kw):
        calls.append(cmd)
        if "--copyout" in cmd:
            out.write_text('{"files": []}')
        return type("P", (), {"returncode": 0})()

    assert real_run_scancode(tmp_path, "fedora-rawhide-x86_64", out, lambda m: None,
                                run=run) == {"files": []}
    assert all(c[:6] == ["mock", "-r", "fedora-rawhide-x86_64", "--uniqueext",
                         "src2spec-scan", "-q"] for c in calls)
    assert calls[0][6:] == ["--install", "scancode-toolkit"]
    assert "--unpriv" in calls[3] and "scancode --license" in calls[3][-1]


def test_new_uses_scan(meson_tree, tmp_path, monkeypatch):
    """The scan result replaces the detected license at LOW confidence (-y
    accepts it) and explains itself in a comment above License:."""
    (meson_tree / "subprojects" / "inih").mkdir(parents=True)
    data = {"files": [_file("hello.c", _match("MIT", "scan-src/hello.c")),
                      _file("util.c", _match("MIT", "scan-src/util.c")),
                      _file("subprojects/inih/ini.c",
                            _match("BSD-3-Clause", "scan-src/subprojects/inih/ini.c"))]}

    def fake_scan(tree, root, output, log, **kw):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(data))
        return data
    monkeypatch.setattr(licscan, "run_scancode", fake_scan)
    out = tmp_path / "out"
    rc = main(["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
               "--summary", "Friendly greeter", "--url", "https://example.org/hello",
               "--report", str(tmp_path / "r.json")])
    assert rc == 0
    spec = (out / "hello.spec").read_text()
    assert ("# MIT: most of the source\n# BSD-3-Clause: subprojects/inih/ini.c\n"
            "License:        MIT AND BSD-3-Clause\n") in spec
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["license_scan"]["expression"] == "MIT AND BSD-3-Clause"


def test_new_keeps_user_license_over_scan(meson_tree, tmp_path, monkeypatch):
    data = {"files": [_file("hello.c", _match("BSD-3-Clause", "scan-src/hello.c")),
                      _file("x.c", _match("MIT", "scan-src/x.c"))]}
    monkeypatch.setattr(licscan, "run_scancode", lambda *a, **k: data)
    out = tmp_path / "out"
    assert main(["new", str(meson_tree), "-o", str(out), "-y", "--no-build", "--no-resolve",
                 "--summary", "S", "--url", "https://e.org", "--license", "MIT"]) == 0
    spec = (out / "hello.spec").read_text()
    assert "License:        MIT\n" in spec
    assert "# BSD-3-Clause" not in spec   # the comment describes a different expression
