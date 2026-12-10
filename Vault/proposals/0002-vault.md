# Vitr's knowledge in a Vault

**Problem:** Vitr's knowledge is spread across `docs/`, `proposals/` and `specs/`, with no
architecture document describing its components and data flow, and a constitution that covers
Vitr's own rules but none of the governance principles its reviewer is meant to enforce (one owner
per concern, approved facts only, contract-first design, a format-version request rule, evidence-based
approval, no secrets in public source).

**Cause:** The repository grew from a single design document; knowledge placement was never set.

**Recommended change:** Move the design, decision records, reviewer instructions, topic map,
proposals and specifications into `Vault/` (`Vault/docs/design/review-process.md`,
`Vault/docs/decisions/`, `Vault/docs/vitr-reviewer.md`, `Vault/docs/vitr-topics.toml`,
`Vault/proposals/`, `Vault/specs/`), with `Vault/README.md` as the index and `Vault/tmp/` ignored
for working files. Add `Vault/docs/architecture.md` describing Vitr's modules, the flow of each
step, the JSON contracts, records and extension points. Replace `docs/CONSTITUTION.md` with
`Vault/docs/CONSTITUTION.md`: Vitr's ten rules plus generic, anonymized governance principles
adopted from established project constitutions, naming no product, person or organization.
Point `vitr.toml`, the topic map and the README at the new paths. No code changes.
