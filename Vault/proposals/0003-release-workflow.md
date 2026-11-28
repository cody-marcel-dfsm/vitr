# Tested releases with plugin bundles

**Problem:** The publish workflow builds and uploads a release to PyPI without running the test
suite, no workflow tests pushes or pull requests, and the Claude Code and Codex plugin bundles
that `vitr skills bundle` writes are never built for a release.

**Cause:** The workflow was written to reserve the package name before the core existed.

**Recommended change:** Add `.github/workflows/tests.yml`, which runs `python -m pytest` on every
push and pull request with Python 3.11 and 3.13 after `pip install -e .`. Make
`.github/workflows/publish.yml` run the same tests as a first job that the publish job needs, and
add a bundles job, after publish, that builds the wheel, installs it, runs
`vitr skills bundle claude` and `vitr skills bundle codex`, zips each into
`vitr-<client>-plugin-<version>.zip` and attaches both to the GitHub release with `gh release
upload`, with `contents: write` only on that job. The publish job keeps its `id-token: write`
trusted publishing and the `pypi` environment. No Vitr code or test changes; only the two
workflow files change.
