# A Jev ranking stops within 25 seconds

Owner direction, Cody, 2026-12-17: "25s is what call to Vitr must stop in."

## Problem
A `vitr rank` call with the `jev` engine can run for 120 seconds by default before it stops, and it
can run longer: when the Jev command has started its own child process (for example a credential
helper) that still holds the output pipe, `subprocess.run` kills only the command after its timeout
and then waits for the pipe to close, so the call does not stop at its bound.

## Cause
`[ranking.jev] timeout` defaults to 120 seconds (`config.DEFAULT_JEV_TIMEOUT`), and
`ranking.run_jev` uses `subprocess.run(timeout=...)`, which kills the direct child only and then
reads its pipes to end of file.

## Recommended change
`[ranking.jev] timeout` defaults to 25 seconds. `ranking.run_jev` starts the command in its own
process group and, when the timeout passes, kills the whole group, reaps it and returns at once;
the call then reports `ERROR` with the reason "The Jev command did not answer within <n> seconds"
and records the run. Design "Ranking", decision 0014 and the README state the 25-second default
and that the timeout stops the command and every process it started. Version 0.0.20.

## Tests
- tests/test_ranking.py
