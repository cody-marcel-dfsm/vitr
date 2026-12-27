# Vitr determines and seals the seed-update attribute

Owner direction, Cody, 2026-12-27: "I think we should make it a build parameter that an
implementation must provide when it thinks it needs a seed file update. That attribute is logged
by Vitr, and it's all the way through its process steps." and "Upon approval of a spec, Vitr
itself will determine that attribute."

## Problem
A project's build cannot tell from a sealed specification whether the change updates seed files,
so its release re-applies and re-verifies seeds on every build instead of only when a seed changes.

## Cause
The sealed specification carries `change_class` but no seed-update attribute, and `vitr test` and
`vitr review` never compare the seed files a range changes with what its specification approved.

## Recommended change
An optional `[spec] seeds` path-glob list names a project's seed files and reaches the reviewer as
`seed_paths`; on approval Vitr determines the attribute from the proposed change (answer field
`seeds`) and seals it sorted and unique, refusing a seed outside the declared paths. `vitr test` and
`vitr review` log `seed_update` and `seeds` and raise a high-risk `requirement_gap` for a changed seed
the specification does not seal or a sealed seed the range does not change (repair: `propose
--revise`); verification checks only the list's shape. Design "The sealed specification" and
"Project configuration" state it; version 0.0.25.

## Tests
- tests/test_seed_attribute.py
- tests/test_agent_engine.py
