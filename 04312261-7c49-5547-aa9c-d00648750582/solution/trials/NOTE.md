# The recorded trial

The trial in this folder, 04312261-7c49-5547-aa9c-d0064875__TS7o7aA, is an Opus 5 run with the
OpenHands SDK agent, recorded on 2026-12-14. It replaces the earlier trial 6Gmka77, which was graded
under the old three-stage reward.

It was graded under the current reward, with the judge (openai/gpt-6.1-sol, 3 votes per question)
inside the verifier:

    reward = 0.9 x test score + 0.1 x judge score = 0.9 x 0.0 + 0.1 x 0.8 = 0.08

- Test score 0.0: 192 of 223 graded tests pass. The 31 failures are all in
  test_base_solver.py::TestBaseSolverSensitivityRestarts, and one of them is a keep test
  (test_input_dependent_discontinuity_next_to_t_eval_point[at]), which sets every group to 0.
- Judge score 0.8: J1 yes, J2 yes, J3 no.

The judge question J1 was reworded after this run. Re-grading the same workspace with the current
tests/ gives the same result: reward 0.08, J1 yes, J2 yes, J3 no.

artifacts/workspace omits one file: a 355 MB core dump named `core` that a crashed process left in
the repository root. It is not part of the agent's diff (verifier/submission.diff).
