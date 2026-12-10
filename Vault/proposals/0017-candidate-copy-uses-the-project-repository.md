# The candidate copy uses the project's one repository, and tests use an in-process Git fake

Revises the specification of proposal 0016 (`Vault/specs/vitr-test-and-vitr-check-run-the-committed-candidate-in-a-gi.json`).

**Problem:** Every `vitr test` and `vitr check` creates a new Git repository: `gitio._git_view` runs `git init` in the candidate copy under `.vitr/runs/candidate-…` and fills it with the project's refs, remotes and alternates, and Vitr's own tests create a throwaway repository per test (`tests/helpers.py` `Project` runs `git init`; `tests/test_committed_candidate.py` also adds a linked worktree). The maintainer's direction of 2026-12-10 is that a machine holds exactly one code line per project: "we don't have throw away repositories. you should have exactly 1 code line on this machine", so tests and tools never create a repository (`git init`, `clone`, bare origins or worktrees).

**Cause:** Proposal 0016 gave the tests' Git commands a view of the candidate by building a second repository, and the test suite reaches `gitio` through real repositories because `gitio` has no seam a test can supply in process.

**Recommended change:** The candidate copy is a plain directory of the commit's files, and the runner's Git commands use the project's one repository: Vitr writes a Git index file of the commit beside the copy (outside it, in the same run directory) from the project's object store, and the runner starts with `GIT_DIR` naming the project's Git directory, `GIT_WORK_TREE` the copy and `GIT_INDEX_FILE` that index, so `git ls-files` lists exactly the commit's paths, `git rev-parse HEAD` is the candidate and `git status` is clean. Vitr's tests reach `gitio` through an in-process fake of its repository interface (commits held in memory, the working tree a plain temporary directory), and `gitio`'s own Git plumbing is tested read-only against the repository Vitr's tests run from.

## Governing design

- Proposals 0015 and 0016 and their specifications: the candidate is the committed `HEAD`, evaluated exactly; uncommitted content never enters it; `check` and `test` never refuse uncommitted work; the tests' Git commands see the candidate.
- Constitution rule 5, **A review binds to code**, and governance principle 7, **Corrals guide the flow**.
- `Vault/docs/design/review-process.md`, "Running the committed candidate", and `Vault/docs/architecture.md` (`gitio.py` row, `test` and `check` flows, trust boundaries): amended by this change.

## Contract

- `gitio.materialize(root, commit, destination)` writes exactly the commit's files into `destination` and nothing else (no `.git`). Its behavior for working-tree copies, modes, symbolic links and submodule entries is unchanged.
- `gitio.candidate_environment(root, commit, work_tree, index) -> dict[str, str]` writes `index`, a Git index file of `commit` refreshed against `work_tree`, through the project's repository as the caller's environment names it, and returns the runner's Git environment: `GIT_DIR` (the project's absolute Git directory), `GIT_WORK_TREE` (`work_tree`) and `GIT_INDEX_FILE` (`index`), plus absolute forms of `GIT_COMMON_DIR`, `GIT_OBJECT_DIRECTORY` and `GIT_ALTERNATE_OBJECT_DIRECTORIES` when the caller's environment sets them, so a relative value keeps naming the same directory from the copy. Vitr's own commands write only `index`: the project's refs, `HEAD`, index, configuration and object store are unchanged.
- `gitio.GIT_REDIRECTS` stays the one list of path-valued Git variables (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_COMMON_DIR`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`). `steps` saves the caller's values of exactly these, sets the values `candidate_environment` returned for the tests, and restores the caller's values (set or absent) however the run ends. `GIT_NAMESPACE`, which names no path, keeps the caller's value.
- `gitio.listed(root) -> list[str]`: the project's tracked paths and its untracked paths that are not ignored (the listing `corpus` reads today through a raw `git ls-files` call).
- `steps`: each run directory `.vitr/runs/candidate-<commit>-<random>/` holds `files/` (the copy, where the runner starts) and `index`, and is removed however the step ends.
- `HEAD` in the tests is the project's `HEAD` at the time of each command. `test` and `check` resolve `HEAD` as the candidate when the step starts, so the tests see `HEAD` as the candidate and a clean status; a commit made in the project while the tests run moves it, as for tests run in the checkout. The project's refs, current branch and remote settings are the project's environment, outside the code digest.
- The tests' Git commands act on the project's one repository, as they do when the project runs its tests in its own checkout: a test that writes through Git (commit, tag, configuration, checkout) changes the project's repository. Only Vitr's own commands write nothing into it. The tests see the candidate while they inherit the runner's environment; a command started with a cleared environment discovers the project's repository from the copy's location and reads the project's working tree and index.
- Results, records, verdicts and the code digest are unchanged.

## Criteria of the revised specification

Proposal 0015's criteria A1 to A8 and A6's same-JSON rule keep their tests (moved onto the fake where they build a project). Of proposal 0016's criteria:

- A5 is replaced: the copy holds exactly the commit's files, with no `.git` directory.
- A7 keeps its rule for the run directory (`files/` and `index` inside it, removed however the step ends).
- A9 is replaced: the documents state the design in this contract.
- A10 is replaced: in the copy under the returned environment, `git ls-files` lists exactly the commit's paths, `git rev-parse HEAD` is the candidate and `git status --porcelain --untracked-files=no` is empty; the project's refs and remotes are the project's own. The detached-`HEAD` rule is withdrawn: there is one `HEAD`, the project's.
- A11 is replaced: building the candidate index writes nothing into the project's repository, including when the caller's environment sets `GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE` naming the project.
- A12 is replaced: the runner sees the returned environment, and the caller's values of `GIT_REDIRECTS` are restored after a passing, a failing and an unstartable run.

## Changes

- `src/vitr/gitio.py`: remove `_git_view` and `_plain_environment`; add `candidate_environment` and `listed`; split ls-tree parsing, status parsing and writing the entries into pure functions that tests reach without Git.
- `src/vitr/steps.py`: the run directory layout and the runner environment above.
- `src/vitr/corpus.py`: `_code` uses `gitio.listed`.
- `tests/` as a whole: `tests/fakegit.py` (new) is the in-process fake of `gitio`'s repository functions (`resolve`, `exists`, `tree`, `show`, `diff`, `export`, `materialize`, `candidate_environment`, `uncommitted`, `listed`), keyed by project root, with Git's blob ids, `.gitignore` handling and tracked paths that stay tracked; roots it does not hold reach the real functions. `tests/helpers.py` `Project` is a plain temporary directory whose commits the fake holds, with `head()` and `commit_count()`; `tests/conftest.py` installs the fake for the session; child processes started by tests (`test_index_concurrency`, `test_index_status`) install it from the project's working tree. Every module that builds a project through `helpers` keeps its tests unchanged apart from those helpers; `tests/test_committed_candidate.py` moves its Git-view tests to `tests/test_gitio.py`.
- `Vault/docs/design/review-process.md`, `Vault/docs/architecture.md`: state the design in this contract, in positive wording; the Git-view repository leaves them.
- `Vault/docs/decisions/0010-one-repository-per-project.md` (new): the decision, with the Git-view repository and throwaway test repositories as the rejected options.

## Tests

`tests/test_gitio.py` runs the real `gitio` functions read-only against the repository Vitr's tests run from, and passes both in a plain checkout and inside a candidate copy reached through the runner's environment:

- `test_repository_functions_read_head`: `resolve("HEAD")` is 40 hex; `exists` is true for it and false for an absent id; `resolve` of an unknown name fails with `VitrError`; `tree`, `show` and `export` agree on `HEAD`; `diff` of `HEAD` with itself is empty and from the empty tree is not; `listed` contains every `tree(HEAD)` path present in the working tree and no `.vitr/` path; `uncommitted` returns a sorted list.
- `test_materialize_writes_the_head_commit_byte_exact`: `materialize` at `HEAD` writes exactly `tree(HEAD)`'s paths, each hashing to its blob id, with no `.git`; forcing every file through `cat-file --batch` gives the same result.
- `test_entries_are_written_with_their_modes`: pure: executable, symbolic link, submodule (empty directory), a matching working-tree file (copied) and a differing one (written from the blob reader).
- `test_candidate_environment_lists_the_commit_and_leaves_the_project_repository_unchanged`: with the returned environment, `git ls-files` in the copy equals `tree(HEAD)`, `git rev-parse HEAD` is `HEAD`, `git status --porcelain --untracked-files=no` is empty, a file added to the copy is unlisted; the project's refs, `HEAD`, configuration and index bytes are unchanged; with a caller environment setting `GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE` to the project and a relative `GIT_OBJECT_DIRECTORY`, the returned values are absolute and the same holds.
- `test_status_and_listing_parsers`: pure: modified, staged, deleted, untracked and renamed status entries; regular, executable, symbolic-link and submodule ls-tree entries.
- `test_fake_conforms_to_git`: a fake repository holding `HEAD`'s materialized files answers `tree` with the real `tree(HEAD)` paths and blob ids, and a tracked path that a `.gitignore` names stays tracked.
- `test_no_test_or_tool_creates_a_repository`: no file under `src/` or `tests/` runs `git init`, `git clone` or `git worktree add` (the scan builds its patterns so it does not match its own text).

In `tests/test_committed_candidate.py`:

- `test_runner_sees_the_candidate_environment_and_the_caller_environment_is_restored`: a recording runner starts in `files/` and sees the returned environment; the caller's values of `GIT_REDIRECTS` (set and absent) return after a passing, a failing and an unstartable run.
- `test_documents_and_skill_describe_the_committed_candidate`: asserts the new design wording.
