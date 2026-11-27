# Vitr

Vitr (Old Norse for "wise", said VIT-er) is a project's architect. It holds what a project knows
about itself (its constitution, architecture, decisions, history and code patterns) and uses a
language model to apply that knowledge to change:

- `vitr ask` answers questions from the project's knowledge, with sources.
- `vitr propose` reviews a proposed change and, on approval, writes a sealed specification:
  scope, acceptance criteria and the tests that prove them.
- `vitr test` runs exactly the specification's tests. `vitr verify` checks the seal.
- `vitr review` reviews the finished change against the specification and the knowledge, reports
  every problem at once, blocks only on high risk, and re-examines only what changed.

Each project supplies its own knowledge in `vitr.toml` and the files it names. Vitr supplies the
process.

## Quick start

```bash
pip install vitr
vitr init
vitr ask "How does this project store records?"
vitr propose proposal.md
```

`vitr init` writes a starter `vitr.toml` and reviewer instructions and installs the client skills
for Claude Code and Codex. `vitr mcp` serves the same steps as MCP tools.

## Vitr reviews itself

This repository is a Vitr project. Its knowledge base is public: the
[constitution](docs/CONSTITUTION.md), the [design](docs/design.md), the
[decision records](docs/decisions/) and the [reviewer instructions](docs/vitr-reviewer.md).
Changes to Vitr go through `vitr propose`, `vitr test` and `vitr review`.

## Status

Pre-alpha. The design and its implementation are in [docs/design.md](docs/design.md).

## License

Apache License 2.0.
