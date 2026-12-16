# The recorded trial predates the reward switch

The trial in this folder, 594fe341-7f10-5685-aeb1-ffa86424__NrtEEph, was graded on 2026-11-19 under the old reward: the verifier
wrote the test score (0.7015), the judge ran outside the verifier (20 trials per question), and
tests/combine.py combined them into 0.5011, so a judged question could only lower it.

The task has since switched to reward = 0.9 x test score + 0.1 x judge score, with the judge
inside the verifier (3 votes per question, no reference diff), and the test score is now the share
of behaviour groups whose tests all pass, 0 when a keep test fails. With the same test outcomes and
verdicts as recorded here, that reward would be 0.6429 (test score 0.6667, 4 of 6 groups; judge score 0.4286).

The files in the trial folder are left exactly as recorded. The verdicts will change under the new
judge, so re-grade the trial once the questions are final:

    harbor trials regrade <trial dir> -p <task dir> -o <out dir>
