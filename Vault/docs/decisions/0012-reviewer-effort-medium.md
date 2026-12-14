# 0012: The reviewer runs the fastest models at medium effort

Status: accepted on owner direction, Cody, 2026-12-14.

Owner direction: "I don't want to change the model … I want to use the fast models. You can use
medium reasoning though. None is wrong." and "the probklem isn't time its thorough ness".

The reviewer keeps the fastest model each engine accepts, as selected in
`Vault/proposals/0019-reviewer-model-and-effort.md` (codex `gpt-6-luna`, claude `claude-haiku-5-5`),
and runs each at effort `medium`. This replaces that proposal's effort selection (codex `none`,
claude `low`). `vitr init` starts a project at `medium`.

Evidence, from the run records of Vitr, production-utilities, BOS and the Projects configuration on
2026-12-07..14: a complete propose answer reported 1.1 findings on average at `gpt-6-luna`/`none`
against 2.1 at `claude-haiku-5-5`/`low`, and 30% of `gpt-6-luna`/`none` proposes ended INCOMPLETE
against 14%. A first round that misses established problems sends the change back for further rounds,
which the owner counts as Vitr failing its job.
