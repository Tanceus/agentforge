# Raw test results

The result files here were written by the scripts `load_test.py`, `crash_test.py`, `task_checker.py` and `real_model_test.py`. None was edited by hand.

| Folder | What it holds |
| --- | --- |
| `load-before`, `crash-before` | The app as it was on `main`, before any fix from these tests |
| `load-after`, `crash-after` | The same tests after the fixes |
| `checker` | Faults planted on purpose, to prove that the checker reports them |
| `real-model` | Tasks run on Gemini: one before any fix, ten after the signature fix, and ten after the tool values fix |

Each `machine.json` describes the computer and the commit. `raw_wait_ms` and `raw_total_ms` hold one number for each task, in the order the tasks were created.

The real model runs used 43 requests: 2, 18 and 22 in these files, plus one small request to check the key.

The "after" load and crash runs used the code with both queue fixes. The two fixes for real models came later. They do not affect the mock model.

## Discarded runs

Everything measured on 29 December 2026 from 09:10 to 09:28 (India time) was discarded, and no number from it appears here:

- one short trial of the load test, with 100 tasks
- one short trial of the crash test, which could not start
- one full-size load run, stopped before it sent a task
- the first self-test of the checker, which was repeated

At about 09:22 another program on the same computer stopped Docker. It had also been building images during those minutes, which used the processor. All later runs started from new, empty volumes.

One later run, started at 09:33 with one worker, was also stopped and discarded. After 7 minutes it had finished 413 of 1,000 tasks, so it could not have ended within the script's limit, which was then 15 minutes. The limit was raised to 40 minutes and the whole set was started again.

The first two sets of crash runs, three before the fixes and three after, were also discarded. The test itself was wrong: it could kill a worker again while the task from the previous kill still said "running", and count that as a new hit. Only 28 of 30 kills before the fixes and 24 of 30 after them had hit a new task. No task was lost or repeated in those runs. The test now accepts a kill only if that container claimed the task after it last started. It also clears old Redis snapshots, because the later set had restored a queue from an earlier test. All six runs were repeated.
