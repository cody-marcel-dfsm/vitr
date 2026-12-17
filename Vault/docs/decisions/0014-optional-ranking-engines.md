# 0014: Ranking alternatives, with Jev as an optional engine

Status: accepted on owner direction, Cody, 2026-12-17.

Cody, 2026-12-17: "for Vitr, I don't want to make Jev a requirement, a dependency, because it
requires that person's Vitr instance to be able to access Jev, and they have Jev configured in
their environment. And that should be in the documentation. And if Jev is set to be the default,
through configuration it is done so."

## Decision

- Vitr ranks two through 25 alternative proposals for one problem with the `rank` step
  (`vitr rank`, the MCP `rank` tool), and `vitr propose <proposal> --alternative <proposal>...`
  ranks first and reviews the top-ranked alternative.
- The `reviewer` ranking engine, the project's configured reviewer, is the default.
- Jev is an optional ranking engine. A Vitr instance uses it only when its `vitr.toml` names the
  operator's Jev command in `[ranking.jev] command`, and Jev is the default ranking engine only when
  `[ranking] engine = "jev"` says so. Vitr installs, imports and requires nothing for Jev.
- The operator's command holds the Jev access: its environment, credentials and transport. Vitr
  sends it a Jev rank request on standard input, reads the Jev rank result on standard output, and
  passes, stores and prints no credentials.
- A failed Jev ranking is an `ERROR` with its reason. Vitr never substitutes another engine.
- A Jev ranking stops within 25 seconds (owner direction, Cody, 2026-12-17: "25s is what call to
  Vitr must stop in"). `[ranking.jev] timeout` defaults to 25 and is at most 25; at the timeout
  Vitr kills the command's process group and returns `ERROR` without waiting on its pipes. A
  process the command moved into another session or process group stays the command's
  responsibility; Vitr never waits on it.

## Consequences

Projects whose operators have no Jev access rank with their reviewer and need no configuration.
An operator who has Jev access through another service (for example a platform that publishes a
Jev rank operation) writes a small command that reaches it and names it in `vitr.toml`.
