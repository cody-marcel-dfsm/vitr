# 0002: Every request is assessed fresh; repeats are quality events

Status: accepted, 2026-11-27.

## Decision

Vitr never caches or reuses an answer. When a request arrives with the same identity as an
earlier one, the earlier attempt failed to settle it. Vitr links the attempts, gives the earlier
ones to the reviewer as context, and records a repeat event with a cause.

## Rejected options

- **Reuse the earlier answer for identical inputs.** Rejected: an incomplete answer reused forever
  can never finish.
- **Fingerprint the knowledge base into request identity.** Rejected: the corpus changes
  continuously, so identities would never match and repeats would never be detected.
- **Detect inputs changing during a run.** Rejected: each issue of a command is its own run with
  its own inputs.
