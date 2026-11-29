# A range check for builds, and the project's own Python for pytest

**Problem:** A build that adopts Vitr has to find the sealed specification a change carries, verify
it and run its tests, and Vitr gives it no step for that, so every project's CI would script its
own range logic over `vitr verify` and `vitr test`. Separately, the `pytest` runner runs tests with
the interpreter Vitr is installed in, so a project whose tests need their own installed packages
(BOS's backend, for one) cannot run them through `vitr test`.

**Cause:** The first build gave the build its inputs (the seal and the named tests) without the
step that selects them from a commit range, and the pytest runner was written against Vitr's own
repository, where Vitr's interpreter is the project's.

**Recommended change:** Add a deterministic `vitr check --base <commit> [--context <context>]`
step (`steps.check`, CLI and MCP) that reviews the range from `base` to `HEAD`: it lists the code
paths (by `[code]`) that differ between the two trees and the specification files (`.json` under
`[project] specs`) added or modified in the range; when code changed and no specification did, it
rejects with a problem naming the changed code; it verifies each changed specification and runs
its tests through the existing `test` step at `HEAD` (which already refuses uncommitted code), and
approves only when every specification verifies and every test passes; a range with no code
change and no specification approves with nothing to run. The result lists the base, the commit,
the changed code paths, and each specification's path, seal, problems and test verdict. Add an
optional `[tests] python` setting (a command name or a path relative to the project root) that
the `pytest` runner uses in place of Vitr's interpreter. Document both in the design's step and
configuration sections and the README's step list, and cover them with unit tests in `tests/`:
a code change without a specification, a docs-only range, a valid specification whose tests pass
and fail, an invalid specification, the MCP tool, and the runner using the configured interpreter.
