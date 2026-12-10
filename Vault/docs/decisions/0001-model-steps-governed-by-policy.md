# 0001: Model steps are governed by policy, never blocked by architecture

Status: accepted, 2026-11-27.

## Decision

Vitr's purpose is to apply a model to a project's knowledge. `ask`, `propose` and `review` are
model steps. Each project's determinism policy states, per context, which classes of step may run
and which decide the verdict (`decides`). A project whose builds take their verdict from deterministic
steps alone says so in its policy.

## Rejected options

- **Builds can never call a model.** Rejected: it hard-codes one project's current policy into
  the architecture and prevents controlled model-based validation later.
- **Refusal code inside the reviewer.** Rejected for the same reason.
