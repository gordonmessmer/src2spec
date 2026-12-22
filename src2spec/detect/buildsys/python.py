"""Python (PEP 517) detector, using pyproject-rpm-macros."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

from . import Detection, Detector
from .common import read

SCM_VERSION_BACKENDS = ("setuptools_scm", "setuptools-scm", "hatch-vcs", "hatch_vcs",
                        "setuptools-git-versioning", "versioningit", "dunamai",
                        "poetry-dynamic-versioning", "pdm-backend")
COMPILED_BACKENDS = {"mesonpy": "meson-python", "scikit_build_core.build": "scikit-build-core",
                     "maturin": "maturin"}
NON_PACKAGE_DIRS = {"tests", "test", "testing", "docs", "doc", "examples", "example",
                    "benchmarks", "bench", "scripts", "tools", "build", "dist", "src",
                    "contrib", "ci", "debian", "packaging", "site", "htmlcov"}
NON_MODULES = {"setup", "conftest", "noxfile", "tasks", "fabfile", "manage", "docs",
               "runtests", "versioneer"}
TEST_EXTRAS = ("test", "tests", "testing")


def normalize_name(name: str) -> str:
    """PEP 503 normalization, as Fedora uses for python- package names."""
    return re.sub(r"[-_.]+", "-", name).lower()


def import_names(tree: Path) -> list[str]:
    """Top-level importable packages/modules (src/ or flat layout)."""
    names = []
    for base in (tree / "src", tree):
        if not base.is_dir():
            continue
        for p in sorted(base.iterdir()):
            if p.name.startswith((".", "_")) and p.name != "__init__.py":
                continue
            if p.is_dir() and p.name not in NON_PACKAGE_DIRS and \
                    re.fullmatch(r"[A-Za-z_]\w*", p.name) and \
                    ((p / "__init__.py").exists() or (p / "__init__.pyi").exists()):
                names.append(p.name)
            elif p.is_file() and p.suffix == ".py" and p.stem not in NON_MODULES and \
                    re.fullmatch(r"[A-Za-z_]\w*", p.stem) and base == tree / "src":
                names.append(p.stem)
        if names:
            break
    return names


def _setup_py_info(text: str) -> dict:
    """Pull literal keyword arguments out of setup(...) without executing it."""
    info: dict = {}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return info
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "setup":
            for kw in node.keywords:
                if kw.arg in {"name", "version", "description", "url", "license"} \
                        and isinstance(kw.value, ast.Constant):
                    info[kw.arg] = kw.value.value
                if kw.arg in {"ext_modules", "cffi_modules", "rust_extensions"}:
                    info["compiled"] = True
                if kw.arg in {"entry_points", "scripts"}:
                    info["scripts"] = True
    if re.search(r"\b(Extension|cythonize|Pybind11Extension)\s*\(", text):
        info["compiled"] = True
    return info


class PythonDetector(Detector):
    name = "python"

    def detect(self, tree: Path) -> Detection | None:
        pyproject = tree / "pyproject.toml"
        setup_py = tree / "setup.py"
        data: dict = {}
        if pyproject.is_file():
            try:
                data = tomllib.loads(read(pyproject))
            except tomllib.TOMLDecodeError:
                data = {}
        has_pep517 = "build-system" in data or "project" in data
        if not has_pep517 and not setup_py.is_file():
            return None

        det = Detection(name="python", score=92 if has_pep517 else 75,
                        reason="pyproject.toml" if has_pep517 else "setup.py")
        project = data.get("project", {})
        build_system = data.get("build-system", {})
        requires = " ".join(build_system.get("requires", [])).lower()
        backend = build_system.get("build-backend", "")
        setup_info = _setup_py_info(read(setup_py)) if setup_py.is_file() else {}

        dist_name = project.get("name") or setup_info.get("name")
        if dist_name:
            det.metadata["name"] = normalize_name(dist_name)
        det.extra["dist_name"] = dist_name
        version = project.get("version") or setup_info.get("version")
        if isinstance(version, str):
            det.metadata["version"] = version
        if setup_info.get("description"):
            det.metadata["summary"] = setup_info["description"]
        if setup_info.get("url"):
            det.metadata["url"] = setup_info["url"]

        scm = any(b in requires for b in SCM_VERSION_BACKENDS) and \
            "version" in project.get("dynamic", ["version"])
        # sdists carry PKG-INFO, so the version is known without git metadata.
        det.extra["scm_version"] = scm and not (tree / "PKG-INFO").is_file()

        compiled_backend = COMPILED_BACKENDS.get(backend)
        compiled = bool(compiled_backend) or setup_info.get("compiled", False) or \
            "cython" in requires or "pybind11" in requires or "cffi" in requires
        det.arch_independent = not compiled
        brs = ["python3-devel"]
        if compiled:
            brs.append("gcc")
            if (compiled_backend in ("meson-python", "scikit-build-core") and
                    any(tree.rglob("*.cpp"))) or "pybind11" in requires:
                brs.append("gcc-c++")
        if compiled_backend == "maturin":
            det.notes.append("maturin (Rust) extension: Rust packaging is not supported "
                             "yet; expect manual work")

        scripts = bool(project.get("scripts") or project.get("gui-scripts")
                       or setup_info.get("scripts"))
        det.extra["has_scripts"] = scripts
        names = import_names(tree)
        det.extra["import_names"] = names
        if not names:
            det.notes.append("could not determine importable module names; using '*' "
                             "for %pyproject_save_files")

        # Tests: prefer a declared test extra / dependency group.
        extras = project.get("optional-dependencies", {})
        groups = data.get("dependency-groups", {})
        br_flags = []
        test_extra = next((e for e in TEST_EXTRAS if e in extras), None)
        test_group = next((g for g in TEST_EXTRAS if g in groups), None)
        if test_extra:
            br_flags.append(f"-x {test_extra}")
        elif test_group:
            br_flags.append(f"-g {test_group}")
        test_dirs = [d for d in ("tests", "test") if (tree / d).is_dir()]
        uses_pytest = "pytest" in read(pyproject).lower() or (tree / "pytest.ini").is_file() \
            or (tree / "conftest.py").is_file() or any(
                (tree / d / "conftest.py").is_file() for d in test_dirs)
        det.extra["pytest"] = bool(test_dirs) and uses_pytest
        if det.extra["pytest"] and not (test_extra or test_group):
            brs.append("python3dist(pytest)")
        det.extra["br_flags"] = " ".join(br_flags)
        det.has_tests = True   # %pyproject_check_import always applies

        det.buildrequires = brs
        return det
