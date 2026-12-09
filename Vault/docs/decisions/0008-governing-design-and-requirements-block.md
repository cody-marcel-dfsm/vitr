# 0008: Governing-design conflicts and missing requirements block

Status: accepted, 2026-12-09.

## Decision

Two kinds of finding are always high risk, so they block:

- A conflict with the substance of a governing design: a corpus document the reviewer is given
  (an authority, a topic section, or a listed or retrieved document) that fixes requirements or
  behavior the change touches. The finding cites the document and passage and names the conflict,
  and the verdict rejects even when the change's wording or vocabulary could be adjusted to read
  as consistent.
- A requirement the change depends on that the reviewer establishes is missing or ambiguous, in
  the proposal or its governing design. The finding names the requirement and the document that
  should state it, and at proposal time it is resolved before a specification is sealed.

Vitr's built-in reviewer role states both in step-neutral terms; the propose step has the
reviewer confirm both before it writes a specification. A problem the reviewer has not
established is still not a finding, and medium and low findings still never block. The
vitr-propose client skill has the author read the governing documents first and cite them.

This follows a reported failure in an adopting project: a reviewer approved a proposal that
conflicted with the design it governed, treating the conflict as wording, after sealing a design
that left where acceptance runs unstated.

## Rejected options

- **Leave both to the reviewer's judgment of risk.** Rejected: that is the failure reported. A
  design conflict read as a vocabulary detail rated below high and approved.
- **Make every perceived ambiguity block.** Rejected: only a requirement the change depends on,
  established as missing or ambiguous, blocks, which keeps Vitr's aim of blocking only on what
  matters.
