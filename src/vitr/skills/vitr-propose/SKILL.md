---
name: vitr-propose
description: Propose a change to the project's Vitr and receive a sealed specification to build to. Use before implementing any change in a project that has a vitr.toml.
---

# Propose a change

Every change starts with a proposal. An approved proposal returns a sealed specification: the
scope, acceptance criteria and tests you build to.

1. Read first. Ask Vitr or read the corpus for the governing design, decision and other
   documents that bear on the change, and read each of them in full. Write the proposal from
   them. When the change needs something they do not cover, or the request and a design
   disagree, settle it with the project's owner before proposing.
2. Write the proposal as a short Markdown file:
   - **Problem:** what is wrong or missing, with evidence.
   - **Cause:** why it happens.
   - **Recommended change:** what you will change and where.
   Name the feedback or issue it addresses. Cite each document the change follows and the
   passages it follows, and say how the change fits them.
3. Call the `propose` MCP tool with the proposal text. It returns the prompt, the answer schema
   and the run id. To answer it, start a fresh, isolated reviewer session, such as a new sub-
   agent, and give it only the prompt and the answer schema, with none of your instructions or
   conversation. Then call `propose` again with `run` and its `answer` to complete it. Or run
   `vitr propose <file>`, which runs a fresh agent-CLI session as the reviewer.
4. Act on the result:
   - `APPROVED` (exit 0): the specification is at `spec`. Commit it with the change.
   - `REJECTED` (exit 1): every finding is listed. High-risk findings block. Change the proposal
     to address them and propose again.
   - `INCOMPLETE` (exit 2) or `ERROR` (exit 3): read `missing` or `message`, fix the cause, and
     propose again. These never approve and never mean the proposal is wrong.
5. If the direction changes while you build, propose again with `--revise <spec>` (the `revise`
   argument). Never edit a sealed specification by hand; its seal will no longer match.
