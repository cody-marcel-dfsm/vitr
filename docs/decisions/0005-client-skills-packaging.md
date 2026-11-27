# 0005: Reviewer instructions and client skills are packaged apart

Status: accepted, 2026-11-27.

## Decision

The reviewer role, step instructions and response schemas are package data that only the reviewer
process receives. Client skills for implementing agents live in `src/vitr/skills/` and reach agents
through `vitr skills install`, plugin bundles built from the same folder, and the `vitr mcp`
server, which returns the same JSON as the command line.

## Rejected options

- **Install the reviewer role as an agent skill.** Rejected: ordinary agents must never load or
  impersonate the reviewer.
