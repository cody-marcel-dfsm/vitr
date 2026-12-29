# Vitr

Vitr (Old Norse for "wise", said VIT-er) is a project's architect. It holds what a project knows
about itself (its constitution, architecture, decisions, history and code patterns) and uses a
language model to apply that knowledge to change:

- `vitr ask` answers questions from the project's knowledge, with sources.
- `vitr propose` reviews a proposed change and, on approval, writes a sealed specification:
  scope, acceptance criteria and the tests that prove them.
- `vitr test` runs exactly the specification's tests. `vitr verify` checks the seal. `vitr check`
  checks a commit range for a build: changed code needs a specification, changed in the range or
  named by a `Spec:` line of one of its code commits, that verifies and passes its tests. `vitr check --metadata-only` projects the same authenticated structural
  roles without running tests or models; its null verdict grants no test or source approval.
- `vitr rank` ranks alternative proposals for one problem, best first, and `vitr propose <proposal>
  --alternative <proposal>...` ranks them and reviews the top-ranked one. See
  [Ranking alternatives](#ranking-alternatives).
- `vitr review` reviews the finished change against the specification and the knowledge, reports
  every problem at once as a corral carried forward on its receipt, never a block, and
  re-examines only what changed.
- `vitr reindex` rebuilds the project's named indexes (`[corpus.indexes.<name>]`) completely from
  their current sources and swaps each new build in atomically; `vitr reindex --index <name>`
  rebuilds just the named ones. An index draws on any of the project's knowledge, including named
  document groups (`[corpus.documents]`, path globs over folders of any size) that only indexes
  hold and that reach a review through retrieval alone. `vitr status` reports whether each index
  is still fresh.

The engine is the agent running Vitr. A model step assembles a prompt from the project's corpus
and the reviewer answers it: over MCP that reviewer is the calling agent, which calls the tool
once to assemble the step and again with its answer to complete it; from the command line it is
a fresh agent-CLI session.

## Scope

Vitr supplies the process: its steps, the reviewer prompts, sealed specifications, findings,
receipts, its records under `.vitr/` and its named indexes, all returned as JSON. Each project
supplies its own knowledge, configuration, test layout, validation commands and reviewer
instructions in `vitr.toml` and the files it names, and runs its own builds, releases and other
processes on Vitr's results. The [review process design](Vault/docs/design/review-process.md#roles)
defines these roles.

## Quick start

```bash
pip install vitr
vitr init
vitr ask "How does this project store records?"
vitr propose proposal.md
```

`vitr init` writes a starter `vitr.toml` and reviewer instructions and installs the client skills
for Claude Code and Codex. `vitr mcp` serves the same steps as MCP tools, with the model tools in
two phases: a call without an answer assembles the step, and a call with the answer completes it.

## Ranking alternatives

`vitr rank a.md b.md c.md` ranks two through 25 alternative proposals for the same problem
against the project's ranking criteria and returns them best first. The project's reviewer ranks
them by default; that needs no configuration.

Jev, TypeSafe's hosted scoring service, is an optional ranking engine. Vitr never requires it and
installs nothing for it: an instance uses Jev only when its operator has Jev access configured in
their own environment and names, in `vitr.toml`, a command that ranks through that access. Vitr
sends the command a Jev rank request as JSON on standard input and reads the Jev rank result from
standard output; the command keeps the credentials, and Vitr passes, stores and prints none.

```toml
[ranking]
engine = "jev"             # makes Jev the default ranking engine; omit to keep the reviewer

[ranking.jev]
command = ["tools/jev-rank"]
timeout = 25              # seconds, 1 through 25; default 25
```

With `[ranking.jev]` alone, Jev runs only when a call asks for it with `--ranker jev`. A Jev
ranking stops within its timeout, at most 25 seconds: Vitr then kills the command's process group,
returns without waiting on its pipes and reports `ERROR`. A process the command moved into another
session or process group stays the command's responsibility; Vitr never waits on it. The
[Ranking design](Vault/docs/design/review-process.md#ranking) gives the command contract, the
criteria and the limits.

## Test time limits

`vitr test` holds each specification's set of tests to a wall-clock limit taken from its sealed
change class: 120 seconds for every class but `feature`, which has 300. Each pytest test, setup
and teardown included, fails on its own at 80 seconds, by name and with its stack, through a small
plugin Vitr ships with its runner. A set that runs past its limit is stopped and returns `REJECTED`
as a test defect naming the slowest tests. Targets run in parallel up to the machine's cores
(spread further with pytest-xdist when the project's interpreter has it), and every record carries
each target's and each test's duration. A project sets its own limits:

```toml
[tests]
test_time_limit = 80

[tests.time_limits]
feature = 300
default = 120
```

The [Test time limits design](Vault/docs/design/review-process.md#test-time-limits) gives the
result contract.

## Vitr reviews itself

This repository is a Vitr project. Its knowledge base is public: the
[constitution](Vault/docs/CONSTITUTION.md), the [architecture](Vault/docs/architecture.md), the
[review process design](Vault/docs/design/review-process.md), the
[decision records](Vault/docs/decisions/) and the [reviewer instructions](Vault/docs/vitr-reviewer.md).
The [Vault index](Vault/README.md) lists everything, including proposals and sealed specifications.
Changes to Vitr go through `vitr propose`, `vitr test` and `vitr review`.

## Status

Pre-alpha. The design and its implementation are in [the review process design](Vault/docs/design/review-process.md).

## License

Apache License 2.0.


### Strict native test actors

On macOS, projects can declare optional `[tests.actors.<name>]` profiles for commands requiring a stricter scratch-only child than the ordinary candidate runner. Vitr creates an inherited local capability before native confinement; the child receives only configured captured/generated reads, its exact admitted runtime, broker-owned scratch and one existing readonly lease descriptor. The [actor contract](Vault/docs/design/review-process.md#candidate-bound-actors) defines configuration, framing, custody, limits, failures and cleanup; it provides a stdlib reference client for consumers. Linux and projects without profiles retain their existing test behavior.

```toml
[tests.actors.isolated]
executables = ["@runner"]
candidate_read = ["src", "tests"]
generated_read = []
environment = ["CI"]
```

`@runner` selects the configured test interpreter. Ordinary PATH command names select exact parent-resolved executables. Consumers use `VITR_ACTOR_FD`, writable synthetic inputs under `TMPDIR`, and broker-created direct-child scratch names under `VITR_ACTOR_SCRATCH`; they keep their original readonly descriptor lease through the returned reaped result.

For local validation, run `python -m pytest tests/`. The native self-hosted alias test uses two tiny owned hardlinks prepared before confinement, in an owned temporary location outside this checkout: `python tests/test_actors.py --prepare-native-fixture /absolute/owned/fixture`. Set `VITR_TEST_RUNTIME_ALIAS_ROOT` to that location for `vitr test` or `vitr review`, and remove the fixture after validation. This validates the installed native outer write boundary without modifying installed libraries.


Configured interpreter launchers bind both selected file and observed native process image. Fixed isolated parent metadata confirms direct-image execution with unchanged logical argv0 and stdlib paths; site-packages remains excluded. The child executes only that exact image with fork denial intact. Captured working directories are metadata addresses independent of narrow content-read roots; unadmitted regular-file data remains denied. The literal captured CWD permits immediate entry-name enumeration as declared metadata required by Darwin getcwd; other ancestors receive no read grant. CWD must be a configured source descendant or its captured in-root ancestor, or an owned actor-inputs descendant. Actor-inputs retains its existing synthetic-data read scope. Owned run/candidate/input/output directory identities and readonly-root ancestors are checked before launch and protected against replacement, while writable temporary descendants remain available.


### Preserving review history through linear replay

When replay changes an unpublished comparison commit, use the existing native base-only revision against a known, already-published ancestor of the captured current HEAD. Preserve the committed original and write its independently reviewed successor to a distinct path:

```bash
vitr propose recovery.md --revise Vault/specs/original.json --base <published-ancestor-sha> --base-only --out Vault/specs/portable-successor.json
```

Commit the successor with the integrated source, run `vitr test Vault/specs/portable-successor.json`, then `vitr review Vault/specs/portable-successor.json` against that committed candidate. Its exact original obligations and replacement edge are retained under a new seal; the original input must still pass strict native authentication locally. The MCP proposal inputs `revise`, `base`, `base_only` and `out` have the same capture and decision semantics. Invalid or nonancestor selected bases fail before reviewer launch.

Range checks authenticate every participating seal, obligation and graph edge, then require source-base objects for active sinks. Retired predecessor bases remain immutable historical context and need no source objects; retired nodes execute no tests or source comparisons. Standalone verification and all proposal/review admission stay strict. The caller selects its authoritative published ancestor and owns publication policy; Vitr fetches no remote or credentials.

Native CLI engines deliver large review inputs through verified readonly local chunks while retaining the complete original prompt and exact trusted instructions. Small inputs and MCP keep their existing shape. [Prompt delivery](Vault/docs/design/review-process.md#prompt-delivery) documents the content bindings and unchanged reviewer authority.


### Immutable native execution source

Native Linux and Darwin tests, including runs without actor profiles, receive one original
read-only facts descriptor in `VITR_EXECUTION_SOURCE_FD`. Its bounded
`vitr-execution-source/1` document identifies the executing commit/tree/index and original
configuration while canonical HEAD may advance independently. Read with stdlib `os.pread`,
or use `vitr.execution_source.read()`; ordinary nested source observers explicitly forward
the original FD. [The complete contract](Vault/docs/design/review-process.md#native-execution-source-facts)
defines strict parsing, actual OS backing protection, lifetime and consumer verification.

These facts supply no independent launcher attestation or application authority.
`code_sha256` is opaque Vitr execution provenance, distinct from a consumer's own verified
source closure; original host configuration provenance is likewise distinct from consumed
C1 configuration. Consumers retain current data, role/revocation and publication CAS checks.
Strict actor FD3/lease, wire and runtime grants remain unchanged.

Hosted Ubuntu CI fetches the selected commit and its parent for the C1/C2 tests. Each existing
core/chroma job gives only its exact setup-python executable a temporary AppArmor `userns`
profile, verifies real unprivileged repository-readonly/run-writable confinement, runs the
complete existing suite, and removes its owned profile. Global namespace restrictions remain
unchanged. Production hosts retain the normal supported-confinement requirement and explicit
ERROR when it cannot be established.


### Integrated range qualification

`vitr check --base <base> --commit <candidate>` qualifies every active participating specification
on one immutable copy of that requested candidate. Each exact distinct target runs once; its actual
outcome is mapped to every specification declaring it, with records bound to the same candidate
commit and code digest. Missing current tests fail there. Historical ownership continues to attribute
source reviews; it supplies no historical test execution path. Metadata-only checks execute no tests.
