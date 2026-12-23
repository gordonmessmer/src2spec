"""rpmlint and fedora-review: run them, and map findings to fixes or advice.

Every rpmlint check we know about has a Rule: "fix" rules carry a function
that edits the spec (the caller rebuilds afterwards), "explain" rules carry
advice for the packager, and "ignore" rules are noise in this context.
Unknown checks are shown with rpmlint's own explanation.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

MAX_SUMMARY = 79   # rpmlint's max-line-length for Summary and %description


@dataclass(frozen=True)
class LintFinding:
    package: str            # "foo.x86_64", "foo.src", "foo.spec"
    line: int | None        # spec line number, for spec findings
    severity: str           # "E", "W" (or "I")
    check: str
    detail: str
    badness: int | None = None   # shown by rpmlint only when > 1

    def __str__(self) -> str:
        where = f"{self.package}:{self.line}" if self.line else self.package
        return f"{where}: {self.severity}: {self.check} {self.detail}".rstrip()


# rpmlint 2.x formats each message in rpmlint/filter.py (Filter.add_info) as
#   {file}{.arch}:{line:} {level}: {check}[ (Badness: N)][ {detail}...]
# There is no machine-readable output, so this is a text parser; the summary
# line's counts are used to detect format changes (see LintResult.problems).
_LINT_RE = re.compile(r"^(?P<pkg>[^\s:]+?)(?::(?P<line>\d+))?: (?P<sev>[EWI]): "
                      r"(?P<check>[\w%.+-]+)(?: \(Badness: (?P<badness>\d+)\))?"
                      r"(?: (?P<detail>.*))?$")
_SUMMARY_RE = re.compile(r"\bchecked; (?P<errors>\d+) errors, (?P<warnings>\d+) warnings\b")
_RPMLINT_OK_EXIT = {0, 64, 65, 66}   # clean, errors, errors only via -s, badness


def parse_rpmlint(text: str) -> list[LintFinding]:
    out = []
    for ln in text.splitlines():
        if (m := _LINT_RE.match(ln.strip())):
            out.append(LintFinding(m["pkg"], int(m["line"]) if m["line"] else None,
                                   m["sev"], m["check"], (m["detail"] or "").strip(),
                                   int(m["badness"]) if m["badness"] else None))
    return out


def rpmlint_summary(text: str) -> tuple[int, int] | None:
    """(errors, warnings) from rpmlint's closing summary line."""
    matches = list(_SUMMARY_RE.finditer(text))
    if not matches:
        return None
    return int(matches[-1]["errors"]), int(matches[-1]["warnings"])


@dataclass
class LintResult:
    findings: list[LintFinding]
    problems: list[str] = field(default_factory=list)   # reasons not to trust it


def check_rpmlint_output(text: str, findings: list[LintFinding], returncode: int,
                         stderr: str = "") -> list[str]:
    problems = []
    if returncode not in _RPMLINT_OK_EXIT:
        tail = " ".join(stderr.strip().splitlines()[-3:])
        problems.append(f"rpmlint exited with status {returncode}" +
                        (f": {tail}" if tail else ""))
    summary = rpmlint_summary(text)
    if summary is None:
        if returncode in _RPMLINT_OK_EXIT:
            problems.append("rpmlint's summary line is missing; its output format may "
                            "have changed")
        return problems
    errors = sum(1 for f in findings if f.severity == "E")
    warnings = sum(1 for f in findings if f.severity == "W")
    if (errors, warnings) != summary:
        problems.append(f"rpmlint reported {summary[0]} errors and {summary[1]} "
                        f"warnings, but {errors} and {warnings} were parsed; its "
                        "output format may have changed")
    return problems


def run_rpmlint(paths: list[Path], rpmlintrc: Path | None = None,
                run: Callable = subprocess.run) -> LintResult | None:
    """Findings for the given spec/RPMs; None if rpmlint isn't available."""
    if run is subprocess.run and shutil.which("rpmlint") is None:
        return None
    cmd = ["rpmlint"]
    if rpmlintrc is not None and rpmlintrc.is_file():
        cmd += ["-r", str(rpmlintrc), "--ignore-unused-rpmlintrc"]
    proc = run(cmd + [str(p) for p in paths], capture_output=True, text=True)
    findings = parse_rpmlint(proc.stdout)
    return LintResult(findings, check_rpmlint_output(proc.stdout, findings,
                                                     proc.returncode, proc.stderr or ""))


def explain(check: str, run: Callable = subprocess.run) -> str:
    """rpmlint's own description of a check (first paragraph)."""
    try:
        proc = run(["rpmlint", "-e", check], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    text = proc.stdout.strip()
    text = re.sub(rf"^{re.escape(check)}:\s*", "", text)
    return " ".join(text.split("\n\n", 1)[0].split())


# --------------------------------------------------------------------------
# Fixes

@dataclass
class FixContext:
    spec: Path
    name: str
    build_system: str
    prompter: object          # prompt.Prompter
    rpmlintrc: Path


Fixer = Callable[[FixContext, list[LintFinding]], bool]


def _edit_tag_lines(spec: Path, tag: str, fn: Callable[[str], str]) -> bool:
    text = spec.read_text()
    new = re.sub(rf"(?m)^({tag}:[ \t]*)(.+?)[ \t]*$", lambda m: m[1] + fn(m[2]), text)
    if new != text:
        spec.write_text(new)
        return True
    return False


def fix_summary_dot(ctx: FixContext, _f) -> bool:
    return _edit_tag_lines(ctx.spec, "Summary", lambda s: s.rstrip(".").rstrip())


def fix_summary_capital(ctx: FixContext, _f) -> bool:
    return _edit_tag_lines(ctx.spec, "Summary",
                           lambda s: s[0].upper() + s[1:] if s[:1].islower() else s)


def fix_summary_name(ctx: FixContext, findings) -> bool:
    from .detect.metadata import tidy_summary
    def strip(s: str) -> str:
        if s.startswith("%{"):
            return s
        tidy, _ = tidy_summary(s, ctx.name)
        return tidy
    return _edit_tag_lines(ctx.spec, "Summary", strip)


def fix_summary_long(ctx: FixContext, findings) -> bool:
    from .detect.metadata import tidy_summary
    current = re.search(r"(?m)^Summary:[ \t]*(.+?)[ \t]*$", ctx.spec.read_text())
    if not current:
        return False
    tidy, _ = tidy_summary(current[1], ctx.name)
    if len(tidy) > MAX_SUMMARY:
        answer = ctx.prompter.ask_text(
            f"Summary is {len(tidy)} characters (max {MAX_SUMMARY}); enter a shorter one")
        if not answer or len(answer) > MAX_SUMMARY:
            return False
        tidy = answer.rstrip(".")
    return _edit_tag_lines(ctx.spec, "Summary",
                           lambda s: tidy if s == current[1] else s)


def fix_description_wrap(ctx: FixContext, _f) -> bool:
    from .spec.render import _TAG_LIKE, wrap_description
    text = ctx.spec.read_text()
    def rewrap(m: re.Match) -> str:
        body = m[2]
        lines = body.splitlines()
        if any(len(ln) > MAX_SUMMARY for ln in lines) or \
                any(_TAG_LIKE.match(ln) for ln in lines[1:]):
            body = wrap_description(body) + "\n"
        return m[1] + body
    new = re.sub(r"(?ms)^(%description[^\n]*\n)(.*?)(?=^%|\Z)",
                 lambda m: rewrap(m) if not m[2].strip().startswith("%") else m[0], text)
    # Keep exactly one blank line before the next section.
    new = re.sub(r"(?m)^(%description[^\n]*\n(?:(?!%)[^\n]*\n)*?)(?=%)",
                 lambda m: m[1].rstrip("\n") + "\n\n", new)
    if new != text:
        ctx.spec.write_text(new)
        return True
    return False


def fix_macro_in_comment(ctx: FixContext, findings) -> bool:
    lines = ctx.spec.read_text().splitlines(keepends=True)
    changed = False
    for n in sorted({f.line for f in findings if f.line}):
        if n - 1 < len(lines) and lines[n - 1].lstrip().startswith("#"):
            new = re.sub(r"(?<!%)%(?!%)", "%%", lines[n - 1])
            if new != lines[n - 1]:
                lines[n - 1] = new
                changed = True
    if changed:
        ctx.spec.write_text("".join(lines))
    return changed


def _doc_token(spec_text: str, installed: str) -> str | None:
    """The relative %doc/%license token that installs `installed`."""
    base = installed.rsplit("/", 1)[-1]
    for m in re.finditer(r"(?m)^%(?:doc|license)\s+(.+)$", spec_text):
        for tok in m[1].split():
            if tok.rsplit("/", 1)[-1] == base and not tok.startswith(("/", "%")):
                return tok
    return None


def _add_prep_lines(spec: Path, new_lines: list[str]) -> bool:
    text = spec.read_text()
    m = re.search(r"(?m)^%autosetup.*\n|^%setup.*\n", text)
    if not m:
        return False
    missing = [ln for ln in new_lines if ln not in text]
    if not missing:
        return False
    spec.write_text(text[:m.end()] + "".join(ln + "\n" for ln in missing) + text[m.end():])
    return True


def fix_doc_line_endings(ctx: FixContext, findings) -> bool:
    text = ctx.spec.read_text()
    toks = [t for f in findings if (t := _doc_token(text, f.detail.split()[0]))]
    if not toks:
        return False
    return _add_prep_lines(ctx.spec, [f"sed -i 's/\\r$//' {' '.join(dict.fromkeys(toks))}"])


def fix_doc_exec_perm(ctx: FixContext, findings) -> bool:
    text = ctx.spec.read_text()
    toks = [t for f in findings if (t := _doc_token(text, f.detail.split()[0]))]
    if not toks:
        return False
    return _add_prep_lines(ctx.spec, [f"chmod -x {' '.join(dict.fromkeys(toks))}"])


_LIBTOOL_RPATH = [
    "# Don't embed an rpath (https://docs.fedoraproject.org/en-US/packaging-guidelines/#_removing_rpath)",
    "sed -i 's|^hardcode_libdir_flag_spec=.*|hardcode_libdir_flag_spec=\"\"|g' libtool",
    "sed -i 's|^runpath_var=LD_RUN_PATH|runpath_var=DIE_RPATH_DIE|g' libtool",
]


def fix_rpath(ctx: FixContext, _f) -> bool:
    from .spec.edit import add_macro_args
    if ctx.build_system == "cmake":
        return bool(add_macro_args(ctx.spec, "cmake", ["-DCMAKE_SKIP_INSTALL_RPATH=ON"]))
    if ctx.build_system == "autotools":
        text = ctx.spec.read_text()
        if "libtool" not in text or _LIBTOOL_RPATH[1] in text:
            return False
        m = re.search(r"(?m)^%configure\b.*(?:\\\n.*)*\n", text)
        if not m:
            return False
        block = "".join(ln + "\n" for ln in _LIBTOOL_RPATH)
        ctx.spec.write_text(text[:m.end()] + block + text[m.end():])
        return True
    return False


def fix_spelling(ctx: FixContext, findings) -> bool:
    words = sorted({m[1] for f in findings if (m := re.match(r"\('([^']+)'", f.detail))})
    if not words:
        return False
    ctx.prompter.say(f"rpmlint's dictionary doesn't know these words; filters for the "
                     f"correct ones can go in {ctx.rpmlintrc.name}:")
    words = ctx.prompter.review_list("Add filters? (edit to choose words)", words,
                                     default="r")
    if not words:
        return False
    existing = ctx.rpmlintrc.read_text() if ctx.rpmlintrc.is_file() else ""
    lines = [f'addFilter("spelling-error \\\\(\'{re.escape(w)}\'")' for w in words]
    lines = [ln for ln in lines if ln not in existing]
    if not lines:
        return False
    with ctx.rpmlintrc.open("a") as fh:
        if not existing:
            fh.write("# Words rpmlint's dictionary doesn't know\n")
        fh.write("\n".join(lines) + "\n")
    # rpmlint output changes but the spec doesn't: no rebuild needed.
    return False


# --------------------------------------------------------------------------
# Rules

@dataclass
class Rule:
    action: str                       # "fix" | "explain" | "ignore"
    advice: str = ""
    fix: Fixer | None = None
    applies: Callable[[LintFinding], bool] | None = None   # narrower match
    rebuild: bool = True              # does the fix change the built packages?


RULES: dict[str, list[Rule]] = {
    "specfile-warning": [Rule("ignore", "environment noise",
                              applies=lambda f: "setlocale" in f.detail)],
    "summary-ended-with-dot": [Rule("fix", "remove the trailing period", fix_summary_dot)],
    "summary-not-capitalized": [Rule("fix", "capitalize the summary", fix_summary_capital)],
    "name-repeated-in-summary": [Rule("fix", "don't repeat the name in the summary",
                                      fix_summary_name)],
    "summary-too-long": [Rule("fix", f"keep the summary under {MAX_SUMMARY + 1} characters",
                              fix_summary_long)],
    "description-line-too-long": [Rule("fix", "rewrap %description", fix_description_wrap)],
    "macro-in-comment": [Rule("fix", "escape % as %% in comments", fix_macro_in_comment)],
    "wrong-file-end-of-line-encoding": [
        Rule("fix", "convert CRLF line endings in %prep", fix_doc_line_endings),
        Rule("explain", "a packaged file has DOS line endings; convert it in %prep with "
                        "sed -i 's/\\r$//'")],
    "spurious-executable-perm": [
        Rule("fix", "drop the executable bit from documentation in %prep", fix_doc_exec_perm),
        Rule("explain", "a documentation file is executable; chmod -x it in %prep")],
    "binary-or-shlib-defines-rpath": [
        Rule("fix", "stop the build from embedding an rpath", fix_rpath),
        Rule("explain", "binaries embed an rpath, which Fedora forbids for system "
                        "libraries; see https://docs.fedoraproject.org/en-US/"
                        "packaging-guidelines/#_beware_of_rpath")],
    "spelling-error": [Rule("fix", "check spelling; filter correct jargon",
                            fix_spelling, rebuild=False)],
    "no-documentation": [Rule("ignore", "normal for -devel and small subpackages",
                              applies=lambda f: f.package.split(".")[0].endswith("-devel"))],
    "no-manual-page-for-binary": [Rule(
        "explain", "upstream ships no man page; that's acceptable, but consider "
                   "generating one (help2man) or asking upstream")],
    "incorrect-fsf-address": [Rule(
        "explain", "the license text has the old FSF postal address; report it "
                   "upstream (not a packaging blocker)")],
    "no-%check-section": [Rule(
        "explain", "add a %check section if upstream has tests")],
    "position-independent-executable-suggested": [Rule(
        "explain", "the build ignores Fedora's LDFLAGS; patch the build to use "
                   "$(LDFLAGS) (and $(CFLAGS)) from the environment")],
    "invalid-soname": [Rule(
        "explain", "a library has no versioned soname; if it's private, move it out of "
                   "%{_libdir}; otherwise ask upstream to version it")],
    "tag-in-description": [
        Rule("fix", "rewrap %description so no line starts like a spec tag",
             fix_description_wrap),
        Rule("explain", "a %description line looks like a spec tag ('Name:'); reword it")],
    "devel-file-in-non-devel-package": [Rule(
        "explain", "development files (headers, unversioned .so) belong in -devel")],
    "unused-direct-shlib-dependency": [Rule(
        "explain", "a binary links a library it doesn't use; usually harmless, can be "
                   "fixed upstream with -Wl,--as-needed")],
    "non-conffile-in-etc": [Rule(
        "explain", "files in /etc should be marked %config(noreplace)")],
    "zero-length": [Rule("explain", "empty files should usually not be packaged")],
    "hidden-file-or-dir": [Rule("explain", "a dotfile is packaged; usually an "
                                           "installation mistake")],
    "dangling-symlink": [Rule("explain", "a symlink points to a file not in the package; "
                                         "add a Requires on the package that has it")],
    "dangling-relative-symlink": [Rule("explain", "a symlink points to a file not in "
                                                  "the package")],
    "files-duplicated-in-package": [Rule("explain", "identical files; consider "
                                                    "hardlinking or dropping one")],
    "invalid-license": [Rule("explain", "the License: tag isn't a Fedora-approved SPDX "
                                        "expression")],
    "configure-without-libdir-spec": [Rule("explain", "use %configure so libdir is set")],
    "no-binary": [Rule("explain", "an arch-specific package has no binaries; consider "
                                  "BuildArch: noarch")],
    "only-non-binary-in-usr-lib": [Rule("explain", "only arch-independent files in "
                                                   "/usr/lib; check the install paths")],
    "script-without-shebang": [Rule("explain", "an executable file has no #! line; "
                                               "chmod -x it if it isn't a script")],
    "non-executable-script": [Rule("explain", "a script with #! isn't executable; fix "
                                              "its mode or drop the shebang")],
    "missing-call-to-setgroups-before-setuid": [Rule(
        "explain", "usually a false positive for daemons that drop privileges correctly")],
}


@dataclass
class LintReport:
    fixed: list[tuple[str, list[LintFinding]]] = field(default_factory=list)
    advice: list[tuple[str, str, list[LintFinding]]] = field(default_factory=list)
    ignored: list[LintFinding] = field(default_factory=list)
    rebuild: bool = False


def _dedupe(findings: list[LintFinding]) -> list[LintFinding]:
    """The same finding is usually reported for both the SRPM and the RPM."""
    seen, out = set(), []
    for f in findings:
        key = (f.check, f.detail, f.line)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def apply_rules(findings: list[LintFinding], ctx: FixContext,
                explainer: Callable[[str], str] = explain) -> LintReport:
    report = LintReport()
    by_check: dict[str, list[LintFinding]] = {}
    for f in _dedupe(findings):
        by_check.setdefault(f.check, []).append(f)
    # Findings that carry spec line numbers go first, before other fixes move lines.
    order = sorted(by_check, key=lambda c: not any(f.line for f in by_check[c]))
    for check in order:
        group = by_check[check]
        handled: list[LintFinding] = []
        rules = RULES.get(check, [])
        for r in rules:
            todo = [f for f in group if f not in handled and (r.applies is None or r.applies(f))]
            if not todo:
                continue
            if r.action == "ignore":
                report.ignored += todo
            elif r.action == "fix" and r.fix is not None:
                if r.fix(ctx, todo):
                    report.fixed.append((r.advice, todo))
                    report.rebuild |= r.rebuild
                elif r.rebuild:
                    continue      # fall through to the next (explain) rule
                else:
                    report.advice.append((check, r.advice, todo))
            else:
                report.advice.append((check, r.advice, todo))
            handled += todo
        rest = [f for f in group if f not in handled]
        if rest:
            fallback = next((r.advice for r in rules if r.action == "fix"), "")
            report.advice.append((check, fallback or explainer(check), rest))
    return report


# --------------------------------------------------------------------------
# fedora-review

@dataclass(frozen=True)
class ReviewItem:
    result: str            # "fail" | "pending" | ...
    name: str
    text: str
    note: str | None
    url: str | None


# Checks that fail by construction for a --prebuilt run.
_REVIEW_NOISE = {"CheckBuildInMock"}


# review.json has no documented schema or version; this is what fedora-review
# 0.12 writes (FedoraReview/reports.py):
#   {"results": {LEVEL: {GROUP: [{result, name, text, note, url}]}}, ...}
# with result values from FedoraReview/check_base.py.
_REVIEW_RESULTS = {"pass", "fail", "pending", "na"}


def parse_review_json(data) -> tuple[list[ReviewItem], list[str]]:
    """(items, problems): problems describe deviations from the expected layout."""
    problems: list[str] = []
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, dict):
        return [], ["review.json has no 'results' mapping; its format may have changed"]
    items = []
    unexpected: set[str] = set()
    for level, groups in results.items():
        if not isinstance(groups, dict):
            problems.append(f"review.json: results[{level!r}] is not a mapping")
            continue
        for gname, group in groups.items():
            if not isinstance(group, list):
                problems.append(f"review.json: results[{level!r}][{gname!r}] is not a list")
                continue
            for it in group:
                if not isinstance(it, dict) or "result" not in it or "name" not in it:
                    problems.append(f"review.json: an item in {level}/{gname} lacks "
                                    "'result' or 'name'")
                    continue
                if it["result"] not in _REVIEW_RESULTS:
                    unexpected.add(str(it["result"]))
                items.append(ReviewItem(it["result"], it["name"], it.get("text", ""),
                                        it.get("note"), it.get("url")))
    if unexpected:
        problems.append("review.json uses unknown result values: " +
                        ", ".join(sorted(unexpected)))
    if not items and not problems:
        problems.append("review.json contains no check results")
    return items, problems


# fedora-review's own default for --mock-options (settings.py).
FEDORA_REVIEW_MOCK_DEFAULTS = ("--no-cleanup-after --no-clean "
                               "--plugin-option=tmpfs:keep_mounted=True")


def run_fedora_review(name: str, spec: Path, rpms: list[Path], workdir: Path,
                      root: str, log: Callable[[str], None],
                      run: Callable = subprocess.run,
                      addrepos: list[str] | None = None) -> tuple[list[ReviewItem], Path] | None:
    """Run `fedora-review --prebuilt`; return (items, report path) or None.

    Extra repositories go to fedora-review's mock through --mock-options,
    which replaces its defaults, so those are repeated."""
    if run is subprocess.run and shutil.which("fedora-review") is None:
        return None
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)
    shutil.copy2(spec, workdir / f"{name}.spec")
    for rpm in rpms:
        shutil.copy2(rpm, workdir / rpm.name)
    log(f"Running fedora-review (takes a few minutes); output in {workdir}")
    with (workdir / "fedora-review.log").open("w") as out:
        cmd = ["fedora-review", "-n", name, "--prebuilt", "-B", "-m", root]
        if addrepos:
            opts = [FEDORA_REVIEW_MOCK_DEFAULTS] + [f"--addrepo={r}" for r in addrepos]
            cmd += ["--mock-options", " ".join(opts)]
        proc = run(cmd, cwd=workdir, stdout=out, stderr=subprocess.STDOUT, text=True)
    report = workdir / f"review-{name}" / "review.json"
    if not report.is_file():
        log(f"fedora-review failed (exit {proc.returncode}); see "
            f"{workdir / 'fedora-review.log'}")
        return [], workdir / "fedora-review.log"
    try:
        data = json.loads(report.read_text())
    except ValueError as e:
        log(f"warning: can't parse {report}: {e}")
        return [], report.with_name("review.txt")
    items, problems = parse_review_json(data)
    for p in problems:
        log(f"warning: {p}")
    return items, report.with_name("review.txt")


def review_failures(items: list[ReviewItem]) -> list[ReviewItem]:
    return [i for i in items if i.result == "fail" and i.name not in _REVIEW_NOISE]
