# A review reads its specification's own commits

Owner direction, Cody, 2026-12-10: "Sessions will mingle commits and that is totally normal part of
the system NOTHING SHOULD BLOCK OR FAIL A VALIDATION BECAUSE OF IT".

**Problem.** `vitr review` diffs the whole candidate from the specification's `base` (or the previous
round's commit), so another session's interleaved commits are reviewed as part of the specification.
On 2026-12-10 production-utilities' release-image specification was rejected twice with high findings
about model-credential validation (commits e0ec2f5 and 9ec6a01 of another session, carrying their own
`Spec:` line), even with `--commit` set to the specification's own last commit.

**Cause.** `steps.assemble_review` computes `changed` and the prompt's diff from `since..commit`
over the whole tree; it never distinguishes the specification's own commits from others'.

**Recommended change.** A review's changed code paths and diff come from the specification's own
commits in `since..commit`: the commits that change a `[code]` path other than specification files
and carry a `Spec:` line naming it, read with the same `git log` framing and `Spec:` line rule as
`gitio.specification_commits` (proposal 0021). `changed_code_paths` is the union of the `[code]`
paths those commits change (each against its first parent), the diff is each own commit's own patch
over those paths, oldest first, and the candidate data lists the own commits with an instruction that
other sessions' commits interleave on the line: the review covers these changes, the code they rely
on and the downstream consumers they affect (read from the exported candidate, as the delta-review
design already requires), and every open finding, and reports no defect that only another commit's
change introduced. `src/vitr/reviewer/review.md` carries the same boundary. Ownership is decided over `base..commit`: a specification some commit there names is owned, and
its delta is its own commits in `since..commit`, which may be empty (a round with no new own code
commit reviews no changed paths and still assesses every open finding). A specification no commit in
`base..commit` names has no ownership evidence and is reviewed as today, over the whole
`since..commit` change; `Vault/docs/design/review-process.md` states both cases. The review still binds to the candidate commit and its code digest, cohorts
split the own paths, and series, findings and receipts are unchanged. A new
`gitio.own_commits(root, base, commit, path, include, exclude, ignore)` returns the own commits with
their code paths from one `git log`. `Vault/docs/design/review-process.md` states the rule. Tests in
`tests/test_review_own_commits.py`: interleaved commits of another specification are absent from
changed paths and diff, a later round reviews only own commits since the previous round, an owned
specification with no new own commit reviews an empty delta with its open findings, and a
specification no commit names is reviewed over the whole change; tests in
`tests/test_gitio.py` cover `own_commits` on crafted output.
