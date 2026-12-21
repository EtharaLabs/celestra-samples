#!/bin/bash
# Grade the agent's final working tree: run the sealed tests, then score them with Reward Kit and the judge.
# Harbor copies the submission in as root with the agent's own file modes, so a file the agent
# left 0600 would be unreadable to the grader. Started as root ([verifier] user), this grants
# read on that copy and runs run_graded.py as root without the judge's variables: it lays out the
# checkout, makes every file there root's own and read-only, and runs the sealed tests as the
# grader, uid 10001, so nothing the submission runs can change a test or a result. score.py then
# runs as root, the only step that sees the judge's key; no submitted code runs in it. Started as
# the grader, it runs both steps directly.
set -o pipefail
mkdir -p /logs/verifier
# Fail closed: if grading crashes before score.py writes reward.json, Harbor reads this 0.
echo 0 > /logs/verifier/reward.txt
# Every variable that can carry the judge's key, endpoint or model stays out of the graded run. The
# graded environment is built HERE, not in run_graded.py: run_graded.py reads no os.environ, it inherits
# this. We unset each secret and each PYTHON*/PYTEST* name that must not leak into the submission's tests,
# then set the names the graded run needs (PYTHONDONTWRITEBYTECODE, PYTHONPATH for the option-guard
# plugin, and under root the grader identity), so the runner and its children inherit exactly this.
hidden=()
for name in $(compgen -e); do
  case "$name" in
    OPENAI_*|ANTHROPIC_*|REWARDKIT_*|JUDGE_*|LITELLM_*|CLAUDE_CODE_*) hidden+=(-u "$name") ;;
    PYTHON*|PYTEST*) hidden+=(-u "$name") ;;
  esac
done
graded_env=(PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/tests)
if [ "$(id -u)" -eq 0 ]; then
  artifact=$(python -I -S -c 'import json; print(json.load(open("/tests/graded/config.json"))["artifact"])')
  if [ -d "$artifact" ]; then chmod -R a+rX -- "$artifact"; fi
  # The results stay root's own throughout: the graded tests, run as uid 10001, cannot write here.
  chown -R 0:0 /logs/verifier
  chmod 0755 /logs/verifier
  graded_env+=(HOME=/home/grader USER=grader LOGNAME=grader)
fi
# -I -S: run_graded.py needs only the standard library, so no site or user path is searched.
cd / && env "${hidden[@]}" "${graded_env[@]}" python -I -S /tests/run_graded.py
graded=$?
if [ "$(id -u)" -eq 0 ]; then
  # run_graded.py stopped every process the submitted code started before writing its results;
  # anything else at the results path is cleared, so score.py and the judge read only those.
  chown -R 0:0 /logs/verifier
  find /logs/verifier -type l -delete
  rm -f /logs/verifier/reward.txt /logs/verifier/reward.json /logs/verifier/reward-details.json \
    /logs/verifier/judge-unavailable.json
  echo 0 > /logs/verifier/reward.txt
  chmod 0444 /logs/verifier/graded.json /logs/verifier/submission.diff 2>/dev/null
fi
# Exit 3: run_graded.py could not stop what the submitted code started, so nothing it wrote is scored.
if [ "$graded" -eq 3 ]; then exit 0; fi
# score.py reads no os.environ and no clock. This shell owns both: it hands score.py the judge key as
# argv[2] (the one step that may see it) and the whole-scoring budget as argv[3], a literal integer, and
# wraps it in `timeout --signal=KILL` for the real OS-enforced wall. score.py keeps only a plain ledger
# starting at that integer. The 600 s here is the verifier's own limit; score.py's 480 s ledger stays under it.
# -I -S: no site, so the .pth paths of the editable installs, which the graded tests could write, are never searched.
exec timeout --signal=KILL 600 python -I -S /tests/score.py /logs/verifier/reward.json "${OPENAI_API_KEY:-}" 480
