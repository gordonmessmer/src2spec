import io
import tarfile

import pytest

from src2spec.acquire import (AcquireError, expand, safe_extract, source_filename,
                              canonical_project_url, _name_from_archive)


def test_expand_and_filename():
    t = "%{url}/archive/v%{version}/%{name}-%{version}.tar.gz"
    s = expand(t, {"url": "https://github.com/o/foo", "name": "foo", "version": "1.0"})
    assert s == "https://github.com/o/foo/archive/v1.0/foo-1.0.tar.gz"
    assert source_filename(s) == "foo-1.0.tar.gz"
    assert source_filename("https://x/archive/v1.tar.gz#/foo-1.tar.gz") == "foo-1.tar.gz"


def test_expand_unknown_macro():
    with pytest.raises(AcquireError):
        expand("%{nope}", {})


def test_canonical_url():
    assert canonical_project_url("git@github.com:o/foo.git") == "https://github.com/o/foo"
    assert canonical_project_url("https://gitlab.com/o/foo/") == "https://gitlab.com/o/foo"


def test_name_from_archive():
    assert _name_from_archive("libfoo-1.2.tar.xz") == "libfoo"
    assert _name_from_archive("foo_v2.0.zip") == "foo"


def _tar_with(path, members):
    with tarfile.open(path, "w:gz") as tf:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def test_safe_extract_top_dir(tmp_path):
    arc = tmp_path / "a.tar.gz"
    _tar_with(arc, [("foo-1.0/README", b"hi")])
    top = safe_extract(arc, tmp_path / "out")
    assert top.name == "foo-1.0"


def test_safe_extract_rejects_traversal(tmp_path):
    arc = tmp_path / "evil.tar.gz"
    _tar_with(arc, [("../evil", b"x")])
    with pytest.raises(AcquireError):
        safe_extract(arc, tmp_path / "out")
    assert not (tmp_path / "evil").exists()
