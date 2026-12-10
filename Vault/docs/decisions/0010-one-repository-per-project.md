# 0010: One repository per project

Status: accepted, 2026-12-10.

## Decision

A project has exactly one repository on a machine, and Vitr works through it. Vitr's tools and tests read and write no other repository.

`vitr test` and `vitr check` write the candidate commit's files into a plain directory under `.vitr/runs/` and a Git index file of the commit beside it. The tests run in that directory with the project's one repository as their Git repository: `GIT_DIR` names the project's Git directory, `GIT_WORK_TREE` the copy and `GIT_INDEX_FILE` the commit's index. The tests' Git commands see exactly the commit's paths, `HEAD` at the candidate and a clean status. Vitr's own commands write only the index file in the run directory.

The tests read the project's repository and cannot write it. They run in a child process that the operating system confines before any test starts: the project root, its Git directory, common directory and object directories are read-only there, and the run directory is the one writable place inside them. A Git command a test starts with the inherited environment reads the project's repository with the copy as its work tree, and one started with a cleared environment reads the project's working tree and index; a test that writes through Git, or elsewhere under the project root, fails. A test that works on another repository names that repository explicitly. Where the confinement cannot be established, no test runs and the step is `ERROR`.

Vitr's tests reach `gitio` through an in-process fake of its repository functions: each sample project's commits live in memory and its working tree is a plain temporary directory. `gitio`'s own Git plumbing is tested read-only against the repository Vitr's tests run from, and a conformance test holds the fake to Git's answers at `HEAD`. The proof that a candidate cannot write that repository attempts its writes only inside an established confinement: the call never runs when the confinement is not set up, each attempt is one that leaves nothing behind (a lock file it removes, a ref it deletes, an index entry it removes, a file it unlinks), and the test compares the repository's refs, `HEAD`, index, configuration and status before and after. A host that cannot establish the confinement skips that proof, and the refusal is tested by simulation.

The maintainer set this on 2026-12-10: "we don't have throw away repositories. you should have exactly 1 code line on this machine."

## Rejected options

- **A Git view repository for each run** (proposal 0016): the candidate copy became a repository of its own, sharing the project's objects through alternates and carrying copies of its refs and remote settings. Rejected: every run created a repository, a second code line beside the project's one.
- **A throwaway repository per test.** Rejected: each test created and discarded a repository, and the suite depended on repository creation that the project's machines do not perform.
- **A plain copy with no Git environment.** Rejected: a project's tests that ask Git about the candidate (`git ls-files`, `git rev-parse HEAD`) would read the enclosing working tree, where the copy is an ignored directory, and fail on a correct candidate.
