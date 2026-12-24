from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Unit tests never touch the network: stub the registry and Fedora lookups."""
    from src2spec import cli
    from src2spec.detect.fedora import FedoraStatus
    monkeypatch.setattr(cli, "find_registry_matches", lambda *a, **k: [])
    monkeypatch.setattr(cli, "check_fedora", lambda *a, **k: FedoraStatus())
    # pytest's stdin isn't a terminal; interactive tests feed input() instead.
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    # No mock in unit tests: no scancode run, no license-validate subprocess.
    monkeypatch.setattr(cli.licscan, "run_scancode", _no_scancode)
    monkeypatch.setattr(cli.licenses, "license_validate", lambda expr: None)
    monkeypatch.setattr(cli, "mock_repos", lambda *a, **k: None)


def _no_scancode(*a, **k):
    from src2spec.licscan import ScanError
    raise ScanError("not available in unit tests")


@pytest.fixture
def meson_tree(tmp_path: Path) -> Path:
    tree = tmp_path / "hello-1.2.3"
    tree.mkdir()
    (tree / "meson.build").write_text("""\
# A comment with project('bogus')
project('hello', 'c',
  version : '1.2.3',
  license : 'MIT',
  meson_version : '>= 0.60')

glib = dependency('glib-2.0', version : '>= 2.70')
threads = dependency('threads')
json = dependency('json-glib-1.0', required : get_option('json'))
i18n = import('i18n')

executable('hello', 'hello.c', dependencies : [glib, threads], install : true)
subdir('tests')
""")
    (tree / "tests").mkdir()
    (tree / "tests" / "meson.build").write_text(
        "add_languages('cpp')\ntest('basic', executable('t', 't.cc'))\n")
    (tree / "LICENSE").write_text(
        "MIT License\n\nPermission is hereby granted, free of charge, to any person "
        "obtaining a copy\nof this software ...\n")
    (tree / "README.md").write_text(
        "# hello\n\n[![CI](https://x/badge.svg)](https://x)\n\n"
        "Hello is a friendly greeter for the terminal. It prints greetings.\n\n"
        "## Building\n")
    (tree / "NEWS").write_text("1.2.3: stuff\n")
    return tree
