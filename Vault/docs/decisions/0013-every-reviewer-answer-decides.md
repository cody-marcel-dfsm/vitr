# 0013: Every reviewer answer decides

Status: accepted on owner direction, Cody, 2026-12-14.

Cody, 2026-12-14: "Vitr has become a bottle neck preventing progress. It is failing at it's corral
goal." After decision 0009 made findings corrals, Vitr still stopped work in two ways. Six
reviews on one day answered `INCOMPLETE` ("the delivered authorities were not fully read") and
produced no specification or receipt, so the caller had to run them again. `vitr check` also
refused a range because a specification's unpublished base commit had been squashed away,
which stopped a publication.

## Decision

- A reviewer answer always decides. The answer schema already requires the whole assessment
  whatever its status, so an answer marked `INCOMPLETE` is decided like a complete one. Its
  `missing` text is reported beside the verdict as `coverage_gap`, and the specification or
  receipt is written. The reviewer role tells the reviewer to read what the change needs and
  always answer.
- `INCOMPLETE` remains only for a reviewer process that returned no answer, or a draft Vitr
  could not seal.
- In `vitr check`, a range specification whose base is absent from the repository stays valid.
  The base is sealed context, never an execution input. The check reports the missing base as a
  note on that specification and runs its tests.
- Standalone `verify`, `test`, `review` and base-only revision still need their base, because
  they compute from it.

## Native Codex source review amendment, 0.0.21

An unfinished native Codex source assessment is progress within one review. One independent
continuation can finish the same assignment within its original deadline. Only a complete
assessment with no residual missing text decides. Exhaustion or unresolved work remains
INCOMPLETE, process failure remains ERROR, and neither produces a receipt. All other engines,
MCP and other steps retain the original decision.
