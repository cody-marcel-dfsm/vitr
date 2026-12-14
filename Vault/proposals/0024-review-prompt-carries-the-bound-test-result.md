# A review is given the test result it requires

Owner direction, Cody, 2026-12-14: Vitr "should verify everything in 1 round"; a round that cannot
finish is Vitr failing its job.

**Problem.** `vitr review` of Vitr's own specification `correct-proposal-drafts-record-call-timing-
and-use-medium-re.json` at commit ffae412 ended INCOMPLETE: "The supplied review input contains no
native test-matrix result bound to candidate commit ffae412… and specification seal 10ceb96b…", although
`vitr test` had recorded APPROVED for that seal and code digest three minutes earlier. Across
2026-12-07..14, 51 of 366 reviews ended INCOMPLETE.

**Cause.** `steps.assemble_review` reads `store.test_result(seal, code_sha)` only to refuse a review
whose policy requires a passing test, and never puts it in the prompt; the prompt carries the
specification, candidate, diff, open findings and request, while the trusted delivery bootstrap tells
the reviewer to evaluate "relevant bound execution evidence" (`delivery.prepared`).

**Recommended change.** `assemble_review` always reads the test result bound to the specification's
seal and the candidate's code digest, and every review prompt (each cohort) carries it as the data
item `native test result`: its binding statement, `commit`, `code_sha256`, `spec`, `verdict`, `time`,
`context`, `uncommitted_code_paths`, and per test `id`, `target`, `outcome`, `exit` and the last 2,000
characters of its output (`steps._test_evidence`, `TEST_OUTPUT_TAIL`). When none is recorded, the item
says so plainly, so the reviewer reports missing execution evidence from the input instead of from its
absence. The policy refusal is unchanged. The review-process design's "Delta review" states that each
review prompt carries the bound test result. Test: `tests/test_draft_correction.py`
(`test_review_prompt_carries_the_bound_test_result`: an untested candidate's prompt says no result is
recorded; after `vitr test` the prompt carries the passing target and outcome). Released together with
the 0.0.12 change already committed (same package version, not yet published).
