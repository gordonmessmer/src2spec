"""Command-line interface."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from . import __version__, licenses, licscan
from .acquire import (Acquired, AcquireError, acquire, expand, is_archive_name,
                      repo_name_from_url, source_filename, strip_archive_suffix,
                      _name_from_archive)
from .detect import metadata
from .detect.license import detect_licenses
from .detect.fedora import check_fedora
from .detect.registry import find_registry_matches
from .detect.buildsys import available_names, detect_build_systems
from .files import (DEBUG_DIRS, ancestor_dirs, harvest, owned_elsewhere,
                    undo_header_only)
from .mock import DEFAULT_ROOT, MockError, MockRunner, Outcome, mock_repos
from .prompt import Prompter, PromptError
from .report import EXIT_FAILED, EXIT_OK, EXIT_STOPPED, Report
from .repos import ExtraRepo, RepoError, copr_url, resolve_repo, source_key
from . import review as rv
from .logparse import analyze, failed_tests, network_failure
from .resolve import Resolver, Want, resolve_want
from .spec.edit import (add_buildrequires, add_macro_args, apply_harvest,
                        disable_debuginfo,
                        buildrequires, disable_tests, ignore_test_failures,
                        skip_tests,
                        has_check, listed_paths, remove_buildrequires, remove_todo,
                        spec_ships_binaries)
from .spec.render import SpecContext, default_packager, render
from .state import Confidence as C
from .state import STATE_DIR, STATE_FILE, Session

FEDORA_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
DOC_FILE_RE = re.compile(r"^(README|NEWS|CHANGELOG|CHANGES|AUTHORS)(\.(md|rst|txt))?$",
                         re.IGNORECASE)


def log(msg: str = "") -> None:
    print(msg, file=sys.stderr)


def _validate_name(v: str) -> str | None:
    return None if FEDORA_NAME_RE.match(v) else "invalid package name"


def _validate_version(v: str) -> str | None:
    if "-" in v or not re.match(r"^[A-Za-z0-9._+~^]+$", v):
        return "Version may only contain alphanumerics and . _ + ~ ^ (no '-')"
    return None


def _validate_summary(v: str) -> str | None:
    if "\n" in v:
        return "summary must be a single line"
    return None


# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="src2spec",
        description="Generate an idiomatic Fedora RPM spec from upstream source.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    new = sub.add_parser("new", help="start a new spec from a URL or path",
                         epilog=EPILOG,
                         formatter_class=argparse.RawDescriptionHelpFormatter)
    new.add_argument("source", help="git repository URL, archive URL, local archive "
                                    "or local directory")
    new.add_argument("-o", "--outdir", type=Path,
                     help="output directory (default: ./<name>)")
    new.add_argument("--force", action="store_true",
                     help="discard an existing session in the output directory "
                          "(default: resume it if no spec was written yet)")
    meta = new.add_argument_group("package metadata (skips detection and prompting)")
    meta.add_argument("--name")
    meta.add_argument("--pkg-version", dest="pkg_version", metavar="VERSION")
    meta.add_argument("--summary")
    meta.add_argument("--license", metavar="SPDX")
    meta.add_argument("--url")
    desc = meta.add_mutually_exclusive_group()
    desc.add_argument("--description", help="the %%description text")
    desc.add_argument("--description-file", type=Path, metavar="FILE",
                      help="read the %%description text from FILE")
    meta.add_argument("--build-system", choices=available_names())
    meta.add_argument("--tag", help="upstream git tag to package (default: latest release)")
    mode = new.add_argument_group("behaviour")
    mode.add_argument("--review-all", action="store_true",
                      help="confirm every detected value, not only low-confidence ones")
    mode.add_argument("-y", "--non-interactive", action="store_true",
                      help="never prompt; fail if a required value is unknown")
    mode.add_argument("--no-autospec", action="store_true",
                      help="use Release: 1%%{?dist} and a manual %%changelog "
                           "instead of rpmautospec")
    mode.add_argument("--no-build", action="store_true",
                      help="only write the spec; don't run mock")
    mode.add_argument("--no-registry-check", action="store_true",
                      help="don't look for the project on PyPI, crates.io, etc. "
                           "(where a dedicated Fedora spec generator would fit better)")
    mode.add_argument("--no-fedora-check", action="store_true",
                      help="don't check whether Fedora already has this package or an "
                           "open review request for it")
    mode.add_argument("--no-license-scan", action="store_true",
                      help="don't scan every file's license with scancode (run in a "
                           "mock chroot; adds a minute or more)")
    _add_build_args(mode)
    new.set_defaults(func=cmd_new)

    build = sub.add_parser("build", help="build in mock, harvesting the file list",
                           epilog=EPILOG,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    build.add_argument("outdir", type=Path, nargs="?", default=Path.cwd(),
                       help="session directory (default: current directory)")
    build.add_argument("-y", "--non-interactive", action="store_true",
                       help="apply harvested file lists without asking")
    build.add_argument("--review-all", action="store_true",
                       help="also ask about routine spec changes (debuginfo, test "
                            "handling diffs)")
    _add_build_args(build)
    build.set_defaults(func=cmd_build)

    review = sub.add_parser("review", help="run rpmlint and fedora-review on the last "
                                           "successful build", epilog=EPILOG,
                            formatter_class=argparse.RawDescriptionHelpFormatter)
    review.add_argument("outdir", type=Path, nargs="?", default=Path.cwd(),
                        help="session directory (default: current directory)")
    review.add_argument("-y", "--non-interactive", action="store_true",
                        help="apply automatic fixes without asking")
    review.add_argument("--review-all", action="store_true",
                        help="also ask about routine spec changes")
    _add_build_args(review)
    review.set_defaults(func=cmd_review)
    return p


EPILOG = """\
exit status:
  0  finished (spec written; built and reviewed unless disabled)
  1  failed (see the messages above)
  2  usage error
  3  stopped on purpose before writing a spec (a registry generator fits
     better, Fedora already has the package, or you chose to quit)
"""


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _add_build_args(group) -> None:
    group.add_argument("--no-resolve", action="store_true",
                       help="don't query the repositories to check or find "
                            "BuildRequires and directory owners")
    group.add_argument("--addrepo", action="append", default=[], metavar="URL|DIR",
                       help="extra repository for dependencies, used by the lookups, "
                            "mock and fedora-review (repeatable; kept in the session). "
                            "A directory needs repodata/, or is an earlier src2spec "
                            "session whose last successful build becomes a repository")
    group.add_argument("--copr", action="append", default=[], metavar="OWNER/PROJECT",
                       help="shorthand for --addrepo with a Copr project's repository "
                            "for the mock root's chroot (repeatable)")
    group.add_argument("--mock-root", default=DEFAULT_ROOT,
                       help=f"mock configuration (default: {DEFAULT_ROOT})")
    group.add_argument("--max-iterations", type=_positive_int, default=8,
                       help="maximum mock builds before giving up (default: 8)")
    group.add_argument("--report", type=Path, metavar="FILE",
                       help="write a JSON summary of the run (outcome, spec, packages, "
                            "remaining rpmlint/fedora-review findings) to FILE")
    group.add_argument("--no-review", action="store_true",
                       help="skip rpmlint and fedora-review after a successful build")
    group.add_argument("--no-fedora-review", action="store_true",
                       help="run rpmlint but not fedora-review (which takes a few "
                            "minutes)")


# The current run's summary (reset by main; written with --report).
REPORT = Report()


def _session_repos(session: Session, args) -> list[ExtraRepo] | None:
    """Repositories saved in the session plus any given now; None on error.

    Earlier sessions used as repositories are re-indexed every time, so the
    latest successful build of the package below in the stack is used."""
    repos: list[ExtraRepo] = []
    wanted = list(getattr(args, "addrepo", []) or [])
    try:
        for saved in (ExtraRepo(**d) for d in session.data.get("repos", [])):
            repos.append(resolve_repo(saved.source, len(repos) + 1)
                         if saved.session else saved)
        wanted += [copr_url(c, args.mock_root) for c in getattr(args, "copr", []) or []]
        for arg in wanted:
            if any(source_key(arg) in (r.source, r.url) for r in repos):
                continue
            repo = resolve_repo(arg, len(repos) + 1)
            repos.append(repo)
            log(f"Using extra repository {repo.label}")
    except RepoError as e:
        log(f"error: {e}")
        return None
    session.data["repos"] = [r.to_json() for r in repos]
    session.save()
    return repos


def _saved_repos(session: Session) -> list[ExtraRepo]:
    return [ExtraRepo(**d) for d in session.data.get("repos", [])]


def _stdin_is_tty() -> bool:
    return sys.stdin.isatty()


def main(argv: list[str] | None = None) -> int:
    global REPORT
    args = build_parser().parse_args(argv)
    REPORT = Report(command=args.command)
    if not getattr(args, "non_interactive", False) and not _stdin_is_tty():
        log("error: standard input is not a terminal, so src2spec can't ask questions; "
            "pass -y/--non-interactive to accept detected values")
        rc = EXIT_FAILED
    else:
        try:
            rc = args.func(args)
        except (AcquireError, PromptError, MockError) as e:
            log(f"error: {e}")
            rc = EXIT_FAILED
        except KeyboardInterrupt:
            log("\ninterrupted")
            rc = 130
    if getattr(args, "report", None):
        REPORT.write(args.report, rc)
    return rc


# --------------------------------------------------------------------------

def _guess_name(source: str) -> str:
    if is_archive_name(source):
        return _name_from_archive(source_filename(source) if "://" in source
                                  else Path(source).name)
    if "://" in source or source.startswith("git@"):
        return repo_name_from_url(source)
    return Path(source).expanduser().resolve().name


def cmd_new(args: argparse.Namespace) -> int:
    outdir = (args.outdir or Path.cwd() / (args.name or _guess_name(args.source))).resolve()
    session = None
    if (outdir / STATE_DIR / STATE_FILE).exists() and not args.force:
        session = Session.load(outdir)
        if "render" in session.stages_done:
            log(f"error: {outdir} already has a spec from src2spec; continue with "
                f"`src2spec build` or `src2spec review`, or use --force to start over")
            return 1
        if session.data.get("source") not in (None, args.source):
            log(f"error: {outdir} holds a session for {session.data['source']}; use "
                "--force to start over")
            return 1
        log(f"Resuming the unfinished session in {outdir}")
    elif (outdir / STATE_DIR).exists():
        if not args.force:
            log(f"error: {outdir} already contains a src2spec session; use --force to "
                "start over")
            return 1
        shutil.rmtree(outdir / STATE_DIR)
    if session is None:
        session = Session(outdir=outdir)
    REPORT.outdir = str(outdir)
    facts = session.facts
    for key, value in (("name", args.name), ("version", args.pkg_version),
                       ("summary", args.summary), ("license", args.license),
                       ("url", args.url), ("build_system", args.build_system),
                       ("description", args.description)):
        if value:
            facts.set_user(key, value, source="command line")
    if args.description_file:
        try:
            text = args.description_file.read_text().strip()
        except OSError as e:
            log(f"error: can't read {args.description_file}: {e}")
            return 1
        facts.set_user("description", text, source=str(args.description_file))
    session.data["autospec"] = not args.no_autospec
    session.data["source"] = args.source
    session.save()
    repos = _session_repos(session, args)
    if repos is None:
        return 1

    # 1. Acquire (reused when resuming)
    prev = session.data.get("acquired")
    if "acquire" in session.stages_done and prev and Path(prev["tree"]).is_dir():
        acq = Acquired.from_json(prev)
        log(f"Using the sources fetched earlier: {acq.tree}")
    else:
        acq = acquire(args.source, session.state_dir, tag=args.tag, log=log)
    session.data["acquired"] = acq.to_json()
    tree = Path(acq.tree)
    if acq.project_url:
        facts.propose("url", acq.project_url, "repository URL", C.HIGH)
    if acq.version and acq.kind == "git":
        src = "snapshot of default branch" if acq.commit else "release tag"
        facts.propose("version", acq.version, src, C.HIGH)
    elif acq.version:
        # Archive and directory names are a decent hint, below build-file metadata.
        src = acq.version_source or "archive name"
        if acq.version_conflict:
            facts.propose("version", acq.version, f"{src} ({acq.version_conflict})", C.LOW)
        else:
            facts.propose("version", acq.version, src, C.MEDIUM)
    facts.propose("name", acq.name_hint, "source location", C.LOW)
    session.mark_done("acquire")

    # 2. Detect
    detections = detect_build_systems(tree)
    if detections:
        best = detections[0]
        # Competing build systems are the user's call (e.g. a native library with a
        # top-level pyproject.toml for its bindings); -y takes the top score.
        conf = C.HIGH if len(detections) == 1 else C.LOW
        facts.propose("build_system", best.name, best.reason, conf)
    metadata.gather(tree, facts, detections)
    _check_version_agreement(facts, detections, acq)
    _check_name_agreement(facts, acq)
    session.mark_done("detect")
    prompter = Prompter(interactive=not args.non_interactive, review_all=args.review_all)

    # 2b. Would a registry-specific generator fit better?
    if not args.no_registry_check and session.data.get("registry_choice") != "continue":
        rc = _registry_handoff(session, acq, tree, prompter, args)
        if rc is not None:
            return rc

    # 2c. Per-file license scan
    scan = None
    if not args.no_license_scan:
        scan = _license_scan(session, tree, args.mock_root)

    # 3. Confirm (answers are saved even if interrupted, for resuming)
    def fedora_check(name: str) -> bool:
        if args.no_fedora_check or session.data.get("fedora_ack") == name:
            return True
        if not _fedora_check(name, facts.value("url") or acq.project_url, prompter):
            return False
        session.data["fedora_ack"] = name
        return True
    try:
        det = _confirm(facts, prompter, detections, fedora_check, scan)
    finally:
        session.save()
    if det is None:
        log("Stopped; no spec written.")
        REPORT.stopped_reason = "Fedora already has this package or a review request"
        return EXIT_STOPPED
    session.mark_done("confirm")

    # 4. Render
    for note in det.notes:
        log(f"  note: {note}")
    resolver = _make_resolver(session, args.mock_root, args.no_resolve, repos)
    disabled_before = list(_build_args(det))
    _resolve_buildrequires(det, resolver, prompter)
    _review_buildrequires(det, prompter, disabled_before)
    for entry in REPORT.unavailable:
        if entry["action"] == "option disabled" and entry["option"] not in _build_args(det):
            entry.update(action="none", option=None)    # the user kept the option
    session.data["unavailable"] = REPORT.unavailable
    ctx = _make_context(session, acq, det, tree)
    spec_path = outdir / f"{facts.value('name')}.spec"
    spec_path.write_text(render(ctx))
    session.data["spec"] = spec_path.name
    session.mark_done("render")
    REPORT.spec = str(spec_path)

    log(f"\nWrote {spec_path}")
    log(f"Sources are in {outdir}")
    if args.no_build:
        log(f"Next: src2spec build {outdir}")
        return 0
    if not prompter.yes_no("Build in mock now?", default=True):
        log(f"Later: src2spec build {outdir}")
        return 0
    return run_build(session, prompter, args)


def _registry_handoff(session: Session, acq: Acquired, tree: Path, prompter: Prompter,
                      args) -> int | None:
    """Offer a registry generator; return an exit code to stop, None to continue."""
    matches = find_registry_matches(tree, acq.project_url, acq.version,
                                    autospec=not args.no_autospec)
    strong = [m for m in matches if m.same_repo]
    for m in matches:
        if not m.same_repo:
            log(f"  note: {m.registry} has a project named {m.name!r} ({m.registry_url}), "
                "but its metadata doesn't point at this repository; it may be unrelated")
    if not strong:
        return None
    m = strong[0]
    cmd = " ".join(m.command)
    log(f"\nThis project is published on {m.registry} as {m.name!r} ({m.registry_url}).")
    log(f"Fedora packages it with {m.tool}, which knows that ecosystem's conventions:")
    log(f"  {cmd}")
    if m.latest and acq.version and m.latest != acq.version:
        log(f"  ({m.registry}'s latest version is {m.latest}; src2spec found {acq.version})")
    if not args.no_fedora_check and m.fedora_name:
        status = check_fedora(m.fedora_name, acq.project_url)
        for line in status.describe():
            log(f"  note: {line}")
    installed = shutil.which(m.tool) is not None
    if not installed:
        log(f"  {m.tool} is not installed: sudo dnf install {m.tool_package}")
    REPORT.handoff = {"registry": m.registry, "name": m.name, "tool": m.tool,
                      "command": m.command, "registry_url": m.registry_url}
    if not prompter.interactive:
        log("Not writing a spec with src2spec; use the command above, or pass "
            "--no-registry-check to continue anyway.")
        REPORT.stopped_reason = f"published on {m.registry}; use {m.tool}"
        return EXIT_STOPPED
    options = ([("r", f"run {m.tool} now, in {session.outdir}")] if installed else []) + \
        [("c", "continue with src2spec anyway"), ("q", "quit")]
    choice = prompter.choose("What would you like to do?", options,
                             default="r" if installed else "q")
    if choice == "c":
        session.data["registry_choice"] = "continue"
        session.save()
        REPORT.handoff = None
        return None
    if choice == "q":
        REPORT.stopped_reason = f"published on {m.registry}; quit at the handoff prompt"
        return EXIT_STOPPED
    session.outdir.mkdir(parents=True, exist_ok=True)
    log(f"Running: {cmd}")
    rc = subprocess.run(m.command, cwd=session.outdir).returncode
    session.data["registry_choice"] = f"ran {m.tool} (exit {rc})"
    session.save()
    if rc == 0:
        log(f"\n{m.tool} finished; its output is in {session.outdir}.")
    else:
        log(f"\n{m.tool} exited with status {rc}.")
    return rc


def _fedora_check(name: str, project_url: str | None, prompter: Prompter) -> bool:
    """Warn if Fedora has (or is reviewing) this package; False to stop."""
    log("  Checking Fedora for an existing package or review request...")
    status = check_fedora(name, project_url)
    if not status.anything:
        return True
    for line in status.describe():
        log(f"  warning: {line}")
    REPORT.fedora_status = status.describe()
    if not (status.packaged or status.reviews):
        return True          # only retired: worth knowing, not a reason to stop
    if not prompter.interactive:
        log("  continuing because of --non-interactive")
        return True
    return prompter.yes_no("Continue writing a new spec anyway?", default=False)


def _confirm(facts, prompter: Prompter, detections, fedora_check=None, scan=None):
    """Confirm facts; returns the chosen Detection, or None if the user stopped."""
    log("\nPackage information:")
    detected = [d.name for d in detections]
    if len(detections) > 1:
        log("  Several build systems were found:")
        for d in detections:
            log(f"    {d.name:<10} {d.reason}")
    build_system = prompter.confirm_fact(
        facts, "build_system", "Build system",
        choices=detected or available_names())
    if build_system not in detected:
        raise PromptError(
            f"no supported build system found in the source (supported so far: "
            f"{', '.join(available_names())})")
    det = next(d for d in detections if d.name == build_system)
    if build_system == "python":
        _confirm_python_layout(facts, prompter, det)
    if build_system == "qmake":
        _confirm_qt_version(facts, prompter, det)
    if build_system == "scripts":
        _confirm_scripts(facts, prompter, det)
    name = prompter.confirm_fact(facts, "name", "Name", validate=_validate_name)
    if fedora_check is not None and not fedora_check(name):
        return None
    prompter.confirm_fact(facts, "version", "Version", validate=_validate_version)
    summary = prompter.confirm_fact(facts, "summary", "Summary",
                                    validate=_validate_summary)
    tidy, warnings = metadata.tidy_summary(summary, name)
    if tidy != summary:
        why = ("tidied for Fedora (capitalized; no trailing period, leading name or "
               "article; at most 79 characters)")
        chosen = prompter.offer("Summary", summary, tidy, why, validate=_validate_summary)
        source = facts.get("summary").source
        facts.set_user("summary", chosen,
                       source=f"{source}, tidied" if chosen == tidy else "user")
    for w in warnings:
        log(f"  warning: {w}")
    if scan is not None:
        _show_license_scan(scan, facts)
    _flag_invalid_license(facts)
    license_expr = prompter.confirm_fact(facts, "license", "License (SPDX)",
                                         validate=licenses.first_error)
    for problem in licenses.check(license_expr):
        log(f"  {problem.severity}: {problem.message}")
    if licenses.license_validate(license_expr) is False:
        log("  warning: license-validate (which fedora-review uses) rejects this "
            "expression")
    prompter.confirm_fact(facts, "url", "URL")
    prompter.confirm_fact(facts, "description", "Description", multiline=True)
    return det


def _load_session(outdir: Path) -> Session | None:
    outdir = outdir.resolve()
    if not (outdir / STATE_DIR / STATE_FILE).is_file():
        log(f"error: {outdir} is not a src2spec session directory")
        return None
    session = Session.load(outdir)
    REPORT.outdir = str(outdir)
    REPORT.unavailable = session.data.setdefault("unavailable", [])
    if "spec" in session.data:
        REPORT.spec = str(outdir / session.data["spec"])
    if "spec" not in session.data:
        log(f"error: no spec was written in {outdir} yet; finish `src2spec new` first "
            "(running it again resumes the session)")
        return None
    return session


def cmd_build(args: argparse.Namespace) -> int:
    session = _load_session(args.outdir)
    if session is None or _session_repos(session, args) is None:
        return 1
    prompter = Prompter(interactive=not args.non_interactive, review_all=args.review_all)
    return run_build(session, prompter, args)


def cmd_review(args: argparse.Namespace) -> int:
    session = _load_session(args.outdir)
    if session is None or _session_repos(session, args) is None:
        return 1
    prompter = Prompter(interactive=not args.non_interactive, review_all=args.review_all)
    last = next((b for b in reversed(session.data.get("builds", []))
                 if b["outcome"] == Outcome.SUCCESS.value), None)
    if last is None or not Path(last["resultdir"]).is_dir():
        log("No successful build to review; run `src2spec build` first.")
        return 1
    from .mock import BuildResult
    result = BuildResult.from_resultdir(Path(last["resultdir"]))
    changed = run_review(session, result, prompter, args)
    if changed:
        log("The spec changed; rebuilding to check the fixes.")
        return run_build(session, prompter, args)
    return 0


def _next_resultdir(session: Session) -> Path:
    base = session.state_dir / "mock"
    n = 1 + max((int(p.name) for p in base.glob("[0-9]*") if p.name.isdigit()),
                default=0)
    return base / str(n)


def _make_resolver(session: Session, root: str, no_resolve: bool, repos) -> Resolver:
    """Look dependencies up in the repositories the mock config builds from
    (plus the extra ones), so the answers match the build; Rawhide when the
    config can't be read."""
    if no_resolve:
        return Resolver(available=False, extra_repos=repos)
    base = mock_repos(root, session.state_dir / "repos") if shutil.which("mock") else None
    if base is None and root != DEFAULT_ROOT:
        log(f"  note: couldn't read the repositories of mock config {root}; looking up "
            "dependencies in Rawhide instead")
    return Resolver(extra_repos=repos, base=base)


def _record(session: Session, result, nocheck: bool) -> None:
    REPORT.record_build(result, nocheck)
    session.data.setdefault("builds", []).append({
        "resultdir": str(result.resultdir), "outcome": result.outcome.value,
        "nocheck": nocheck})
    session.save()


def run_build(session: Session, prompter: Prompter, args) -> int:
    """Build until mock succeeds, then review; rebuild while the review fixes things."""
    for _ in range(3):
        rc, result = _build_loop(session, prompter, root=args.mock_root,
                                 max_iterations=args.max_iterations,
                                 no_resolve=args.no_resolve)
        session.save()      # dependencies found unavailable on the way
        if rc != 0 or args.no_review:
            return rc
        if not run_review(session, result, prompter, args):
            return 0
        log("\nRebuilding with the review fixes.")
    log("The review keeps finding things to fix; stopping here.")
    return 0


def _build_loop(session: Session, prompter: Prompter, *, root: str,
                max_iterations: int, no_resolve: bool = False):
    """Build with --nocheck, harvesting unpackaged files until the build succeeds;
    then build again with %check if the spec has one. Returns (rc, last result)."""
    spec = session.outdir / session.data["spec"]
    name = session.facts.value("name")
    repos = _saved_repos(session)
    runner = MockRunner(root=root, log=log, addrepos=[r.mock_arg for r in repos])
    runner.check_available()
    resolver = _make_resolver(session, root, no_resolve, repos)
    tried: list[str] = session.data.setdefault("tried_buildrequires", [])
    # Unavailable dependencies go to the report and the session alike.
    REPORT.unavailable = session.data.setdefault("unavailable", REPORT.unavailable)

    for attempt in range(1, max_iterations + 1):
        result = runner.build(spec, session.sources_dir, _next_resultdir(session),
                              nocheck=True, keep_buildroot=True)
        _record(session, result, nocheck=True)
        if result.outcome is Outcome.SUCCESS:
            if _fix_doc_conflict(result, spec, prompter):
                log("Rebuilding to collect the documentation.")
                continue
            if _harvest_round(session, spec, name, result, runner, resolver,
                              prompter) == "applied":
                log(f"Updated {spec.name}; rebuilding.")
                continue
            log("Build succeeded.")
            remove_todo(spec)
            # Missing dependencies an earlier build stopped on are resolved now.
            REPORT.unavailable[:] = [e for e in REPORT.unavailable
                                     if not (e["action"] == "none"
                                             and e["origin"] in ("build log", "buildroot"))]
            break
        if result.outcome is Outcome.UNPACKAGED:
            _fix_doc_conflict(result, spec, prompter)
            if _harvest_round(session, spec, name, result, runner, resolver,
                              prompter) != "applied":
                log(f"Spec left unchanged; see {result.build_log}")
                return 1, result
            log(f"Updated {spec.name}; rebuilding.")
            continue
        if result.outcome is Outcome.DEPS_UNRESOLVED:
            log("\nThese BuildRequires could not be installed in the buildroot:")
            drop = prompter.review_list("Remove them from the spec and rebuild?",
                                        result.unresolved)
            for br in result.unresolved:
                REPORT.note_unavailable(br, "buildroot", "No match for argument",
                                        "removed" if br in (drop or []) else "none")
            if drop:
                removed = remove_buildrequires(spec, drop)
                if removed:
                    log(f"Removed {', '.join(removed)}; rebuilding.")
                    continue
            log(f"Correct them in {spec} and run `src2spec build` again.")
            return 1, result
        if result.outcome is Outcome.NO_DEBUGINFO:
            before = spec.read_text()
            if disable_debuginfo(spec):
                log("\nThe build installs nothing compiled (e.g. a header-only library), "
                    "so there is no debuginfo; adding %global debug_package %{nil}.")
                if prompter.review_change(spec, before, "Disable debuginfo and rebuild?",
                                          routine=True):
                    continue
                return 1, result
            log(f"\nrpm found no debug sources even with debuginfo disabled; see "
                f"{result.build_log}")
            return 1, result
        if result.outcome is Outcome.MISSING_FILES:
            log("\n%files lists paths that were not installed:")
            for p in result.missing:
                log(f"  {p}")
            log(f"Fix %files in {spec} and run `src2spec build` again.")
            return 1, result
        log(f"\nBuild failed (attempt {attempt}). Last lines of the log:\n")
        log(result.log_tail())
        log(f"\nFull logs: {result.resultdir}")
        if _suggest_from_log(result, spec, Path(session.data["acquired"]["tree"]),
                             resolver, prompter, tried,
                             session.facts.value("build_system", "")):
            session.save()
            continue
        return 1, result
    else:
        log(f"Giving up after {max_iterations} builds; see {result.resultdir}")
        return 1, result

    if not has_check(spec):
        log("The spec has no %check section; consider adding tests.")
        return _report_success(result), result
    log("Running the build again with %check.")
    tree = Path(session.data["acquired"]["tree"])
    for _ in range(max_iterations):
        result = runner.build(spec, session.sources_dir, _next_resultdir(session))
        _record(session, result, nocheck=False)
        if result.outcome is Outcome.SUCCESS:
            return _report_success(result), result
        log("\n%check failed. Last lines of the log:\n")
        log(result.log_tail())
        log(f"\nFull logs: {result.resultdir}")
        if _suggest_from_log(result, spec, tree, resolver, prompter, tried,
                             session.facts.value("build_system", "")):
            session.save()
            continue
        if not _handle_test_failures(result, spec, prompter):
            return 1, result
        log("Rebuilding with %check.")
    log(f"Giving up after {max_iterations} builds; see {result.resultdir}")
    return 1, result


def run_review(session: Session, result, prompter: Prompter, args) -> bool:
    """rpmlint, then fedora-review; True if the spec changed and needs a rebuild."""
    spec = session.outdir / session.data["spec"]
    name = session.facts.value("name")
    rpmlintrc = session.outdir / f"{name}.rpmlintrc"
    built = [p for p in [result.srpm, *result.rpms] if p]
    lint = rv.run_rpmlint([spec, *built], rpmlintrc)
    if lint is None:
        log("rpmlint is not installed; skipping the review (dnf install rpmlint).")
        return False
    findings = lint.findings
    log(f"\nrpmlint: {len(findings)} finding(s).")
    for p in lint.problems:
        log(f"  warning: {p}; check the output by running rpmlint yourself")
    ctx = rv.FixContext(spec=spec, name=name,
                        build_system=session.facts.value("build_system", ""),
                        prompter=prompter, rpmlintrc=rpmlintrc)
    before = spec.read_text()
    report = rv.apply_rules(findings, ctx)
    for advice, fs in report.fixed:
        log(f"  fixed: {advice}")
        for f in fs[:5]:
            log(f"    {f}")
    for check, advice, fs in report.advice:
        log(f"  {check}: {advice}" if advice else f"  {check}")
        for f in fs[:5]:
            log(f"    {f}")
        if len(fs) > 5:
            log(f"    ... and {len(fs) - 5} more")
    REPORT.rpmlint = {
        "problems": lint.problems,
        "fixed": [{"advice": a, "findings": [str(f) for f in fs]} for a, fs in report.fixed],
        "remaining": [{"check": c, "advice": a, "findings": [str(f) for f in fs]}
                      for c, a, fs in report.advice],
        "ignored": len(report.ignored),
    }
    if report.rebuild and spec.read_text() != before:
        return prompter.review_change(spec, before, "Keep these changes and rebuild?")
    session.data["reviewed"] = str(result.resultdir)
    session.save()
    if args.no_fedora_review:
        return False
    out = rv.run_fedora_review(name, spec, built, session.state_dir / "review",
                               args.mock_root, log,
                               addrepos=[r.mock_arg for r in _saved_repos(session)])
    if out is None:
        log("fedora-review is not installed; skipping it (dnf install fedora-review).")
        return False
    items, report_path = out
    failures = rv.review_failures(items)
    pending = sum(1 for i in items if i.result == "pending")
    REPORT.fedora_review = {
        "failed": [{"name": i.name, "text": i.text, "note": i.note} for i in failures],
        "pending": pending, "report": str(report_path)}
    if failures:
        log(f"\nfedora-review: {len(failures)} failed check(s):")
        for item in failures:
            log(f"  [!] {item.text}")
            if item.note:
                log(f"      {item.note}")
    else:
        log("\nfedora-review: no failed checks.")
    if pending:
        log(f"  {pending} item(s) need a manual check; see {report_path}")
    return False


def _handle_test_failures(result, spec: Path, prompter: Prompter) -> bool:
    """Offer to skip/ignore/disable failing tests; True if the spec was changed."""
    text = result.build_log.read_text(errors="replace") if result.build_log.is_file() else ""
    failures = failed_tests(text)
    if failures is None:
        return _handle_network_tests(text, spec, prompter)
    shown = failures.names[:15]
    log(f"\n{len(failures.names)} {failures.framework} test(s) failed:")
    for n in shown:
        log(f"  {n}")
    if len(failures.names) > len(shown):
        log(f"  ... and {len(failures.names) - len(shown)} more")
    options = []
    if failures.framework in ("ctest", "pytest"):
        options.append(("s", "skip only these tests"))
    options += [("i", "run the tests but ignore failures"),
                ("d", "disable the tests"),
                ("n", "leave the spec unchanged")]
    choice = prompter.choose("How should the spec handle these failures? Fedora "
                             "reviewers expect a justification for any of them.",
                             options, default="n")
    if choice == "n":
        return False
    reason = None
    while not reason:
        reason = prompter.ask_text("Justification (goes into a spec comment)")
        if reason is None and not prompter.interactive:
            return False
    before = spec.read_text()
    if choice == "s":
        changed = skip_tests(spec, failures.framework, failures.names, reason)
    elif choice == "i":
        changed = ignore_test_failures(spec, reason)
    else:
        changed = disable_tests(spec, reason)
    return changed and prompter.review_change(spec, before, "Keep this change and rebuild?",
                                              routine=True)


def _handle_network_tests(text: str, spec: Path, prompter: Prompter) -> bool:
    evidence = network_failure(text)
    if evidence is None:
        return False
    log("\nThe tests try to use the network, which Fedora builds don't allow:")
    log(f"  {evidence}")
    choice = prompter.choose("How should the spec handle this?",
                             [("d", "disable the tests"),
                              ("n", "leave the spec unchanged (patch the tests yourself)")],
                             default="d")
    if choice == "n":
        return False
    reason = (prompter.ask_text("Justification [tests require network access]")
              or "tests require network access")
    before = spec.read_text()
    if disable_tests(spec, reason):
        log(f"Disabling %check: {reason}")
        return prompter.review_change(spec, before, "Keep this change and rebuild?",
                                      routine=True)
    log("Could not find the test command in %check; edit the spec by hand.")
    return False


def _suggest_from_log(result, spec: Path, tree: Path, resolver: Resolver,
                      prompter: Prompter, tried: list[str], build_system: str = "") -> bool:
    """Offer BuildRequires for missing dependencies found in the log; True if added."""
    text = result.build_log.read_text(errors="replace") if result.build_log.is_file() else ""
    existing = set(buildrequires(spec))
    proposals: list[tuple[str, str]] = []
    unavailable: list[tuple[Want, str]] = []
    for finding in analyze(text):
        br, why = resolve_want(finding.want, resolver)
        if br and br not in existing and br not in tried and \
                br not in (p[0] for p in proposals):
            proposals.append((br, finding.evidence))
        elif not br and "toolchain" not in why:
            unavailable.append((finding.want, finding.evidence))
    if not proposals and unavailable and _disable_from_log(spec, tree, build_system,
                                                            unavailable, prompter, tried):
        return True
    if not proposals:
        for want, evidence in unavailable:
            REPORT.note_unavailable(" or ".join(want.names), "build log", evidence[:200],
                                    "none")
            log(f"\nMissing dependency {' or '.join(want.names)} is not in "
                f"{resolver.describe()}")
            log(f"    from: {evidence[:100]}")
        if unavailable:
            log("Build it first (then pass its repository or session with --addrepo), "
                "disable it with a build option, or patch it out.")
        return False
    log("\nThe log suggests missing build dependencies:")
    for br, evidence in proposals:
        log(f"  BuildRequires: {br}")
        log(f"      from: {evidence[:100]}")
    chosen = prompter.review_list("Add them to the spec and rebuild?",
                                  [br for br, _ in proposals], show=False)
    if not chosen:
        return False
    # Remember rejected suggestions too, so the next failure doesn't repeat them.
    tried.extend(br for br, _ in proposals if br not in chosen)
    added = add_buildrequires(spec, chosen)
    tried.extend(added)
    return bool(added)


# Build systems whose dependencies can be switched off with an option:
# name -> (Detection.extra key for the arguments, the %macro that takes them,
# how messages name the options).
_BUILD_ARGS = {"meson": ("meson_args", "meson", "Meson"),
               "cmake": ("cmake_args", "cmake", "CMake"),
               "autotools": ("configure_args", "configure", "configure")}


def _build_args(det) -> list[str]:
    return det.extra.get(_BUILD_ARGS[det.name][0], []) if det.name in _BUILD_ARGS else []


def _disable_arg(det, option: str) -> str | None:
    """-Dfoo=disabled (Meson), -DFOO=OFF (CMake), --without-foo (configure)."""
    from .detect.buildsys import autotools, cmake, meson
    if det.name == "meson":
        return meson.disable_arg(option, det.extra.get("option_types", {}))
    if det.name == "cmake":
        return cmake.disable_arg(option)
    if det.name == "autotools":
        return autotools.disable_arg(option)
    return None


def _option_for(det, want: Want) -> str | None:
    """The build option gating a dependency, from the detector's map."""
    options = det.extra.get("feature_options", {})
    for n in want.names:
        for key in (n, f"pkgconfig({n})", f"cmake({n})", f"{want.kind}:{n}"):
            if key in options:
                return options[key]
    return None


def _disable_from_log(spec: Path, tree: Path, build_system: str,
                      unavailable: list[tuple[Want, str]], prompter: Prompter,
                      tried: list[str]) -> bool:
    """For errors on unavailable dependencies, offer to disable the build option
    that pulls them in."""
    det = next((d for d in detect_build_systems(tree) if d.name == build_system), None)
    if det is None or det.name not in _BUILD_ARGS:
        return False
    _, macro, label = _BUILD_ARGS[det.name]
    for want, evidence in unavailable:
        opt = None
        if det.name == "meson":
            from .detect.buildsys.meson import option_for_error
            opt = option_for_error(tree, evidence)
        opt = opt or _option_for(det, want)
        if not opt:
            continue
        arg = _disable_arg(det, opt)
        if arg in tried:
            continue
        log(f"\n{' or '.join(want.names)} is not in the configured repositories; it is "
            f"controlled by the {label} option {opt!r}.")
        log(f"    from: {evidence[:100]}")
        before = spec.read_text()
        tried.append(arg)
        if add_macro_args(spec, macro, [arg]) and \
                prompter.review_change(spec, before, f"Add {arg} to %{macro} and rebuild?"):
            REPORT.note_unavailable(" or ".join(want.names), "build log", evidence[:200],
                                    "option disabled", arg)
            return True
    return False


def _fix_doc_conflict(result, spec: Path, prompter: Prompter) -> bool:
    """Upstream installs docs into %{_pkgdocdir} and the spec uses relative %doc."""
    from .mock import upstream_doc_installs
    from .spec.edit import move_docs_to_install, relative_docs
    log_text = result.build_log.read_text(errors="replace") if result.build_log.is_file() else ""
    installed = upstream_doc_installs(log_text)
    rel = relative_docs(spec)
    if not installed or not rel:
        return False
    keep = [d for d in rel if d.rsplit("/", 1)[-1] not in installed]
    before = spec.read_text()
    if move_docs_to_install(spec, keep):
        log("\nUpstream installs documentation into %{_pkgdocdir}, which a relative "
            "%doc would wipe; proposing to install the remaining docs in %install instead.")
        return prompter.review_change(spec, before, "Apply this change?")
    return False


def _harvest_round(session: Session, spec: Path, name: str, result, runner, resolver,
                   prompter: Prompter) -> str | None:
    """Propose %files entries for unpackaged files and unpackaged empty
    directories. Returns "applied", "rejected", or None when there's nothing
    to add. Empty directories that are rejected, or that other packages own,
    aren't considered again."""
    files_sub = session.data.get("files_sub")
    listed = listed_paths(spec)
    ignored = session.data.setdefault("ignored_empty_dirs", [])
    empties = [d for d in (runner.empty_dirs() or [])
               if d not in ignored and not listed.covers(d)
               and not (d + "/").startswith(DEBUG_DIRS)]
    if not result.unpackaged and not empties:
        return None
    owners = None
    if resolver.check_available():
        log("Checking which directories other packages own...")
        owners = resolver.dir_owners(ancestor_dirs(result.unpackaged, empties))
    if owners is None:
        log("  note: repository queries unavailable; owning only directories "
            "named after the package")
    else:
        # Other packages' directories (/etc, ...): never ours; don't look again.
        foreign = [d for d in empties if owned_elsewhere(d, owners, name)]
        if foreign:
            ignored.extend(foreign)
            session.save()
            empties = [d for d in empties if d not in foreign]
    if not result.unpackaged and not empties:
        return None
    h = harvest(result.unpackaged, name, owners=owners, listed=listed, empty_dirs=empties)
    if h.header_only and spec_ships_binaries(spec, files_sub):
        undo_header_only(h)
    if result.unpackaged:
        log(f"\n{len(result.unpackaged)} installed file(s) are not in %files.")
    if empties:
        log(f"\nThe build creates {len(empties)} empty director"
            f"{'y' if len(empties) == 1 else 'ies'} that rpm doesn't report: "
            + ", ".join(empties[:5]) + (", ..." if len(empties) > 5 else ""))
    log("Proposed changes:")
    for line in _describe_harvest(h):
        log(f"  {line}")
    for note in h.notes:
        log(f"  note: {note}")
    before = spec.read_text()
    apply_harvest(spec, h, name, files_sub=files_sub)
    if prompter.review_change(spec, before, "Apply these changes to the spec?"):
        return "applied"
    if not result.unpackaged:
        ignored.extend(empties)
        session.save()
        log("Leaving the empty directories out of the package.")
    return "rejected"


def _describe_harvest(h) -> list[str]:
    lines = [f"BuildRequires: {b}" for b in h.buildrequires]
    lines += [f"%install: {ln}" for ln in h.install_extra]
    lines += [f"%install: %find_lang {d}" for d in h.lang_domains]
    if h.header_only:
        lines.append("layout: header-only library (-devel only, Provides: %{name}-static"
                     + (", noarch)" if h.devel_noarch else ")"))
    lines += [f"Requires: {r}" + ("" if sub == "main" else f"  (in -{sub})")
              for sub, reqs in h.requires.items() for r in reqs]
    lines += [f"%files: {e}" for e in h.main]
    lines += [f"%files devel: {e}" for e in h.devel]
    lines += [f"%check: {ln}" for ln in h.check_lines]
    lines += [f"%{sec}: {ln}" for sec, lns in h.scriptlets.items() for ln in lns]
    return lines


def _report_success(result) -> int:
    log("\nBuild succeeded. Packages:")
    for rpm in [result.srpm, *result.rpms]:
        if rpm:
            log(f"  {rpm}")
    return 0


# BuildRequires that always exist; not worth a repository query.
_KNOWN_BRS = {"gcc", "gcc-c++", "make", "meson", "cmake", "autoconf", "automake",
              "libtool", "pkgconfig", "python3-devel", "byacc", "flex", "gettext"}


def _resolve_buildrequires(det, resolver: Resolver, prompter: Prompter | None = None) -> None:
    """Map wanted libraries/headers to packages and drop BRs that don't exist."""
    if not resolver.check_available():
        if det.wants:
            log("  note: repository queries unavailable; library/header checks were "
                "not mapped to packages")
        return
    where = resolver.describe()
    log(f"Checking BuildRequires against {where}...")
    options = det.extra.get("feature_options", {})
    for want in det.wants:
        br, why = resolve_want(want, resolver)
        if br and br not in det.buildrequires:
            det.buildrequires.append(br)
            log(f"  + {br}  ({want.origin}: {why})")
        elif not br and "toolchain" not in why:
            opt = options.get(f"{want.kind}:{want.names[0]}")
            if opt and _disable_option(det, opt):
                log(f"  - {want.origin} {want.names[0]}: {why}; disabling option {opt!r}")
                REPORT.note_unavailable(" or ".join(want.names), "detection", want.origin,
                                        "option disabled", _disable_arg(det, opt))
            else:
                log(f"  ? {want.origin} {' or '.join(want.names)}: {why}")
                REPORT.note_unavailable(" or ".join(want.names), "detection", want.origin,
                                        "none")
    missing = [br for br in det.buildrequires
               if br not in _KNOWN_BRS and resolver.exists(br) is False]
    if not missing:
        return
    # Not found anywhere src2spec can look: it may be built next in a stack, or
    # come from a repository the lookups don't know about. Keep it by default
    # when extra repositories are configured; plain Rawhide removes it.
    log(f"\nNothing in {where} provides these BuildRequires:")
    question = ("Keep them anyway? (Reject removes them, and disables the build "
                "options that need them)")
    default = "a" if resolver.extra_repos else "r"
    keep = (prompter.review_list(question, missing, default=default) if prompter
            else (missing if default == "a" else None)) or []
    for br in missing:
        if br in keep:
            REPORT.note_unavailable(br, "detection", "BuildRequires", "kept")
            continue
        det.buildrequires.remove(br)
        opt = options.get(br)
        if opt and _disable_option(det, opt):
            log(f"  - {br}  (removed; disabling option {opt!r})")
            REPORT.note_unavailable(br, "detection", "BuildRequires", "option disabled",
                                    _disable_arg(det, opt))
        else:
            log(f"  - {br}  (removed)")
            REPORT.note_unavailable(br, "detection", "BuildRequires", "removed")


def _review_buildrequires(det, prompter: Prompter, disabled_before: list[str]) -> None:
    """Let the user adjust build options disabled for unavailable dependencies,
    and (with --review-all) the BuildRequires list."""
    args = _build_args(det)
    new = [a for a in args if a not in disabled_before]
    if new:
        log(f"\nThese {_BUILD_ARGS[det.name][2]} options will be disabled because their "
            "dependencies aren't available:")
        keep = prompter.review_list("Disable them?", new) or []
        det.extra[_BUILD_ARGS[det.name][0]] = \
            [a for a in args if a not in new or a in keep] + [a for a in keep if a not in args]
    if prompter.review_all:
        log("\nBuildRequires:")
        chosen = prompter.review_list("BuildRequires", det.buildrequires,
                                      allow_reject=False)
        if chosen is not None:
            det.buildrequires = chosen


def _disable_option(det, option: str) -> bool:
    """Add the argument that disables a build option; True if it's there now."""
    arg = _disable_arg(det, option)
    if arg is None:
        return False
    args = det.extra.setdefault(_BUILD_ARGS[det.name][0], [])
    if arg not in args:
        args.append(arg)
    return True


def _confirm_python_layout(facts, prompter: Prompter, det) -> None:
    """Library -> python-foo SRPM with python3-foo subpackage; application -> foo."""
    if det.extra.get("has_scripts"):
        facts.propose("python_layout", "application", "declares console scripts", C.LOW)
    else:
        facts.propose("python_layout", "library", "no console scripts", C.HIGH)
    layout = prompter.confirm_fact(facts, "python_layout", "Python layout",
                                   choices=["library", "application"])
    dist = det.metadata.get("name") or facts.value("name")
    if layout == "library" and dist and not dist.startswith("python-"):
        facts.propose("name", f"python-{dist}", "Fedora Python naming guidelines",
                      C.HIGH)


def _confirm_qt_version(facts, prompter: Prompter, det) -> None:
    from .detect.buildsys.qmake import apply_qt_version
    hint, why = det.extra.get("qt_hint", (None, ""))
    if hint:
        facts.propose("qt_version", hint, why, C.MEDIUM)
    else:
        # Nothing in the .pro files says; Fedora prefers Qt 6 for new packages.
        facts.propose("qt_version", "6", "no version-specific modules; Qt 6 preferred",
                      C.LOW)
    major = prompter.confirm_fact(facts, "qt_version", "Qt major version",
                                  choices=["5", "6"])
    apply_qt_version(det, major)


def _confirm_scripts(facts, prompter: Prompter, det) -> None:
    """Which files go to %{_bindir} is a guess: confirm or edit the list."""
    facts.propose("scripts", "\n".join(det.extra["scripts"]),
                  "files with a #! line (helpers like install.sh skipped)", C.LOW)
    value = prompter.confirm_fact(facts, "scripts", "Scripts to install in %{_bindir} "
                                  "(one per line)", multiline=True)
    chosen = [ln.strip() for ln in value.splitlines() if ln.strip()]
    det.extra["scripts"] = chosen
    det.extra["python_scripts"] = [p for p in det.extra.get("python_scripts", [])
                                   if p in chosen]
    if not det.extra["python_scripts"] and "python3-devel" in det.buildrequires:
        det.buildrequires.remove("python3-devel")


def _license_scan(session: Session, tree: Path, root: str):
    """Scan per-file licenses (cached in the session); returns a ScanSummary or None.

    A scan result that differs from the detected license replaces it at LOW
    confidence, so the user decides; values given on the command line or
    confirmed earlier are kept.
    """
    out = session.state_dir / "scancode.json"
    if out.is_file():
        try:
            data = json.loads(out.read_text())
        except ValueError:
            data = None
    else:
        data = None
    if data is None:
        log("\nScanning file licenses with scancode in a mock chroot "
            "(--no-license-scan skips this)")
        try:
            data = licscan.run_scancode(tree, root, out, log)
        except licscan.ScanError as e:
            log(f"  warning: license scan skipped: {e}")
            return None
    summary = licscan.summarize(licscan.parse_scancode(data))
    summary.texts = [(m.spdx, m.file) for m in detect_licenses(tree)]
    REPORT.license_scan = summary.to_json()
    expr = summary.expression
    session.data["license_scan"] = {"expression": expr, "comment": summary.comment_lines()}
    facts = session.facts
    current = facts.get("license")
    if expr and (current is None or current.value != expr):
        src = "scancode, per-file"
        if current is not None and current.value:
            src += f" (detected earlier: {current.value})"
        facts.replace("license", expr, src, C.LOW)
    return summary


def _show_license_scan(scan, facts) -> None:
    log(f"\n  License scan ({sum(len(g.files) for g in scan.groups) + len(scan.unlicensed)} "
        f"files that are likely installed; {sum(scan.excluded.values())} left out):")
    for g in scan.groups:
        log(f"    {len(g.files):>5}  {g.expression}  ({g.where()})")
    if scan.excluded:
        log("    left out: " + ", ".join(f"{reason} ({n})" for reason, n
                                        in sorted(scan.excluded.items())))
    for finding in licscan.findings(scan, scan.texts, licenses.check):
        log(f"  note: {finding}")
    current = facts.get("license")
    if current is not None and scan.expression and current.value != scan.expression:
        log(f"  note: the scan suggests {scan.expression}; keeping {current.value} "
            f"({current.source})")


def _flag_invalid_license(facts) -> None:
    """Make sure a detected license that fails validation is shown to the user."""
    f = facts.get("license")
    if f is None or f.confidence >= C.USER:
        return
    err = licenses.first_error(f.value)
    if not err:
        return
    suggestion = licenses.suggest(f.value)
    if suggestion and not licenses.first_error(suggestion):
        facts.replace("license", suggestion,
                      f"{f.source}, converted from {f.value!r}", C.LOW)
    else:
        f.confidence = min(f.confidence, C.LOW)
        f.source += f" ({err})"


def _check_name_agreement(facts, acq: Acquired) -> None:
    """Prefer 'libfoo' (repository/tarball) over a declared project name 'foo'."""
    f, hint = facts.get("name"), acq.name_hint
    if f is None or hint is None or f.confidence >= C.USER or f.value == hint:
        return
    def norm(n: str) -> str:
        return re.sub(r"[-_.]+", "-", n).lower()
    if norm(hint) == norm(f.value):
        # Same name modulo case/punctuation: prefer the Fedora-style spelling
        # (lowercase, dashes); on a tie keep the declared one.
        def style(n: str) -> int:
            return 2 * (n == n.lower()) + ("_" not in n)
        if style(hint) > style(f.value):
            facts.replace("name", hint, f"source location (build files say {f.value!r})",
                          C.MEDIUM)
        return
    if norm(hint) == "lib" + norm(f.value):
        facts.replace("name", hint, f"source location (build files say {f.value!r})",
                      C.MEDIUM)
    elif hint.lower() != f.value.lower():
        f.confidence = min(f.confidence, C.LOW)
        f.source += f" (source is named {hint!r})"


def _check_version_agreement(facts, detections, acq: Acquired) -> None:
    """Warn and lower confidence when tag and build files disagree on version."""
    if not acq.version or acq.commit:
        return
    found = acq.upstream_version or acq.version
    where = "the release tag" if acq.kind == "git" else (acq.version_source or "archive name")
    for det in detections:
        declared = det.metadata.get("version")
        if declared and declared not in (found, acq.version):
            f = facts.get("version")
            if f and f.confidence < C.USER:
                f.confidence = C.LOW
                f.source += f" ({det.name} declares {declared}, {where} says {found})"


def _make_context(session: Session, acq: Acquired, det, tree: Path) -> SpecContext:
    facts = session.facts
    name, version = facts.value("name"), facts.value("version")
    globals_: list[tuple[str, str]] = []
    version_field = version
    macros = {"name": name, "version": version, "url": facts.value("url") or ""}

    if acq.commit:
        globals_ += [("commit", acq.commit),
                     ("shortcommit", "%(c=%{commit}; echo ${c:0:7})"),
                     ("commitdate", acq.snapshot_date)]
        version_field = "0^%{commitdate}git%{shortcommit}"
        macros |= {"commit": acq.commit, "shortcommit": acq.commit[:7]}
    if acq.upstream_version:
        globals_.append(("upstream_version", acq.upstream_version))
        macros["upstream_version"] = acq.upstream_version

    source0 = _finalize_source0(session, acq, macros)
    setup_dir = _macroize_setup_dir(acq, name, version)

    doc_files = sorted(p.name for p in tree.iterdir()
                       if p.is_file() and DOC_FILE_RE.match(p.name))
    autospec = session.data.get("autospec", True)
    bs = dict(det.extra)
    files_header, files_sub, license_in_files = "%files", None, True
    if det.name == "python":
        bs["library"] = facts.value("python_layout") == "library"
        dist = det.metadata.get("name") or name
        bs["binary"] = f"python3-{dist}"
        names = bs.get("import_names") or []
        bs["save_names"] = " ".join(names) if names else "'*'"
        files_sub = f"-n {bs['binary']}" if bs["library"] else None
        files_header = "%files " + (f"{files_sub} " if files_sub else "") + \
            "-f %{pyproject_files}"
        # %pyproject_save_files -l puts the license files in %{pyproject_files}.
        license_in_files = not facts.value("license_files")
    session.data["files_sub"] = files_sub
    # Explain a multi-license tag, unless the user chose a different expression.
    scan = session.data.get("license_scan") or {}
    license_comment = scan.get("comment", []) \
        if scan.get("expression") == facts.value("license") else []
    return SpecContext(
        name=name, version=version_field, summary=facts.value("summary"),
        license=facts.value("license"), url=facts.value("url") or "",
        source0=source0, description=facts.value("description"),
        build_system=det.name, buildrequires=det.buildrequires,
        license_files=facts.value("license_files", []), doc_files=doc_files,
        has_tests=det.has_tests, noarch=det.arch_independent, globals=globals_,
        setup_dir=setup_dir, tarbomb=acq.setup_dir is None and acq.kind != "local-dir",
        autospec=autospec, packager="" if autospec else default_packager(),
        bs=bs, files_header=files_header, license_in_files=license_in_files,
        license_comment=license_comment)


def _finalize_source0(session: Session, acq: Acquired, macros: dict[str, str]) -> str:
    """Return the Source0 template and place the archive where rpmbuild expects it."""
    outdir = session.outdir
    outdir.mkdir(parents=True, exist_ok=True)
    name, version = macros["name"], macros["version"]

    if acq.kind == "local-dir":
        filename = f"{name}-{version}.tar.gz"
        with tarfile.open(outdir / filename, "w:gz") as tf:
            tf.add(acq.tree, arcname=f"{name}-{version}")
        log(f"  warning: created {filename} from a local directory. Before submitting, "
            "Source0 must be an upstream URL: once upstream publishes a release, start "
            "again from it (`src2spec new URL`) or edit Source0")
        return "%{name}-%{version}.tar.gz"

    template = acq.source0 or Path(acq.archive).name
    if acq.kind == "git":
        repo = acq.name_hint
        if name != repo and "#/" not in template:
            # Forge archive paths may need the real repository name.
            template = template.replace("%{name}", repo)
    elif acq.kind == "archive-url":
        template = _local_file_name(_macroize_url(template, macros), macros)
    elif acq.kind == "local-archive":
        log("  warning: Source0 is a local file. Before submitting, Source0 must be an "
            "upstream URL: start again from the release URL (`src2spec new URL`) or "
            "edit Source0")

    target = outdir / source_filename(expand(template, macros))
    if Path(acq.archive).resolve() != target.resolve():
        shutil.copy2(acq.archive, target)
    return template


def _macroize_url(url: str, macros: dict[str, str]) -> str:
    """https://h/foo/foo-1.2.tar.xz -> https://h/foo/%{name}-%{version}.tar.xz"""
    t = url
    if macros.get("url") and t.startswith(macros["url"].rstrip("/") + "/"):
        t = "%{url}" + t[len(macros["url"].rstrip("/")):]
    if macros.get("upstream_version"):
        t = t.replace(macros["upstream_version"], "%{upstream_version}")
    t = t.replace(macros["version"], "%{version}")
    head, _, last = t.rpartition("/")
    if last.startswith(macros["name"]):
        last = "%{name}" + last[len(macros["name"]):]
    t = f"{head}/{last}"
    return t if expand(t, macros) == url else url


def _local_file_name(template: str, macros: dict[str, str]) -> str:
    """Add '#/%{name}-%{version}.tar.gz' when the URL's file name doesn't name the
    package (forge tag archives: .../archive/refs/tags/3.4.1.tar.gz), so the
    downloaded file doesn't collide with other packages' sources."""
    if "#/" in template:
        return template
    filename = source_filename(expand(template, macros))
    if macros["name"].lower() in filename.lower():
        return template
    suffix = filename[len(strip_archive_suffix(filename)):]
    return f"{template}#/%{{name}}-%{{version}}{suffix}"


def _macroize_setup_dir(acq: Acquired, name: str, version: str) -> str | None:
    top = acq.setup_dir
    if top is None:
        return None
    if acq.kind == "local-dir":
        return None  # we create a %{name}-%{version} tarball ourselves
    if acq.commit:
        top = top.replace(acq.commit, "%{commit}")
    raw = acq.upstream_version or version
    top = top.replace(raw, "%{upstream_version}" if acq.upstream_version else "%{version}")
    if top.startswith(name):
        top = "%{name}" + top[len(name):]
    return top


if __name__ == "__main__":
    sys.exit(main())
