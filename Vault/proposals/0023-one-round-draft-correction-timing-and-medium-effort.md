# Propose corrects its own draft in one run, every model call records its round trip, reviewers think at medium

Owner direction, Cody, 2026-12-14: "vitr should not have repeated rounds. it should verify everything
in 1 round. If there new finding a no new code, vitr has failed its job"; "the probklem isn't time its
thorough ness"; "I don't want to change the model … I want to use the fast models. You can use medium
reasoning though. None is wrong"; "Drafting errors came back as rounds. That shouldn't happen. Fix
that so we have proper accounting. I want to measure round trip time on a per call basis … I want to
understand if it's ask versus review."

**Problem.** A propose round ends whenever Vitr's own deterministic checks refuse the specification
the reviewer drafted (a runner-refused test target, an acceptance criterion without a test, a required
field, a reconciliation obligation, private text), so drafting errors reach the caller as rejected or
INCOMPLETE rounds counted like proposal problems: production-utilities' staging-checks proposal on
2026-12-13 took 13 rounds, four of them refusals of Vitr's own draft ("acceptance criteria without a
test: C10", "test path … does not exist"). No run records how long a call took or where the time went,
so ask, propose and review cannot be compared. The reviewer runs at the lowest efforts (`none`,
`low`); across 2026-12-07..14, Luna at `none` reported 1.1 findings per complete propose against 2.1
for Haiku at `low`, and 30% of its proposes ended INCOMPLETE.

**Cause.** `steps.complete_propose` evaluates the answer and writes the run's outcome in one pass, so
the command line has no point at which to ask the reviewer again; `steps.ask`, `steps.propose` and
`steps.review` measure nothing; the 2026-12-10 direction set the lowest effort each CLI accepts
("Engines" in `Vault/docs/design/review-process.md`, proposal 0019).

**Recommended change.**

1. *Draft correction inside the run.* Split the evaluation of a complete propose answer into the pure
   `steps._evaluate_propose` (findings, verdict, sealed document, verification problems and `draft`:
   every refusal by `_field_gaps`, `specs.reconciliation_problems`, `_target_gaps`, `specs.verify` and
   `specs.privacy_problems`). The draft is built and verified even when findings block it: a blocked
   answer's draft is verified as an in-memory sealed copy without its blocking high findings (only a
   proposal revision resolves those), so verification and privacy refusals are known before the one
   correction and nothing blocked is ever written. `complete_propose` takes an optional `correct(answer, refusals)`: when
   `draft` is non-empty it calls it once, validates the corrected answer against the same schema,
   keeps the refused draft as `draft-answer.json` and the corrected one as `answer.json`, and assesses
   the corrected answer instead. The run records `draft_correction = {refused, corrected, seconds,
   remaining}`; findings that come from draft checks carry `source: "draft"`. Command-line `propose`
   supplies `correct`: a fresh reviewer session in the run's `draft-correction/` directory, given
   `Prompt.draft_correction(draft, refusals)` — the same prompt with the trusted resource
   `reviewer/propose-correction.md` added to its prefix and the earlier draft and refusals added as
   data — delivered through `delivery.materialize` like every prompt. MCP completion has no
   `correct` and records `{refused, corrected: false}`. A proposal whose own findings block, with no
   draft refusal, causes no correction. Correction runs at most once per run.
2. *Per-call round trip.* Command-line `ask`, `propose` and `review` time consecutive phases
   (`assemble`, `reviewer`, `evaluate` and `draft_correction` for a corrected propose, `complete`), and
   record `timing = {round_trip_seconds, phases}` on the run record and the returned result; a review's
   `reviewer` phase also lists each cohort's own `reviewer_seconds`. `vitr status` adds
   `quality.timing` (per step: timed runs, median round trip, median seconds of each phase) and
   `quality.draft_corrections` (`corrected`, `remaining`, `uncorrected`). Command-line timing carries
   `source: "command"`. MCP model calls are timed in `mcp.call` through
   `steps.record_caller_timing` with `source: "caller"`: assembling records `assemble` and its end time
   (on the run and its pending record, which completion writes back), and completing adds `reviewer`
   (wall-clock time from that assembly to the completion, the calling agent's own review) and
   `complete`, with `round_trip_seconds` their sum.
3. *Medium effort, same fast models.* Vitr's `vitr.toml` keeps `gpt-6-luna` and `claude-haiku-5-5` and
   sets `efforts = { codex = "medium", claude = "medium" }`; the `vitr init` starter sets
   `efforts = { claude = "medium" }`. This change amends `Vault/docs/design/review-process.md` and
   includes it: in "Engines" the paragraph beginning "Owner direction, Cody, 2026-12-10: the reviewer
   runs in the "cheapest possible mode, optimized for speed"" is replaced by: "Owner direction, Cody,
   2026-12-10 and 2026-12-14: the reviewer runs on the cheapest, fastest model each engine accepts, at
   effort `medium` ("I want to use the fast models. You can use medium reasoning though. None is
   wrong"). A project lists the faster engine first. Vitr's own `vitr.toml` runs codex with
   `gpt-6-luna`, then claude with `claude-haiku-5-5`, both at effort `medium`, and `vitr init` starts
   a project with claude, `claude-haiku-5-5` and `medium`." The configuration example's `efforts`
   line becomes `efforts = { codex = "medium", claude = "medium" }`. The change settles the effort
   through the decision process: it adds the accepted decision record
   `Vault/docs/decisions/0012-reviewer-effort-medium.md` (Status: accepted on owner direction, Cody,
   2026-12-14, quoted above; the reviewer keeps the fastest models of
   `Vault/proposals/0019-reviewer-model-and-effort.md` and runs each at `medium`, replacing that
   proposal's `none`/`low` effort selection; evidence: the 2026-12-07..14 per-model finding and
   INCOMPLETE rates in **Problem**). The design passage above cites that record.
4. *Release version.* This change is released: `src/vitr/__init__.py` advances `__version__` from
   `0.0.11` to `0.0.12`, the next patch number under "Packaging" ("Package versions stay on 0.0.x;
   each release advances the patch number").

The design's "Lifecycle" step 2 and a new "Round trip timing" passage under "Commands" state items 1
and 2. Tests: new `tests/test_draft_correction.py` (corrected draft approved in one run with both
answers kept; uncorrectable refusal reported with `source: draft`; uncovered criterion corrected
instead of INCOMPLETE; proposal findings alone cause no correction; MCP records the uncorrected
refusal; phases and round trip recorded for ask, propose and review; status medians and draft
accounting) and `tests/test_runner_targets.py` (the refused target is validated again after
correction, and a blocked refused draft is never written, replacing the former "no sealing" mock
because the blocked draft is now sealed in memory to verify it); `tests/test_engines.py` (starter and
Vitr's own efforts are `medium`; the design states the 2026-12-14 direction and decision 0012);
`tests/test_draft_correction.py` also covers MCP timing and a blocked answer whose uncovered criterion
and refused target are both corrected in one run; `tests/helpers.ScriptedEngine` returns the refused draft unchanged when a correction has
no scripted answer, so every existing refusal test still proves its final refusal.
