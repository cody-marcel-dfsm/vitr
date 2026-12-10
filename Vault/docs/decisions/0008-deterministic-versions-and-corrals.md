# 0008: Deterministic versions, corrals and project-only classifications

Status: accepted, 2026-12-09.

## Decision

Versions are deterministic. The code that sets Vitr's package version increments only the last component, and no code changes a format version such as `vitr-spec/1` or `vitr-receipt/1`. A major upgrade is a defined process that extends that code when it happens. Constitution governance principle 4 states this.

Vitr's processes are corrals: they guide work in the right direction, report every finding at once and keep the work moving; only a high-risk finding stops a change, as constitution rule 6 states. A design includes the tooling it needs within its own scope, and whatever is found broken is fixed, whoever last touched it. Constitution governance principle 7 states this.

Classifications carry the project's protected effects and authentication impact only. Verification neither requires nor rejects the retired `api_version` and `api_version_request` keys, so earlier specifications keep verifying. A project that treats a public contract as protected names it in its own protected-effect list.

## Rejected options

- **Format versions changed only on request.** Rejected: the maintainer set versioning as deterministic code, with nothing written as requiring an explicit request for a version change.
- **An API-version request classification.** Rejected: public API versions are a consuming project's vocabulary, which constitution rule 1 keeps out of Vitr, and no code changes a public API version, so there is no request to record.
