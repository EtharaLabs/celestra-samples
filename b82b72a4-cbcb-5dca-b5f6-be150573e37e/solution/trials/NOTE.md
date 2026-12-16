# The recorded trial predates the reward switch

The trial in this folder, b82b72a4-cbcb-5dca-b5f6-be150573__r9UezYD, was graded on 2026-11-19 under the old reward: the verifier
wrote the test score (0.6798), the judge ran outside the verifier (20 trials per question), and
tests/combine.py combined them into 0.6434, so a judged question could only lower it.

The task has since switched to reward = 0.9 x test score + 0.1 x judge score, with the judge
inside the verifier (3 votes per question, no reference diff), and the test score is now the share
of behaviour groups whose tests all pass, 0 when a keep test fails. With the same test outcomes and
verdicts as recorded here, that reward would be 0.6257 (test score 0.6, 3 of 5 groups; judge score 0.8571).

The files in the trial folder are left exactly as recorded. The verdicts will change under the new
judge and the reworded bad-thing questions, so re-grade the trial once the questions are final:

    harbor trials regrade <trial dir> -p <task dir> -o <out dir>
