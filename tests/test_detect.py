from src2spec.detect import metadata
from src2spec.detect.buildsys import detect_build_systems
from src2spec.detect.license import identify_text
from src2spec.state import Confidence, Facts


def test_meson_detection(meson_tree):
    [det] = detect_build_systems(meson_tree)
    assert det.name == "meson"
    assert det.metadata == {"name": "hello", "version": "1.2.3", "license": "MIT"}
    assert det.has_tests
    assert not det.arch_independent
    assert det.buildrequires[:3] == ["meson", "gcc", "gcc-c++"]
    assert "pkgconfig(glib-2.0)" in det.buildrequires
    assert "pkgconfig(json-glib-1.0)" in det.buildrequires
    assert "gettext" in det.buildrequires
    assert not any("threads" in br for br in det.buildrequires)
    assert any("json-glib" in n for n in det.notes)  # optional dep noted


def test_metadata_gather(meson_tree):
    facts = Facts()
    metadata.gather(meson_tree, facts, detect_build_systems(meson_tree))
    assert facts.value("name") == "hello"
    assert facts.value("version") == "1.2.3"
    lic = facts.get("license")
    assert lic.value == "MIT" and lic.confidence == Confidence.HIGH
    assert facts.value("license_files") == ["LICENSE"]
    assert facts.value("description").startswith("Hello is a friendly greeter")
    assert facts.get("summary").confidence == Confidence.LOW


def test_license_disagreement_lowers_confidence(meson_tree):
    (meson_tree / "LICENSE").write_text(
        "Apache License\nVersion 2.0, January 2004\n")
    facts = Facts()
    metadata.gather(meson_tree, facts, detect_build_systems(meson_tree))
    assert facts.get("license").confidence == Confidence.LOW
    assert "Apache-2.0" in facts.get("license").source


def test_identify_texts():
    assert identify_text("GNU GENERAL PUBLIC LICENSE Version 3, 29 June 2007") == \
        ("GPL-3.0-only", True)
    assert identify_text("Redistribution and use in source and binary forms ... "
                         "Neither the name of") == ("BSD-3-Clause", False)
    assert identify_text("nothing to see") is None


def test_tidy_summary():
    assert metadata.tidy_summary("hello is a friendly greeter.", "hello")[0] == \
        "Friendly greeter"


def test_facts_precedence():
    f = Facts()
    f.propose("x", "low", "a", Confidence.LOW)
    f.propose("x", "high", "b", Confidence.HIGH)
    f.propose("x", "med", "c", Confidence.MEDIUM)
    assert f.value("x") == "high"
    f.set_user("x", "mine")
    assert not f.propose("x", "other", "d", Confidence.HIGH)
    assert f.value("x") == "mine"


def test_readme_markup_stripped():
    para = metadata._first_paragraph(
        "# x\n\nUses the `wl_output` protocol, **fast** and _small_ with snake_case.\n")
    assert para == "Uses the wl_output protocol, fast and small with snake_case."


def test_meson_find_program(tmp_path):
    (tmp_path / "meson.build").write_text(
        "project('x', 'c')\n"
        "scdoc = find_program('scdoc', required: get_option('man-pages'))\n"
        "git = find_program('git', required: false)\n"
        "gen = find_program('scripts/gen.py')\n"
        "wl = find_program('wayland-scanner', native: true)\n"
        "ws = find_program(dep.get_variable('wayland_scanner'), native: true)\n"
        "py = find_program(['python3', 'python'])\n")
    [det] = detect_build_systems(tmp_path)
    assert "/usr/bin/scdoc" in det.buildrequires
    assert "/usr/bin/wayland-scanner" in det.buildrequires
    assert not any("git" in b or "gen.py" in b or "wayland_scanner" in b or "python" in b
                   for b in det.buildrequires)


def test_tidy_summary_variants():
    t = metadata.tidy_summary
    assert t("inih (INI Not Invented Here) is a simple .INI file parser written in C",
             "inih")[0] == "Simple .INI file parser written in C"
    assert t("swaybg - wallpaper tool for Wayland", "swaybg")[0] == "Wallpaper tool for Wayland"
    assert t("inih bindings for Lua", "inih")[0] == "inih bindings for Lua"
    assert t("Isolated thing", "is")[0] == "Isolated thing"


def test_readme_skips_code_and_uses_tagline(tmp_path):
    (tmp_path / "ReadMe.md").write_text(
        "## LibYAML - A C library for parsing and emitting YAML.\n\n"
        "To build:\n\n    $ ./configure\n    $ make\n\n"
        "$ ./configure\n$ make\n\n"
        "LibYAML is a YAML parser and emitter library written in C.\n")
    facts = Facts()
    metadata._from_readme(tmp_path, facts)
    assert facts.value("summary") == "A C library for parsing and emitting YAML."
    assert facts.value("description") == \
        "LibYAML is a YAML parser and emitter library written in C."


def test_readme_prefers_paragraph_naming_project(tmp_path):
    (tmp_path / "README.md").write_text(
        "If you checked the source code from the Git repository, run\n\n"
        "For more information, check the LibYAML homepage.\n\n"
        "LibYAML is a YAML parser and emitter library written in C.\n")
    facts = Facts()
    facts.propose("name", "yaml", "cmake", Confidence.MEDIUM)
    metadata._from_readme(tmp_path, facts)
    assert facts.value("description").startswith("LibYAML is")


def test_long_summary_shortened():
    t = metadata.tidy_summary
    assert t("tmux is a terminal multiplexer: it enables a number of terminals to be "
             "created, accessed, and controlled from a single screen.", "tmux") == \
        ("Terminal multiplexer", [])
    assert t("fzy is a fast, simple fuzzy text selector for the terminal with an "
             "advanced scoring algorithm.", "fzy")[0] == \
        "Fast, simple fuzzy text selector for the terminal"


def test_license_paragraph_skipped():
    assert metadata._first_paragraph(
        "LibYAML is released under the MIT license. See the file License.\n\n"
        "LibYAML is a YAML 1.1 parser and emitter written in C.\n", "libyaml") == \
        "LibYAML is a YAML 1.1 parser and emitter written in C."


def test_gpl2_text_mentioning_library_gpl():
    gpl2 = ("GNU GENERAL PUBLIC LICENSE\n Version 2, June 1991\n\n" + "terms " * 200 +
            "\nIf your program is a subroutine library, you may consider it more useful to "
            "permit linking proprietary applications with the library. If this is what you "
            "want to do, use the GNU Library General Public License instead of this License.\n")
    assert identify_text(gpl2) == ("GPL-2.0-only", True)
    lgpl = "GNU LESSER GENERAL PUBLIC LICENSE\nVersion 2.1, February 1999\n" + "x " * 300
    assert identify_text(lgpl) == ("LGPL-2.1-only", True)


def test_license_symlink_resolved(tmp_path):
    import os
    from src2spec.detect.license import detect_licenses, find_license_files
    (tmp_path / "LICENSES").mkdir()
    (tmp_path / "LICENSES" / "MIT.txt").write_text(
        "Permission is hereby granted, free of charge, to any person obtaining a copy\n")
    os.symlink("LICENSES/MIT.txt", tmp_path / "LICENSE")
    assert find_license_files(tmp_path) == ["LICENSES/MIT.txt"]
    assert [m.spdx for m in detect_licenses(tmp_path)] == ["MIT"]
