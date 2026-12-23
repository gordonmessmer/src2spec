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
    assert _name_from_archive("foo.tar.gz") == "foo"


def test_split_name_version():
    from src2spec.acquire import split_name_version
    assert split_name_version("htop-3.4.1") == ("htop", "3.4.1")
    assert split_name_version("foo_v2.0") == ("foo", "2.0")
    assert split_name_version("gtk4-layer-shell-1.0.4") == ("gtk4-layer-shell", "1.0.4")
    assert split_name_version("v1.2") == (None, "1.2")
    assert split_name_version("libfoo-1.2.3-src") == ("libfoo", "1.2.3")
    assert split_name_version("foo-1.0-rc1") == ("foo", "1.0-rc1")
    assert split_name_version("foo") == ("foo", None)
    assert split_name_version("foo-master") == ("foo-master", None)


def test_archive_identity():
    from src2spec.acquire import _archive_identity
    assert _archive_identity("htop-3.4.1.tar.xz", "htop-3.4.1") == {
        "name_hint": "htop", "version": "3.4.1", "upstream_version": None,
        "version_source": "archive name"}
    # GitHub tag archives: the name only appears in the top directory.
    ident = _archive_identity("v1.2.tar.gz", "project-1.2")
    assert ident["name_hint"] == "project" and ident["version"] == "1.2"
    # Pre-releases keep the raw upstream string for %{upstream_version}.
    ident = _archive_identity("foo-1.0-rc1.tar.gz", "foo-1.0-rc1")
    assert ident["version"] == "1.0~rc1" and ident["upstream_version"] == "1.0-rc1"
    ident = _archive_identity("foo-1.2.tar.gz", "foo-1.3")
    assert ident["version_conflict"] == "the archive name says 1.2, its top directory 1.3"
    assert "version" not in _archive_identity("foo.tar.gz", "foo")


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
