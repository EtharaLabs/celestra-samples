# The recorded trial and its regrade

The trial in this folder, 98258d6a-da32-5d91-b0cd-3d0bab26__cXMQWbu, is an Opus 5 run (anthropic/claude-opus-5) through the OpenHands SDK 1.58.2, made on 2026-12-13 with Harbor 0.25.0. The agent ran 2 h 56 min. The verifier graded it under the current reward, 0.9 x test score + 0.1 x judge score, with the judge (openai/gpt-6.1-sol, 3 votes per question) inside the verifier.

Reward 0.0833: test score 0, because the keep test test/test_optimization_piecewise.py::TestDefinePiecewise::test_provide_y_var fails; judge score 0.8333. 11 of the 12 behaviour groups pass; AG passes 355 of 526 tests.

On 2026-12-14 the trial was regraded with `harbor trial regrade` against the task's verifier at commit 4d0e260, which adds the pytest-hook and code-swap guards in tests/option_guard.py and tests/run_graded.py. The regrade used the recorded agent artifacts unchanged, with an identical submission.diff. All 1045 graded outcomes match the first grading, the guards refused nothing, and the reward is again 0.0833 (test score 0, judge score 0.8333).

verifier/graded.json and verifier/reward-details.json are the regrade's. They differ from the first grading only in the option guard nonce and one judge vote: JFX-cov went from no, no, no to no, no, yes, and its median is still no. Every other file is from the first grading, including verifier/judge_usage.json and verifier/assay.json, which the regrade does not write.
