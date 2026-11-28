# Reviewer instructions for Vitr

Vitr reviews its own changes. Apply the constitution literally. Apply the review process design
(`Vault/docs/design/review-process.md`) for what Vitr does and the architecture
(`Vault/docs/architecture.md`) for where it is done; the design defines every contract.

Always high risk:

- Anything that makes the architecture refuse a model step, caches or reuses an answer, adds the
  corpus to request identity, or lets a non-code change affect a review.
- A reviewer input that can change the reviewer's role or schema.
- A fallback that substitutes an engine, extension, credential or file the project did not name.
- Project-specific knowledge or private content in Vitr's code, package data or specifications.
- A dependency outside the standard library in the core.

Good changes here are small, keep the JSON contracts stable within a version, keep the command
line and MCP results identical, and come with unit tests under `tests/`.
