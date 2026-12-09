# State Vitr's scope, keep its examples generic, and keep the package on 0.0.x

**Problem:** Vitr's README and architecture describe what Vitr does but never state its scope; a reader finds it only in the design's Roles section and constitution rule 1. Several of Vitr's examples and test fixtures carry one adopting project's vocabulary (a `tenant-isolation` protected effect, a `deep_bug_fix` change class, `sanity` stages and a protected-effect list copied from one project), which constitution rule 1 keeps out of Vitr. The package version reads `0.1.0.dev0`, while the maintainer keeps every code line on 0.0.x.

**Cause:** The scope was stated only where the design defines roles, the examples were written from one adopter's configuration, and the version was set before the 0.0.x direction.

**Recommended change:** Add a short "Scope" section to `README.md` and to `Vault/docs/architecture.md` that summarizes, and links to, the ownership already defined in the design's Roles section (`Vault/docs/design/review-process.md#roles`) and constitution rule 1, adding no new ownership claim. Replace the adopter vocabulary in the design's examples and in the test fixtures with synthetic names. Set the package version to `0.0.1.dev0`, amend the design's status line to that version, and record in the design's Packaging section that package versions stay on 0.0.x.

## Governing design

- `Vault/docs/design/review-process.md`, Roles: the project owns its corpus, test layout, validation commands and reviewer instructions; Vitr runs the reviewer and writes specifications, findings and receipts; the build consumes the sealed specification. The new Scope sections restate this and constitution rule 1 ("Each project supplies its own knowledge; Vitr supplies the process"), and link to them.
- `Vault/docs/design/review-process.md`, status line and Packaging: amended by this change, as listed below.
- Constitution governance principle 4: package versions are separate from format versions; `vitr-spec/1` and `vitr-receipt/1` are unchanged.

## Changes

- `README.md`, new "Scope" section after the command list: Vitr supplies the process (its steps, records, indexes and JSON results); each project supplies its knowledge and configuration and runs its own processes on Vitr's results. Links to the Roles section.
- `Vault/docs/architecture.md`, new "Scope" section after the introduction, the same summary, linking to Roles.
- `Vault/docs/design/review-process.md`:
  - Status line: "implemented in 0.0.1.dev0".
  - Packaging: "Package versions stay on 0.0.x; each release advances the patch number."
  - Classifications: protected-effect examples become a public contract, a stored data format or reviewer isolation.
  - Sealed specification and Project configuration examples: change classes `docs`, `bug_fix` and `feature`, stages `["smoke", "integration"]`, protected effects `["public-contract", "stored-data-format", "reviewer-isolation"]`.
- `tests/helpers.py`, `tests/test_cohorts.py`: the fixture protected effect becomes `stored-data-format`.
- `src/vitr/__init__.py`: `__version__ = "0.0.1.dev0"`.

Sealed specifications already in `Vault/specs/` keep the version in their stamps unchanged.

## Tests

`tests/test_version.py::test_package_version_is_0_0_x`: `vitr.__version__` parses as 0.0.x. The existing suite passes with the renamed fixture effect (`tests/test_cohorts.py`).
