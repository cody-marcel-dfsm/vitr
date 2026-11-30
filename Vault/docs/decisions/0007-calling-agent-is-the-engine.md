# 0007: The calling agent is the engine

Status: accepted, 2026-11-30.

## Decision

The engine is the agent running Vitr. A model step runs in two phases: assembling builds the reviewer prompt from the project's corpus and opens the run, and completing takes the reviewer's structured answer and runs the step's result processing. The reviewer is whoever answers the prompt, in its own isolated session.

Over MCP the engine is the calling agent. A model tool called without an answer assembles the step and returns the prompt, the answer schema and the run id; called again with the run and the answer, it completes the run. The server runs no reviewer process, and no subprocess is ever launched on that path. The run records the engine as `caller` and the model the caller reports. From the command line the engine is a fresh agent-CLI session, which already matches: the CLI assembles, runs a claude or codex session as the reviewer, and completes. The CLI path is unchanged.

A completing answer is validated against the step's JSON schema before any result processing runs. A malformed answer fails the completion and leaves the run open, so the reviewer can answer again.

This redefines reviewer isolation as stated in constitution rule 8. Rule 8 describes the reviewer running in its own read-only process, which is the command-line mechanism: a fresh agent-CLI session. Over MCP the reviewer is the calling agent in its own isolated session, and Vitr launches no process. The property rule 8 protects is preserved on both paths: the reviewer receives only Vitr's reviewer role, the project's reviewer instructions and the assembled prompt, and its answer is validated data. The constitution's wording still states the command-line mechanism; updating it to state the property is a follow-up.

## Rejected options

- **Keep the MCP server shelling to a subprocess engine.** Rejected: when an agent calls the MCP server, the caller is the model. A second model is redundant, cold and context-free, and it timed out on a 120-second budget on the first real ask.
- **Require the MCP client to support sampling.** Rejected: sampling is a client capability Vitr cannot assume. Two plain tool calls work for any MCP client, so the mechanism is generic across platforms.
- **Have the agent answer outside Vitr's run record.** Rejected: assembling without a run would lose the run's identity, its prompt record and its provenance. The run opens at assembly and closes at completion, whichever side answers.
