# `vitr test` and `vitr check` run the committed candidate and never refuse uncommitted work

**Problem:** `vitr test` refuses to run while the working tree holds any uncommitted code path ("Commit the code before testing", `src/vitr/steps.py` `test`), and `vitr check` fails with `ERROR` when a changed specification's working-tree content differs from `HEAD` and inherits the test refusal (`check`; design "The range check"). In a shared checkout where other sessions always hold uncommitted work, every build check is refused: BOS reports its `ship` refused nine times for paths that are not part of the candidate. This is a blocking barrier, which governance principle 7 (corrals guide the flow) and the maintainer's direction of 2026-12-09 reject: "corrals guiding the process in the right direction, but always flowing, never blocked." The refusal also does not make the run exact: the runner starts in the project root, so a clean status check is the only thing keeping working-tree content out of the evaluated code.

**Cause:** The test runner reads the working tree, so the step guards the candidate's identity by refusing any working tree that differs from the commit, instead of evaluating the commit by its own content.

**Recommended change:** `test` and `check` write the candidate commit's files into a run directory under `.vitr/runs/` (a working-tree file whose content hashes to the committed blob is copied, a copy-on-write clone where the filesystem supports it, and every other file is written from Git), run the tests there with a configuration rooted at that copy, record the result against the commit's code digest as today, and remove the copy. Uncommitted content never enters the candidate. Each result lists the uncommitted code paths it observed in `uncommitted_code_paths`, as information that changes no verdict. `check` reads each changed specification from the commit.

## Governing design

- Constitution governance principle 7, **Corrals guide the flow**: processes report what they find and keep the work moving; only a high-risk finding stops a change (rule 6).
- Constitution rule 5, **A review binds to code**: the evaluated candidate is the named commit's code; non-code and uncommitted files never affect it.
- Constitution rule 7: a test step that cannot start still fails plainly with `ERROR`.
- `Vault/docs/design/review-process.md`, "The range check" and the command table ("Runs the specification's tests on the committed code"): amended by this change.
- `Vault/docs/architecture.md`, the `test` and `check` flows and `gitio.py`: amended by this change.

## Contract

- `vitr test <spec>`: the specification is read from the given path; the code is `HEAD`'s. The result adds `"uncommitted_code_paths": [...]` (sorted `[code]` paths that are modified, staged, deleted or untracked in the working tree; empty when clean). The verdict comes from the candidate's tests alone.
- `vitr check --base <commit>`: each changed specification is read from `HEAD`'s tree; a working-tree copy that differs no longer fails. The result adds `uncommitted_code_paths`. One candidate copy serves every changed specification in the run.
- Runners receive a configuration whose `root` is the candidate copy; `[tests] python` keeps the interpreter resolved against the project root, and the copy sits inside the project root so tools that search parent directories (for example Node's `node_modules` lookup) find the project's installed dependencies.

## Changes

- `src/vitr/gitio.py`: `materialize(root, commit, destination)` writes exactly the commit's files (regular, executable and symbolic links) and `uncommitted(root, include, exclude)` lists uncommitted code paths.
- `src/vitr/steps.py`: `test` runs on a materialized `HEAD` and reports `uncommitted_code_paths`; `check` reads specifications from `HEAD`, materializes once, runs each specification's tests there, reports `uncommitted_code_paths` and removes the copy.
- `tests/conftest.py`: put the candidate's own `src/` first on `sys.path`, so Vitr's own tests import the candidate's code rather than an editable install of the working tree.
- `tests/test_committed_candidate.py` (new): the tests below. Existing tests that expected a refusal change to expect the candidate's verdict.
- `Vault/docs/design/review-process.md`, `Vault/docs/architecture.md`: the steps evaluate the committed candidate and report uncommitted code paths.

## Tests

`pytest tests/` passes, including, in `tests/test_committed_candidate.py`:

- `test_check_with_dirty_tree_returns_candidate_verdict`: a committed candidate whose tests pass, with an uncommitted edit that would make them fail, gives `check` `APPROVED` and lists the dirty path in `uncommitted_code_paths`.
- `test_check_dirty_tree_cannot_rescue_failing_candidate`: a committed candidate whose tests fail, with an uncommitted edit that would make them pass, gives `REJECTED` and lists the dirty path.
- `test_test_step_reports_untracked_code_without_refusing`: an untracked code file does not stop `vitr test`; it is listed and absent from the candidate.
- `test_check_reads_specification_from_commit`: a changed specification edited in the working tree after commit is checked as committed.
- `test_materialize_writes_exactly_the_commit`: modified, deleted, untracked, executable and symbolic-link paths are written as committed.
