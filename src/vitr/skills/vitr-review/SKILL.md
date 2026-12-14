---
name: vitr-review
description: Request Vitr's review of a finished change against its specification and act on the findings. Use after vitr test passes, in a project that has a vitr.toml.
---

# Review a finished change

1. Commit the change. A review reads the commit it names and ignores the working tree.
2. Call the `review` MCP tool with `spec` and, when it is not HEAD, `commit`. It returns one
   prompt per cohort, the answer schema and the run id. For each prompt, start a fresh, isolated
   reviewer session, such as a new sub-agent, and give it only that prompt and the answer
   schema, with none of your instructions or conversation. Then call `review` again with `run`
   and `answer`, a list with one answer per cohort, to complete it. Or run `vitr review <spec>
   --commit <rev>`, which runs fresh agent-CLI sessions as the reviewers. Add `request` to say
   what needs attention.
3. Act on the result:
   - `APPROVED` (exit 0): the receipt is at `receipt`. It stays valid for any commit with the same
     code; changing documentation does not affect it. Open findings are listed in `findings` and
     on the receipt as corrals: repair them in risk order, high first, commit, and review again.
     The next round re-examines what changed and the open findings.
   - `INCOMPLETE` (exit 2) or `ERROR` (exit 3): read `missing` or `message`, fix the cause, and
     review again.
4. After two rounds that left high-risk findings open, the result includes `repair_plan`. Follow it; it covers how the
   open repairs interact.

Reviewing the same request on the same code again is recorded as a repeat: it means the earlier
attempt did not settle the change. Review again after you have changed something, or say in
`request` why the earlier answer could not be used.

`vitr status` (the `status` tool) shows open findings and the project's quality record.
