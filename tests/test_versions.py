import pytest

from src2spec.versions import normalize_version, parse_tag, pick_release


@pytest.mark.parametrize("raw,expected", [
    ("1.2.3", "1.2.3"),
    ("1.0-rc1", "1.0~rc1"),
    ("1.0rc1", "1.0~rc1"),
    ("2.0.beta.2", "2.0~beta2"),
    ("1.2-3", "1.2.3"),
])
def test_normalize(raw, expected):
    assert normalize_version(raw) == expected


def test_parse_tag_prefixes():
    assert parse_tag("v1.2.3").prefix == "v"
    assert parse_tag("foo-2.0").prefix == "foo-"
    assert parse_tag("1.0").version == "1.0"
    assert parse_tag("latest") is None


def test_pick_release_prefers_final_and_highest():
    tags = ["v1.9.0", "v1.10.0", "v2.0.0-rc1", "nightly", "v1.10.0-beta"]
    assert pick_release(tags).tag == "v1.10.0"


def test_pick_release_falls_back_to_prerelease():
    assert pick_release(["v1.0-rc1", "v1.0-rc2"]).tag == "v1.0-rc2"


def test_pick_release_prefers_project_prefix():
    tags = ["hello-1.0", "otherlib-5.0"]
    assert pick_release(tags, name_hint="hello").tag == "hello-1.0"
