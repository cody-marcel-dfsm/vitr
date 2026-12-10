# A range check tests each specification at its own commit

Owner direction, Cody, 2026-12-10: "Sessions will mingle commits and that is totally normal part of
the system NOTHING SHOULD BLOCK OR FAIL A VALIDATION BECAUSE OF IT".

**Problem.** `vitr check --base B` runs every changed specification's tests on the range's last
commit, so one session's later commit fails another session's specification. On 2026-12-10 the
production-utilities release check over 26 interleaved commits reported six specifications "tests
REJECTED": each named `tests/test_remote_validation.py` or `tests/test_jenkins_toolsets.py`, which a
later commit by another session retired, while every one of their targets passed at the commit that
carried the specification.

**Cause.** `steps.check` builds one candidate copy of `commit` and runs every active specification's
targets there (architecture "`check`" paragraph: "in one candidate copy shared by the run";
`Vault/docs/design/review-process.md` range check: "runs once on `HEAD`'s code ... in one candidate
copy"); a specification's own commit is never located.

**Recommended change.** Each active specification (a surviving tip of its replacement component) runs
at its own commit, chosen from commits that change code, never from specification or other non-code
file edits (Constitution rule 5). Its own commit is the newest commit of `git rev-list --topo-order
base..commit` (a merge's changes taken against its first parent, renames as a delete and an add) that
changes a `[code]` path other than the range's specification files and carries a `Spec:` line naming
it. A `Spec:` line is any line of the full commit message whose key, before the first colon, is
`Spec` in any case after trimming, with the trimmed value compared exactly with the specification's
repository-relative path; Git's own trailer parser is not used, because on production-utilities only
7 of 53 commits with a `Spec:` line end with it (most end with a `Co-Authored-By:` paragraph). A
specification no such commit names runs at `commit`, as today. `gitio.specification_commits(root,
base, commit, paths, include, exclude)` reads one `git log -z --raw --no-abbrev` whose records are
framed by content Git guarantees: NUL never occurs in a message or path, each commit is a `C<sha>`
token followed by its message token, and each changed path follows a raw-status token, so no
character inside a message or path is taken for a separator. `check` groups active specifications by
own commit, builds one candidate copy per distinct own commit, runs each distinct target once per copy
in first-appearance order and records each specification's result against its own commit's code; a
copy is removed on success and failure, including when building it fails, and a group that does not
complete for any reason, a runner's own exception included, makes the check `ERROR` with no verdict,
keeping the original failure's type and message and naming every specification whose tests did not
complete; `tests/test_committed_candidate.py`, which expected a runner's `ZeroDivisionError` to
propagate from `check`, asserts that `ERROR` instead. Range code
and specification problems, replacement components and the result's fields are unchanged; `vitr test
<spec>` is unchanged. This amends the architecture's `check` paragraph and the review-process
range-check rules ("one candidate copy shared by the run", "runs once on `HEAD`'s code") to
per-own-commit copies with targets shared within each copy. Tests in `tests/test_check.py`: a later
commit deleting an earlier specification's target leaves it approved; a later code commit breaking an
earlier specification's code leaves it approved while the later specification fails on its own
targets; a later commit changing only the specification file, or code plus that file without its
`Spec:` line, leaves its own commit, outcome and recorded code digest unchanged; a `Spec:` line
followed by a `Co-Authored-By:` paragraph is read; specifications sharing an own commit share one copy
and run each target once; a specification no code commit names runs at `commit`; a failed copy or run
is `ERROR`, names every incomplete specification and leaves no copy. Tests in `tests/test_gitio.py`:
the parser on crafted output with separator-like characters in messages and paths, and Git's real
output for `HEAD` alone, so the test needs no history beyond the candidate commit.
