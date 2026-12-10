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
base..commit` that changes a `[code]` path (each merge's change set taken against its first parent)
and carries a `Spec:` trailer naming it, as `git log --format=%(trailers:key=Spec,valueonly)` reads
trailers (key case-insensitive, several allowed, each value whitespace-trimmed and compared exactly
with the specification's repository-relative path). A specification no such commit names runs at
`commit`, as today. Commits that change only non-code paths, and edits of the specification file
itself, never select or move a specification's own commit. `check` groups active specifications by
own commit, builds one candidate copy per distinct own commit, runs each distinct target once per copy
in first-appearance order and records each specification's result against its own commit's code;
range code and specification problems, replacement components and the result's fields are unchanged.
`gitio.specification_commits(root, base, commit, paths, include, exclude)` computes them from one
`git log`. This amends the architecture's `check` paragraph and the review-process range-check rules
("one candidate copy shared by the run", "runs once on `HEAD`'s code") to per-own-commit copies with
targets shared within each copy; `vitr test <spec>` is unchanged. Tests in `tests/test_check.py`: a
later commit deleting an earlier specification's target leaves it approved; a later code commit
breaking an earlier specification's code leaves it approved while the later specification fails on
its own targets; a later commit changing only the specification file, or code plus that file without
its trailer, leaves its own commit, outcome and recorded code digest unchanged; specifications sharing
an own commit share one copy and run each target once; a specification no code commit names runs at
`commit`.
