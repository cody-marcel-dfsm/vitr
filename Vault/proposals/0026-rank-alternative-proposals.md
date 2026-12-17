# Rank alternative proposals, with Jev as an optional ranking engine

Owner direction, Cody, 2026-12-17: "for Vitr, I don't want to make Jev a requirement, a dependency,
because it requires that person's Vitr instance to be able to access Jev, and they have Jev
configured in their environment. And that should be in the documentation. And if Jev is set to be
the default, through configuration it is done so."

## Problem
An agent that drafts several alternative proposals for one problem has no Vitr step that ranks
them, so it picks one by its own judgment before `vitr propose` reviews it. Operators who have
access to Jev (TypeSafe's hosted scoring service, which scores each item against weighted criteria
with descriptive levels) want Vitr to rank alternatives through Jev, and Vitr has no way to use it.
Vitr's core uses only the standard library and holds no credentials, so Jev access belongs to the
operator's environment.

## Cause
Vitr's model steps are ask, propose and review; none compares alternatives, and `vitr.toml` has no
setting for a ranking engine.

## Recommended change
Add a `rank` step. `vitr rank <proposal> <proposal>...` (the MCP `rank` tool, with `proposals`)
takes two through 25 alternative proposals for one problem and returns them in ranked order with
rank, id, source and the engine's score or rationale. `vitr propose <proposal> --alternative
<proposal>...` ranks the proposal and its alternatives first, then reviews the top-ranked one
exactly as `vitr propose` does and adds `ranking` to the result.

Two ranking engines:
- `reviewer` (the default): the configured reviewer engine ranks the alternatives in a model step
  with its own prompt (`reviewer/rank.md`) and schema (`schemas/rank.json`), from the project's
  corpus; over MCP it is two-phase like ask.
- `jev`: Vitr writes a Jev rank request (`items` with id and content, `criteria`, `brief`) as JSON
  to the standard input of the operator's command named in `[ranking.jev] command`, and reads the
  Jev rank result (`items` with `rank`, `item.id`, `score`, `criterion_scores`) from its standard
  output. The command holds the operator's Jev access; Vitr passes no credentials, stores none and
  prints none of the command's standard error. Vitr checks the documented Jev limits (1-25 items,
  1-6 criteria with 2-10 levels and weight 1-100, brief up to 8,192 characters, request up to
  65,536 UTF-8 bytes) and that the result ranks every submitted id exactly once, and reports a
  failed command, a timeout or a malformed result as ERROR with the reason.

Configuration (`[ranking]` in `vitr.toml`): `engine` names the default ranking engine,
`"reviewer"` when absent; `criteria` overrides Vitr's default criteria (fit to the constitution
and architecture, correctness, completeness, simplicity); `[ranking.jev]` holds `command` (an
argument list run from the project root) and `timeout` seconds (default 120). `engine = "jev"`
requires `[ranking.jev] command`. `--ranker` (MCP `ranker`) selects an engine for one call. Jev is
used only when the configuration selects it; Vitr installs and imports nothing for it.

Documentation: README section "Ranking alternatives", design/review-process.md "Ranking" (the
step, both engines, the command contract, limits, what an operator needs configured and how to make
Jev the default), architecture.md module entry for `ranking.py`, the vitr-propose client skill, and
decision 0014. Version 0.0.19.

## Tests
- tests/test_ranking.py
