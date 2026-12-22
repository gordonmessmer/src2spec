import json

import pytest

from src2spec.licenses import LicenseDB, check, suggest


@pytest.fixture
def db(tmp_path):
    data = {
        "0": {"license": {"expression": "MIT", "status": ["allowed"]},
              "fedora": {"legacy-abbreviation": ["MIT"]}},
        "1": {"license": {"expression": "GPL-2.0-or-later", "status": ["allowed"]},
              "fedora": {"legacy-abbreviation": ["GPLv2+"]}},
        "2": {"license": {"expression": "GPL-2.0-only", "status": ["allowed"]},
              "fedora": {"legacy-abbreviation": ["GPLv2"]}},
        "3": {"license": {"expression": "CC-BY-4.0", "status": ["allowed-content"]}},
        "4": {"license": {"expression": "JSON", "status": ["not-allowed"]}},
        "5": {"license": {"expression": "Apache-2.0", "status": ["allowed"]},
              "fedora": None},
        "6": {"license": {"expression": "GPL-2.0-or-later WITH Classpath-exception-2.0",
                          "status": ["allowed"]}},
    }
    p = tmp_path / "lic.json"
    p.write_text(json.dumps(data))
    return LicenseDB.load(p)


def msgs(expr, db):
    return [(p.severity, p.message) for p in check(expr, db)]


def test_valid(db):
    assert msgs("MIT", db) == []
    assert msgs("MIT AND (Apache-2.0 OR GPL-2.0-or-later)", db) == []
    assert msgs("GPL-2.0-or-later WITH Classpath-exception-2.0", db) == []


def test_legacy(db):
    [(sev, msg)] = msgs("GPLv2+", db)
    assert sev == "error" and "GPL-2.0-or-later" in msg


def test_unknown_with_suggestion(db):
    [(sev, msg)] = msgs("mit", db)
    assert sev == "error" and "'MIT'" in msg
    assert suggest("GPL-2.0", db) == "GPL-2.0-only"
    assert suggest("GPL-2.0+", db) == "GPL-2.0-or-later"


def test_lowercase_operator(db):
    assert any("upper case" in m for _, m in msgs("MIT and Apache-2.0", db))


def test_status(db):
    assert msgs("JSON", db) == [("error", "'JSON' is not allowed in Fedora")]
    assert msgs("CC-BY-4.0", db)[0][0] == "warning"


def test_syntax(db):
    assert any("unbalanced" in m for _, m in msgs("(MIT OR Apache-2.0", db))
    assert any("missing AND/OR" in m for _, m in msgs("MIT Apache-2.0", db))
