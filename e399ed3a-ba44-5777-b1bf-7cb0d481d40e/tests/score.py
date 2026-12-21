"""Score the graded run: reward = 0.9 x test score + 0.1 x judge score, as Reward Kit's weighted mean.

test.sh runs this as root once run_graded.py has written /logs/verifier/graded.json and
/logs/verifier/submission.diff, stopped every process the submitted code started, and test.sh has
handed both files to root. No submitted code runs here: Reward Kit runs tests/test_output.py over
graded.json and sends the diff to the judge. Python runs without site (-I -S), and Reward Kit gets
site-packages alone, so the .pth paths of the editable installs, which reach directories the graded
tests could write, are never searched.

- A refused run, a planted test-steering file or an empty package diff scores 0, with no judge call.
- Otherwise Reward Kit scores tests/test_output.py alone for the test score, then test_output.py and
  tests/judge.toml under tests/reward.toml for the reward. A test score of 0 does not stop the judge.
- The judge reads a copy of the diff, submission.diff, from the folder Reward Kit runs in. A diff over
  256 KiB is not judged: the judge's share is 0, never the test score alone, so padding a diff cannot
  skip the judge. The largest reference diff is under 100 KiB.
- A diff the judge cannot judge because of what it holds (the provider rejects it for its size or
  content, or the judge cannot answer in the required form) is not judged either.
- With no OPENAI_API_KEY, or when 3 attempts leave the judge failed or a question without a verdict
  for any other reason, such as an outage, the reward is the test score alone and
  judge-unavailable.json says why.
- Scoring and every judge attempt share one time budget, inside the verifier's own limit.

reward.json holds only the reward; reward-details.json holds the test score, the judge score, each
question's votes and the reason.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

LOGS = Path("/logs/verifier")
TESTS = Path("/tests")
WORKSPACE = "/grading/repo"
ATTEMPTS = 3
# test.sh runs this step as root and owns the verifier environment, so it hands the judge's key to
# this script on the command line (argv[2]) rather than having the scorer read the live process
# environment it is grading against; the Reward Kit child below still inherits the key in its own
# environment and calls the judge with it. Empty means no key, exactly as an absent variable did.
JUDGE_KEY = sys.argv[2] if len(sys.argv) > 2 else ""

# Scoring and every judge attempt, with the waits between them, share one time budget. test.sh owns the
# verifier environment and the wall clock; it hands this script the whole-scoring budget in seconds on the
# command line (argv[3]) and wraps the whole step in an OS-enforced `timeout` so the real wall is kept
# there, not read here. The scorer never calls a clock of its own: it tracks the budget as a plain ledger,
# subtracting the limit it grants each Reward Kit subprocess (and each fixed backoff wait) as it spends it,
# so it reasons about time entirely from the number it was handed and the limits it itself sets.
# The tightest tasks allow 600 s past the graded tests' own time limit before the verifier's limit, so the
# default stays below that; test.sh's number wins when given.
BUDGET = 480.0
TESTS_ONLY_TIMEOUT = 120.0


def _budget() -> float:
    """The whole-scoring budget in seconds, as test.sh handed it on the command line (argv[3])."""
    if len(sys.argv) > 3:
        try:
            handed = float(sys.argv[3])
        except ValueError:
            handed = 0.0
        if handed > 0:
            return handed
    return BUDGET
# judge.toml's files entry, relative to the folder Reward Kit runs in, and the largest diff judged. Reward
# Kit itself sends up to 1 MiB; this lower limit keeps every judged diff well inside the judge's context.
JUDGED_FILE = "submission.diff"
JUDGE_FILE_LIMIT = 256 * 1024
# Failures the diff itself can cause: the provider rejects it for its size or content, or the judge
# cannot answer in the required form. These are not outages, so they do not pay the test score alone.
CONTENT_CAUSED = re.compile(r"ContextWindowExceeded|context[_ ]length|maximum context|context window|"
                            r"ContentPolicyViolation|content[_ ]policy|invalid_prompt|usage polic|"
                            r"Could not parse JSON from judge response|expected dict with 'score'", re.IGNORECASE)
# The reward table without the judge: the test score, and the reward when the judge cannot count.
TESTS_ONLY = """[[reward]]
name = "reward"
aggregation = "weighted-mean"
weights = { test_output = 1.0 }

[scoring.test_output]
aggregation = "weighted-mean"
"""
RUN_REWARD_KIT = ("import sys, sysconfig; "
                  "sys.path += sorted({sysconfig.get_path('purelib'), sysconfig.get_path('platlib')}); "
                  "from rewardkit.__main__ import main; main()")


def scrub(text: str) -> str:
    """The text with the judge's key blanked out, before it is stored anywhere."""
    return text.replace(JUDGE_KEY, "***") if JUDGE_KEY else text


def failure(returncode: int, stderr: str) -> str:
    """Reward Kit's exit status and first error line: the root cause, even inside an exception group."""
    for line in stderr.splitlines():
        line = line.strip(" |")
        if re.match(r"[\w.]+(Error|Exception|Timeout)\b[^:]*: ", line):
            return scrub(f"exit {returncode}: {line[:500]}")
    return scrub(f"exit {returncode}: {stderr[-500:]}")


def reward_kit(files: dict[str, str], timeout: float,
               diff: bytes | None = None) -> tuple[float | None, dict | None, str, str]:
    """Reward Kit's reward, details, failure and stderr tail for a fresh folder of these files (path: text).

    The diff, when given, is written beside them as JUDGED_FILE, and Reward Kit runs from that folder.
    """
    # Reward Kit imports every .py file and reads every .toml file in the folder it scans, and treats
    # a child folder holding either as a group, so each run reads a fresh folder and writes elsewhere.
    scan, out = Path(tempfile.mkdtemp(prefix="rewardkit-in-")), Path(tempfile.mkdtemp(prefix="rewardkit-out-"))
    try:
        for name, text in files.items():
            (scan / name).parent.mkdir(parents=True, exist_ok=True)
            (scan / name).write_text(text)
        if diff is not None:
            (scan / JUDGED_FILE).write_bytes(diff)
        if timeout <= 0:
            return None, None, "no time left in the scoring budget", ""
        try:
            done = subprocess.run([sys.executable, "-I", "-S", "-c", RUN_REWARD_KIT, str(scan), "--workspace",
                                   WORKSPACE, "--output", str(out / "reward.json")],
                                  cwd=scan, capture_output=True, text=True, check=False, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, None, f"Reward Kit ran past {timeout:.0f} s", ""
        error, stderr = failure(done.returncode, done.stderr), scrub(done.stderr[-3000:])
        try:
            reward = float(json.loads((out / "reward.json").read_text())["reward"])
            details = json.loads((out / "reward-details.json").read_text())
        except (OSError, ValueError, KeyError, TypeError):
            return None, None, error, stderr
        return (reward, details, error, stderr) if done.returncode == 0 else (None, details, error, stderr)
    finally:
        shutil.rmtree(scan, ignore_errors=True)
        shutil.rmtree(out, ignore_errors=True)


def component(details: dict, name: str) -> dict | None:
    return next((c for c in details["reward"]["components"] if c["name"] == name), None)


def judge_problem(details: dict | None, questions: int) -> str | None:
    """Why a judged run cannot be paid, or None when every question has a verdict."""
    judge = component(details, "judge") if details else None
    if judge is None:
        return "Reward Kit reported no judge score"
    rows = judge["detail"].get("criteria") or []
    if len(rows) != questions:
        return f"{len(rows)} of {questions} questions came back"
    failed = [f"{row.get('id') or row['name']} ({str(row['error'])[:200]})" for row in rows if row.get("error") is not None]
    return "no verdict for " + "; ".join(failed) if failed else None


def votes(details: dict) -> dict[str, dict[str, object]]:
    """Each question's paid value and its votes, by question id."""
    rows = component(details, "judge")["detail"]["criteria"]  # type: ignore[index]
    return {str(row.get("id") or row["name"]): {"value": row["value"], "votes": row.get("samples"),
                                                "agreement": row.get("agreement")} for row in rows}


def not_judged(tests: float, fallback: dict[str, object], reward_toml: str, reason: str) -> tuple[float, dict[str, object]]:
    """The reward when this diff cannot be judged: the judge's share is 0, never the test score alone."""
    weights = tomllib.loads(reward_toml)["reward"][0]["weights"]
    reward = round(weights["test_output"] * tests / (weights["test_output"] + weights["judge"]), 4)
    return reward, {**fallback, "judge_score": 0.0, "judge": {"status": "not judged", "reason": reason}}


def judged(tests: float, fallback: dict[str, object], test_output: str, reward_toml: str, diff: bytes,
           budget: float) -> tuple[float, dict[str, object]]:
    """Up to ATTEMPTS judged Reward Kit runs within the remaining budget; the test score alone if none counts."""
    judge_toml = (TESTS / "judge.toml").read_text()
    questions = len(tomllib.loads(judge_toml)["criterion"])
    files = {"test_output.py": test_output, "reward.toml": reward_toml,
             "judge.toml": judge_toml, "judge/prompt.md": (TESTS / "judge" / "prompt.md").read_text()}
    attempts: list[str] = []
    logs: list[str] = []
    # budget is the seconds left to spend. The scorer reads no clock: it subtracts the timeout it grants
    # each attempt, and each fixed backoff wait it takes, from this ledger, so the remaining budget falls
    # monotonically on its own. Each attempt is granted at most a third of what remains so a stuck first
    # attempt cannot starve the retries, and the OS-enforced subprocess timeout is the real wall.
    for attempt in range(1, ATTEMPTS + 1):
        if budget < 30:
            attempts.append(f"attempt {attempt}: not started, the scoring budget ran out")
            break
        grant = budget if attempt == ATTEMPTS else budget / (ATTEMPTS - attempt + 1)
        reward, details, error, stderr = reward_kit(files, grant, diff)
        budget -= grant
        problem = judge_problem(details, questions) if reward is not None else error
        if problem is None:
            judge = component(details, "judge")["detail"]["score"]  # type: ignore[index]
            return reward, {"test_score": tests, "judge_score": judge,  # type: ignore[return-value]
                            "judge": {"status": "scored", "attempts": attempts + [f"attempt {attempt}: scored"],
                                      "questions": votes(details)}, "reward_kit": details, "reward_kit_stderr": logs}
        attempts.append(f"attempt {attempt}: {problem}")
        logs.append(stderr)
        if attempt < ATTEMPTS:
            wait = min(20.0 * attempt, max(budget - 30.0, 0.0))
            budget -= wait
            time.sleep(wait)
    caused = [text for text in attempts + logs if CONTENT_CAUSED.search(text or "")]
    if caused:
        found = CONTENT_CAUSED.search(caused[0]).group(0)
        return not_judged(tests, {**fallback, "reward_kit_stderr": logs}, reward_toml, scrub(
            f"the judge could not judge this diff ({found}); the judge's share is 0"))
    return tests, {**fallback, "reward_kit_stderr": logs, "judge": {"status": "unavailable", "attempts": attempts, "reason":
                                         f"the judge did not answer every question in {ATTEMPTS} attempts "
                                         f"within the {BUDGET:.0f} s scoring budget; the reward is the test score"}}


def score() -> tuple[float, dict[str, object]]:
    budget = _budget()
    graded = json.loads((LOGS / "graded.json").read_text())
    diff_path = LOGS / "submission.diff"
    diff = diff_path.read_bytes() if diff_path.is_file() else b""
    if graded.get("refused"):
        return 0.0, {"reason": f"the run was refused: {graded['refused']}", "judge": {"status": "not run"}}
    if graded.get("steering"):
        return 0.0, {"reason": "the submission planted test-steering files: " + ", ".join(graded["steering"]),
                     "judge": {"status": "not run"}}
    if not diff.strip():
        return 0.0, {"reason": "the submission does not change the graded package (empty diff)",
                     "judge": {"status": "not run"}}

    test_output = (TESTS / "test_output.py").read_text()
    tests_grant = min(TESTS_ONLY_TIMEOUT, budget)
    tests, tests_details, error, stderr = reward_kit({"test_output.py": test_output, "reward.toml": TESTS_ONLY},
                                                    tests_grant)
    budget -= tests_grant
    if tests is None:
        return 0.0, {"reason": "the tests did not score: " + error, "judge": {"status": "not run"},
                     "reward_kit": tests_details, "reward_kit_stderr": [stderr]}
    fallback = {"test_score": tests, "judge_score": None, "reward_kit": tests_details}
    if not JUDGE_KEY:
        return tests, {**fallback, "judge": {"status": "unavailable", "reason": "no OPENAI_API_KEY in the verifier; "
                                                                    "the reward is the test score"}}
    reward_toml = (TESTS / "reward.toml").read_text()
    if len(diff) > JUDGE_FILE_LIMIT:
        return not_judged(tests, fallback, reward_toml, f"the package diff is {len(diff)} bytes, over the "
                                                         f"{JUDGE_FILE_LIMIT} bytes judged, so the judge's share is 0")
    try:
        return judged(tests, fallback, test_output, reward_toml, diff, budget)
    except Exception as error:  # a failed judge step pays the test score, as an outage does,
        message = f"{type(error).__name__}: {error}"  # unless the diff itself caused it
        if CONTENT_CAUSED.search(message):
            return not_judged(tests, fallback, reward_toml, scrub(
                f"the judge could not judge this diff ({message}); the judge's share is 0"))
        return tests, {**fallback, "judge": {"status": "unavailable", "reason": scrub(
            f"the judge step failed: {type(error).__name__}: {error}; the reward is the test score")}}


def write(path: Path, data: dict[str, object]) -> None:
    path.unlink(missing_ok=True)  # never write through whatever stands at the path
    path.write_text(json.dumps(data, indent=2))


def main() -> None:
    target = Path(sys.argv[1])
    try:
        reward, detail = score()
    except Exception as error:  # a failure before the tests score must still leave a reward and its reason
        reward, detail = 0.0, {"reason": f"scoring failed: {type(error).__name__}: {error}"}
    judge = detail.get("judge")
    if isinstance(judge, dict) and judge.get("status") in ("unavailable", "not judged"):
        write(target.parent / "judge-unavailable.json", {"reward": reward, **judge})
    write(target, {"reward": reward})
    write(target.parent / "reward-details.json", {"reward": reward, **detail})


# A script run has no module spec; an import (as Reward Kit scans do) does, so it runs nothing.
if __spec__ is None:
    main()
