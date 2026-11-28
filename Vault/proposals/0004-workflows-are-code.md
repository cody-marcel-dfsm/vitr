# GitHub workflows are code

**Problem:** Vitr's `[code] include` lists only `src/**`, `tests/**` and `pyproject.toml`, so a
repair to a GitHub workflow keeps the same code digest and request identity as the round it
repairs, and Vitr records the repair review as a repeat event that counts against its quality
record. The workflows run Vitr's tests, build the package and hold release permissions, so they
determine what is built and published.

**Cause:** `[code] include` was set before the repository had workflows.

**Recommended change:** Set `[code] include` in `vitr.toml` to `["src/**", "tests/**",
"pyproject.toml", ".github/workflows/**"]`. `vitr.toml` itself stays outside the code set: it is
configuration read live, which constitution rule 4 keeps out of request identity. The generic
`[code]` example in the review process design stays unchanged. No change to Vitr's source or
tests. Earlier receipts stay bound to the identities they recorded; reviews from this commit on
use the wider code set.
