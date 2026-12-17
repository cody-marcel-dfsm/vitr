---
name: vitr-propose
description: Propose a change to the project's Vitr and receive a sealed specification to build to. Use before implementing any change in a project that has a vitr.toml.
---

# Propose a change

Every change starts with a proposal. An approved proposal returns a sealed specification: the
scope, acceptance criteria and tests you build to.

1. Read the governing design first: the design, decision and architecture documents that define
   the behavior the change touches. Find them with `vitr ask` (the `ask` tool) or in the corpus
   the project's `vitr.toml` names, and read each one in full.
2. Write the proposal from that design as a short Markdown file:
   - **Problem:** what is wrong or missing, with evidence.
   - **Cause:** why it happens.
   - **Recommended change:** what you will change and where.
   Name the feedback or issue it addresses. Cite each governing document and the passages the
   change follows.
   When the project's `vitr.toml` declares `[spec.required_fields]`, state a value for each
   declared field in the proposal.
   When you have drafted more than one way to solve the problem, write each as its own proposal
   and rank them first: `vitr rank a.md b.md` (the `rank` tool with `proposals`) returns them best
   first, and `vitr propose a.md --alternative b.md` ranks them and reviews the top-ranked one.
   The project's reviewer ranks by default; the project's `vitr.toml` `[ranking]` may make Jev the
   ranking engine, which works only where the operator has configured Jev access. Over MCP, the
   reviewer ranking is two calls like `propose`; a Jev ranking returns in one call. Then propose
   the first-ranked text.
3. Call the `propose` MCP tool with the proposal text. It returns the prompt, the answer schema
   and the run id. To answer it, start a fresh, isolated reviewer session, such as a new sub-
   agent, and give it only the prompt and the answer schema, with none of your instructions or
   conversation. Then call `propose` again with `run` and its `answer` to complete it. Or run
   `vitr propose <file>`, which runs a fresh agent-CLI session as the reviewer.
   For replay-stable recovery, the owning producer can fetch its authoritative published line,
   capture its immutable SHA and pass `--base <SHA>` (MCP assembly `base`). Vitr validates that
   comparison baseline as a known ancestor of captured current HEAD; the producer owns publication
   authority. The reviewer still receives the full current source context as `proposal_commit`.
   Omission keeps the HEAD default. Supply base only when assembling, since completion uses the
   captured value. With `--revise`, retain original seals and compare every obligation field;
   semantic changes receive their own explicit assessment.
4. Act on the result:
   - `APPROVED` (exit 0): the specification is at `spec`. Commit it with the change. Every
     finding is listed and sealed into it as an open requirement; build to it, high risk first.
   - `REJECTED` (exit 1): Vitr refused its own drafted specification (its `findings` with
     `source: "draft"` say why). Change the proposal to address it and propose again.
   - `INCOMPLETE` (exit 2) or `ERROR` (exit 3): read `missing` or `message`, fix the cause, and
     propose again. These never approve and never mean the proposal is wrong.
5. If the direction changes while you build, propose again with `--revise <spec>` (the `revise`
   argument). Never edit a sealed specification by hand; its seal will no longer match.


For an exact base-only recovery, add `--base-only` to `--revise <committed-original>` and an explicit
`--base <ancestor>` (MCP assembly `base_only: true`). Vitr authenticates the committed original and
asks the independent reviewer to assess a fixed candidate. Approval preserves every content field,
including purpose strings, array order, references and optional fields. Only base, replaces, actual
stamp, current findings and seal change. The raw reviewer answer stays recorded. Required semantic
changes are reported as findings naming the ordinary revision they need. Compare preserved canonical field values
before committing the successor and retain original records. Completion uses the captured mode.
