---
name: vitr-build-to-spec
description: Implement a change to its sealed Vitr specification and run exactly its tests. Use after vitr-propose approves, in a project that has a vitr.toml.
---

# Build to the specification

1. Run `vitr verify <spec>` (the `verify` tool). It checks the seal, coverage and base.
2. Implement within the specification's `scope` until every `acceptance` criterion holds.
3. Write the tests the specification names, at the `target` and `layer` it gives.
4. Validate your own work with the project's compile, type and lint commands.
5. Commit the code. `vitr test` runs a copy of the code committed at `HEAD`, so only committed
   work is tested. Uncommitted code paths in the working tree, yours or another session's, never
   stop it; the result lists them in `uncommitted_code_paths`.
6. Run `vitr test <spec>` (the `test` tool). It runs exactly the specification's tests and
   records the result against the code it tested. Fix failures and repeat.

Documentation and other non-code files never affect the code's tests or its review. Commit them
whenever they are ready.
