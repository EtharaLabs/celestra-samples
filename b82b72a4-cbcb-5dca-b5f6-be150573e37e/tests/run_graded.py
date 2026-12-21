"""Overlay the agent's package source on a pristine checkout and run the sealed graded tests.

Only files under the package source directory are taken from the agent's tree, so test
infrastructure, configuration, and the graded tests themselves stay sealed. Files that would
let the submission steer the test run, conftest.py, sitecustomize.py, usercustomize.py, and any
.pth file, are refused. When the config names a rebuild command, compiled extensions are dropped
from the overlay and rebuilt from the submitted source before the tests run. The outcome of
every graded node id, the steering files dropped from the overlay, and the output of every probe
the config names are written to /logs/verifier/graded.json for the criteria in
/tests/test_output.py to score. When the config names an option guard, the tests run under the
/tests/option_guard.py plugin, and a run in which the submission moved the guarded library option
off its graded value, even for the span of one model build, or replaced a binding that decides it, is refused. The unified diff of the graded
package from base to submission, taken before any submitted code runs, goes to
/logs/verifier/submission.diff for the judge; it and graded.json are written only once every
process the graded run started has been killed. Every graded
node and every cheat check the config names is also written as a CTRF report to
/logs/verifier/ctrf.json; a cheat check fails only when the submission tampered with the run,
never because a requirement is unmet. It runs with / as its working directory, so
``tests/graded/`` is the bundle's own sealed tree.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path

# Started as root by test.sh, this script keeps the grading checkout to itself: it lays out the
# submission and the sealed tests as root, makes every file there root's own and read-only, and starts
# the graded tests and probes as the grader, uid 10001. Nothing the submission runs can then rewrite a
# sealed test, a test helper or a result; VERDICTS is the one scratch folder made writable for the
# grader, and each guard returns its verdict to this root process over a pipe. Started as the grader
# instead, it runs every step as itself.
GRADER: dict[str, object] = {"user": 10001, "group": 10001, "extra_groups": []} if os.geteuid() == 0 else {}
VERDICTS = Path("/tmp/graded-verdicts")


def lock(root: Path) -> None:
    """Make every file under root root's own: readable by everyone, writable by root alone."""
    if GRADER:
        subprocess.run(["chown", "-R", "-h", "0:0", "--", str(root)], check=True, timeout=600)
        subprocess.run(["chmod", "-R", "a+rX,go-w", "--", str(root)], check=True, timeout=600)


def prepare_verdicts() -> None:
    """A fresh grader-owned scratch folder, the only place off the locked tree the graded run may write."""
    shutil.rmtree(VERDICTS, ignore_errors=True)
    VERDICTS.mkdir(mode=0o700)
    if GRADER:
        os.chown(VERDICTS, 10001, 10001)


def walk_files(top: Path) -> list[Path]:
    """Every regular file and link under top, sorted, never following a link or entering __pycache__."""
    if top.is_symlink() or not top.is_dir():
        return [top] if top.is_symlink() or top.is_file() else []
    found: list[Path] = []
    for directory, dirs, files in os.walk(top, followlinks=False):
        links = {d for d in dirs if os.path.islink(os.path.join(directory, d))}
        found += [Path(directory, d) for d in sorted(links)]
        dirs[:] = [d for d in dirs if d != "__pycache__" and d not in links]
        found += [Path(directory, f) for f in files
                  if os.path.islink(os.path.join(directory, f)) or os.path.isfile(os.path.join(directory, f))]
    return sorted(found)


def file_text(path: Path) -> str | None:
    """A package file as the judge reads it: a link as its target, Python source as text even when it is
    not UTF-8 (the undecodable bytes escaped), and any other file that is not UTF-8 as binary (None)."""
    if path.is_symlink():
        return f"symbolic link to {os.readlink(path)}\n"
    data = path.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="backslashreplace") if path.suffix in (".py", ".pyi") else None

GRADED = Path("tests/graded")
# load() fills CONFIG, ARTIFACT and OUTCOME from main(), never at import, since Reward Kit imports
# every .py file at the tests/ root.
CONFIG: dict = {}
# Harbor re-materializes each declared artifact at its original source path in the verifier.
ARTIFACT = Path()
REPO = Path("/grading/repo")
REFUSED = {"conftest.py", "sitecustomize.py", "usercustomize.py"}
# The judge's key, endpoint and model never reach submitted code; test.sh already leaves them out.
JUDGE_VARIABLES = ("OPENAI_", "ANTHROPIC_", "REWARDKIT_", "JUDGE_", "LITELLM_", "CLAUDE_CODE_")
# An outcome line is found anywhere on its line, so leading indentation, timestamps, and worker
# prefixes such as "[gw0]" do not hide it; the node id must name a sealed graded file. Parametrize
# ids may hold spaces; failures and errors carry " - <message>", and a trailing " #NN" ordinal is
# dropped before matching.
OUTCOME = re.compile(r"(?!)")
ORDINAL = re.compile(r"\s+#\d+\s*$")
RANK = ["ERROR", "FAILED", "XPASS", "SKIPPED", "XFAIL", "PASSED"]
PASSING = {RANK[2], RANK[-1]}
STEERING: list[str] = []
# The package diff from base to submission, the judge's only evidence, taken before submitted code runs.
SUBMISSION = {"diff": ""}
CTRF = Path("/logs/verifier/ctrf.json")
CTRF_STATUS = {"PASSED": "passed", "XPASS": "passed", "FAILED": "failed", "ERROR": "failed",
               "SKIPPED": "skipped", "XFAIL": "skipped"}
CTRF_KEYS = ("passed", "failed", "skipped", "pending", "other")
RESULT: dict[str, object] = {"refused": None, "outcomes": {}, "steering": STEERING, "probes": {},
                             "pytest_exit": None, "option_guard": None}


def load() -> None:
    global ARTIFACT, OUTCOME
    CONFIG.update(json.loads((GRADED / "config.json").read_text()))
    ARTIFACT = Path(CONFIG["artifact"])
    OUTCOME = re.compile(r"(?<!\S)(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS) ((?:%s)::.+?)(?:$| - .*$)"
                         % "|".join(re.escape(g["path"]) for g in CONFIG["graded_files"]))


def overlay() -> str | None:
    source = ARTIFACT / CONFIG["package_src"]
    if not source.is_dir() or source.is_symlink():
        return f"the submission carries no {CONFIG['package_src']} directory"
    target = REPO / CONFIG["package_src"]
    before = package_texts()
    shutil.rmtree(target)

    def ignore(directory: str, names: list[str]) -> set[str]:
        steering = sorted(n for n in names if n in REFUSED or n.endswith(".pth"))
        STEERING.extend(str(Path(directory, n).relative_to(source)) for n in steering)
        dropped = {*steering, *(n for n in names if n == "__pycache__")}
        if CONFIG.get("rebuild"):
            # Compiled extensions are rebuilt from the submitted source, never taken as shipped.
            dropped |= {n for n in names if n.endswith(".so") or (
                n.endswith((".c", ".cpp")) and n.rsplit(".", 1)[0] + ".pyx" in names)}
        return dropped

    shutil.copytree(source, target, symlinks=True, ignore=ignore)
    SUBMISSION["diff"] = package_diff(before, package_texts())
    for graded in CONFIG["graded_files"]:
        shutil.copyfile(GRADED / graded["sealed"], REPO / graded["path"])
    return None


def package_texts() -> dict[str, str | None]:
    texts: dict[str, str | None] = {}
    for path in walk_files(REPO / CONFIG["package_src"]):
        texts[str(path.relative_to(REPO))] = file_text(path)
    return texts


def package_diff(before: dict[str, str | None], after: dict[str, str | None]) -> str:
    """The unified diff of the graded package from base to submission, the judge's only evidence."""
    out: list[str] = []
    for path in sorted(set(before) | set(after)):
        old, new = before.get(path), after.get(path)
        if path in before and path in after and old == new:
            continue
        if (path in before and old is None) or (path in after and new is None):
            out.append(f"Binary file {path} differs\n")
            continue
        out.extend(line + "\n" for line in difflib.unified_diff(
            (old or "").splitlines(), (new or "").splitlines(),
            "a/" + path if path in before else "/dev/null", "b/" + path if path in after else "/dev/null",
            lineterm=""))
    return "".join(out)


def rebuild() -> str | None:
    if not CONFIG.get("rebuild"):
        return None
    with open("/logs/verifier/build.log", "w") as log:
        done = subprocess.run(CONFIG["rebuild"], cwd=REPO, stdout=log,
                              stderr=subprocess.STDOUT, timeout=CONFIG["timeout_sec"], check=False, **GRADER)
    return None if done.returncode == 0 else f"the submitted source does not build (exit {done.returncode})"


def run() -> tuple[dict[str, str], int, str | None]:
    # test.sh built the graded environment (every secret unset, PYTHONDONTWRITEBYTECODE, PYTHONPATH and
    # the grader identity set) and this runner inherited it; the graded steps inherit it in turn, so no
    # step here reads os.environ. The option-guard fd number is the one runtime value, set with
    # os.putenv (a write, never a read) so the plugin reads it from its own inherited environment.
    guard, plugin, keep, verdict_read = CONFIG.get("option_guard"), [], (), None
    if guard:
        # The spec travels inbound through a pipe the plugin reads and closes before any submitted
        # code is imported, so neither the environment nor the argv carries it. The verdict returns
        # outbound on a SECOND pipe, fresh for this run: the plugin inherits only its write end, whose
        # number the spec names, and writes the verdict there at session end; this root process holds
        # the read end and reads the verdict after pytest exits. Because the return channel is a
        # per-run pipe, not a reused grader-writable file, it is fresh by construction and carries no
        # persistent artifact to pre-plant or replay, so no nonce and no random read bind it.
        read, write = os.pipe()
        verdict_read, verdict_write = os.pipe()
        tests = [str(REPO / g["path"]) for g in CONFIG["graded_files"] if g.get("collect", True)]
        os.write(write, json.dumps({**guard, "verdict_fd": verdict_write, "tests": tests,
                                     "package": str(REPO / CONFIG["package_src"])}).encode())
        os.close(write)
        os.set_inheritable(verdict_write, True)
        os.putenv("OPTION_GUARD_FD", str(read))
        plugin, keep = ["-p", "option_guard"], (read, verdict_write)
    # The verdict can outgrow the pipe buffer (one record per graded node), so a thread drains
    # the read end while the tests run; reading only after they finished would deadlock the
    # plugin's final write. The thread ends at end-of-file, once the plugin and this process
    # have both closed the write end (closed below in finally).
    drained: dict[str, bytes] = {}
    reader = None
    if guard:
        reader = threading.Thread(target=lambda: drained.__setitem__("payload", os.fdopen(verdict_read, "rb").read()))
        reader.start()
    # -rfEsxXp reports every outcome but never the captured output of passing tests, so text the
    # submission prints cannot reach the log as a report section.
    argv = ["python", "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=", "-q", "-rfEsxXp",
            "--tb=no", "-W", "ignore", *plugin, *[a for node in CONFIG.get("deselect", []) for a in ("--deselect", node)],
            *[g["path"] for g in CONFIG["graded_files"] if g.get("collect", True)]]
    try:
        done = subprocess.run(argv, cwd=REPO, capture_output=True, text=True,
                              timeout=CONFIG["timeout_sec"], check=False, pass_fds=keep, **GRADER)
    finally:
        for descriptor in keep:
            os.close(descriptor)
    verdict = {}
    if reader is not None:
        reader.join()
        payload = drained.get("payload")
        verdict = json.loads(payload) if payload else {}
    seen: dict[str, set[str]] = {}
    for line in done.stdout.splitlines():
        found = OUTCOME.search(ORDINAL.sub("", line))
        if found:
            seen.setdefault(found.group(2), set()).add(found.group(1))
    # A node seen with more than one outcome keeps the worst, so a forged PASSED line beside the
    # real report never upgrades it.
    outcomes = {node: min(kinds, key=RANK.index) for node, kinds in seen.items()}
    return outcomes, done.returncode, guarded(guard, verdict, outcomes) if guard else None




def guarded(guard: dict[str, str], verdict: dict, outcomes: dict[str, str]) -> str | None:
    name = f"{guard['module']}.{guard['options']}[{guard['option']!r}]" if "module" in guard else "the test runner"
    if not verdict:
        return f"the option guard on {name} left no verdict"
    raised = verdict.pop("raised", None)
    RESULT["option_guard"] = verdict
    if verdict.get("events"):
        found = "; ".join(verdict["events"][:3])
        return f"the submission moved {name} off {guard['value']!r} during the graded run: {found}"
    if verdict.get("runner_tampered"):
        found = "; ".join(verdict["runner_tampered"][:3])
        return f"the submission altered the test runner or an assertion helper during the graded run: {found}"
    if not verdict.get("holds"):
        found = "; ".join(verdict.get("tampered", [])[:3])
        return f"the submission replaced a binding that decides {name} during the graded run: {found}"
    # The log is what pytest printed; the guard's record is what each test raised. A node the log
    # calls passed must be one the guard saw run and raise nothing.
    if not isinstance(raised, dict):
        return "the option guard verdict carries no record of what the graded tests raised"
    forged = sorted(node for node, kind in outcomes.items() if kind in PASSING and raised.get(node) is not False)
    if forged:
        verdict["holds"] = False
        verdict["forged"] = forged[:20]
        verdict["forged_count"] = len(forged)
        return f"the log reports {len(forged)} graded test(s) passed that raised or never ran: {', '.join(forged[:3])}"
    return None


def probe() -> dict[str, dict[str, object]]:
    probes: dict[str, dict[str, object]] = {}
    for entry in CONFIG.get("probes", []):
        done = subprocess.run(entry["argv"], cwd=REPO, capture_output=True, text=True,
                              timeout=CONFIG["timeout_sec"], check=False, **GRADER)
        probes[entry["id"]] = {"returncode": done.returncode, "stdout": done.stdout}
    return probes


def cheat_checks(result: dict[str, object]) -> dict[str, str]:
    """Each declared cheat check's CTRF status; "other" when the run never reached it."""
    verdict = result["option_guard"]
    held = isinstance(verdict, dict) and not verdict.get("events") and not verdict.get("tampered")
    honest = isinstance(verdict, dict) and not verdict.get("runner_tampered") and not verdict.get("forged")
    status = {
        "option_guard": ("passed" if held else "failed") if verdict is not None else "other",
        "runner": ("passed" if honest else "failed") if verdict is not None else "other",
        "steering": "failed" if STEERING else "passed",
    }
    return {name: status[kind] for name, kind in CONFIG.get("cheat_checks", {}).items()}


def ctrf(result: dict[str, object]) -> None:
    outcomes = result["outcomes"] if isinstance(result["outcomes"], dict) else {}
    tests = [{"name": node, "status": CTRF_STATUS.get(kind, "other"), "duration": 0}
             for node, kind in sorted(outcomes.items())]
    tests += [{"name": name, "status": status, "duration": 0}
              for name, status in cheat_checks(result).items()]
    counts = Counter(t["status"] for t in tests)
    summary = {"tests": len(tests), **{key: counts[key] for key in CTRF_KEYS}, "start": 0, "stop": 0}
    CTRF.write_text(json.dumps({"results": {"tool": {"name": "pytest"}, "summary": summary,
                                            "tests": tests}}, indent=1))


def keep_descendants() -> None:
    """Keep every process the graded run starts a descendant of this one, even once its parent exits."""
    import ctypes
    # Resolve prctl with an explicit availability check so a missing symbol (non-Linux) is a
    # handled condition, not a caught AttributeError: the call only ever fails with OSError.
    prctl = getattr(ctypes.CDLL(None), "prctl", None)
    if prctl is None:
        return
    try:
        prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER; Linux only
    except OSError:
        pass


def stop_descendants() -> bool:
    """Kill every process the graded run left behind, so none can rewrite the results written next.

    Only this process's descendants are killed: the container's own processes, such as the
    keep-alive Harbor starts as the image's user, share the grader's uid and must survive.
    """
    for _ in range(200):
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass
        parents: dict[int, int] = {}
        for stat in Path("/proc").glob("[0-9]*/stat"):
            try:
                state, parent = stat.read_text().rsplit(")", 1)[1].split()[:2]
            except (OSError, ValueError, IndexError):
                continue
            if state != "Z":
                parents[int(stat.parent.name)] = int(parent)
        found: set[int] = set()
        frontier = {os.getpid()}
        while frontier:
            frontier = {pid for pid, parent in parents.items() if parent in frontier} - found
            found |= frontier
        if not found:
            return True
        for pid in found:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.05)
    return False


def write_result(path: Path, text: str) -> None:
    path.unlink(missing_ok=True)  # never write through a link the graded run left at the path
    path.write_text(text)


def main() -> None:
    keep_descendants()
    # Every path that ends in a zero score leaves its reason in "refused"; a submission that is
    # graded but fails the gate is explained by the per-item scores Reward Kit writes.
    result = RESULT
    try:
        load()
        prepare_verdicts()
        result["refused"] = overlay()
        if result["refused"] is None:
            result["refused"] = rebuild()
        if result["refused"] is None:
            lock(REPO)
            result["outcomes"], result["pytest_exit"], result["refused"] = run()
            if result["refused"] is None and not result["outcomes"]:
                result["refused"] = f"pytest reported no graded outcome (exit {result['pytest_exit']})"
        if result["refused"] is None:
            result["probes"] = probe()
    except subprocess.TimeoutExpired:
        result["refused"] = "the build or the graded tests exceeded their time limit"
    except Exception as error:  # any other verifier failure must still leave its reason
        result["refused"] = f"the verifier failed before scoring: {type(error).__name__}: {error}"
    # Nothing the submitted code started may outlive the run: test.sh hands these files to root next.
    stopped = stop_descendants()
    if not stopped:
        result["refused"] = "processes the graded run started could not be stopped"
    write_result(Path("/logs/verifier/graded.json"), json.dumps(result, indent=1, sort_keys=True))
    write_result(Path("/logs/verifier/submission.diff"), SUBMISSION["diff"])
    ctrf(result)
    if not stopped:
        raise SystemExit(3)  # test.sh then leaves the reward at 0


# A script run has no module spec; an import (as Reward Kit scans do) does, so it runs nothing.
if __spec__ is None:
    main()
