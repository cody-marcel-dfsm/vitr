# The candidate copy is a Git view of the commit

Revises the specification of proposal 0015 (`Vault/specs/vitr-test-and-vitr-check-run-the-committed-candidate-and-rep.json`).

**Problem:** Since proposal 0015, `vitr test` and `vitr check` run a specification's tests in a plain copy of the commit's files under `.vitr/runs/`. Project tests that ask Git about the candidate (`git ls-files`, `git rev-parse`, `git status`, remote refs) then run inside an ignored directory of the enclosing working tree: `git ls-files` returns nothing, so they fail on a correct candidate. An adopting project's tests failed this way on 2026-12-09 (`git ls-files specs` empty in `.vitr/runs/candidate-…`). When a project binds Git through the environment (for example by setting `GIT_DIR` and `GIT_WORK_TREE`), the tests' Git commands would instead read the project's working tree, which is exactly the uncommitted content the copy keeps out.

**Cause:** The copy carries the commit's files but no repository, and the runner inherits the caller's Git environment.

**Recommended change:** After writing the files, `gitio.materialize` makes the copy a Git repository of the commit that shares the project's object store: `git init`, an `objects/info/alternates` entry naming the project's object directory, the project's refs and remote URL and fetch settings copied, `HEAD` attached to the same branch when the project's `HEAD` branch names the commit and detached at the commit otherwise, and an index read from the commit and refreshed, so `git status` in the copy is clean and `git ls-files` lists exactly the commit's paths. Vitr writes nothing into the project's own repository. The runners start with the Git variables that redirect a repository (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_COMMON_DIR`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`, `GIT_NAMESPACE`) removed from their environment, so the tests' Git commands read the copy.

## Governing design

- Proposal 0015 and its specification: the candidate is the committed commit, evaluated exactly; uncommitted content never enters it.
- Constitution governance principle 7: processes keep work flowing; a correct candidate must not fail because of how Vitr runs it.
- `Vault/docs/design/review-process.md`, "Running the committed candidate": amended by this change.

## Changes

- `src/vitr/gitio.py`: `materialize` adds the Git view.
- `src/vitr/steps.py`: runners run with the redirecting Git variables removed from the environment and restored afterwards.
- `tests/test_committed_candidate.py`: the tests below.
- `Vault/docs/design/review-process.md`, `Vault/docs/architecture.md`: the copy is a Git view of the commit.

## Tests

All of proposal 0015's tests still pass, and in `tests/test_committed_candidate.py`:

- `test_candidate_is_a_clean_git_view_of_the_commit`: in a materialized copy, `git ls-files` lists exactly the commit's paths, `git rev-parse HEAD` is the commit, `git status --porcelain` is empty, `HEAD` names the branch the project is on, the project's remote URL and `refs/remotes/...` refs are present, and the project's repository gains no new ref, object or configuration.
- `test_tests_see_the_candidate_repository_under_a_git_environment`: with `GIT_DIR` and `GIT_WORK_TREE` set to the project, a specification test that runs `git ls-files` sees the commit's paths and not an untracked working-tree file, and the environment is restored afterwards.
