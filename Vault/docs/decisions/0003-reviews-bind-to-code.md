# 0003: Reviews bind to the candidate's code

Status: accepted, 2026-11-27.

## Decision

Request identity applies to `review`. It is the digest of the review request text and the content
of every code path, as the project's `[code]` patterns define them, in the commit under review.
Commits that differ only in non-code files share a receipt.

## Rejected options

- **Bind a review to the commit hash.** Rejected: a documentation edit would invalidate a review
  of code it does not touch.
- **Include the step in request identity.** Rejected: only `review` needs identity.
