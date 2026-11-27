# Vitr design

Status: draft for review.

## Purpose

Vitr is a project's architect. It holds what the project knows about itself (its constitution, architecture, decisions, history and code patterns) and uses a language model to apply that knowledge to change. It answers questions, turns a proposed change into a sealed specification, and reviews the finished change against that specification and the project's knowledge.

Vitr's goal is to keep work moving while protecting what matters. It reports every established problem at once, blocks only on high-risk findings, and re-examines only what changed.

Each project supplies its own knowledge. Vitr supplies the process.

## Roles

- **The project** owns its corpus, its test layout, its validation commands and its reviewer instructions.
- **Vitr** runs the reviewer, binds every answer to the exact inputs it saw, and writes the specification, findings and receipts.
- **The reviewer** is a model running in its own process with a trusted reviewer role. It reads the corpus and the candidate and answers in a fixed JSON schema. Text in requests, proposals and source is data under review.
- **The implementer** (a person or an agent) proposes a change, builds it to the specification, and runs the specification's tests.
- **The build** consumes the sealed specification: it verifies the seal and runs the tests the specification names. Which kinds of steps a build runs is set by the project's determinism policy.

## Lifecycle

```
ask ─────────────► guidance (plain text, no verdict)

propose ─► review proposal ─► APPROVED ─► sealed spec ─► implement ─► vitr test
                         └──► REJECTED (findings)                        │
                                                                         ▼
                                        receipt ◄─ APPROVED ◄─ review change
                                                   REJECTED ─► repair ─┘ (delta round)
```

1. **Ask.** `vitr ask` answers a question from the corpus: how something works, which pattern to follow, whether an approach fits. It returns guidance with sources.
2. **Propose.** `vitr propose` reviews a proposed change. On approval it writes a sealed specification. On rejection it returns findings.
3. **Implement and test.** The implementer builds to the specification and runs `vitr test`, which runs exactly the specification's tests and records the result.
4. **Review.** `vitr review` reviews the finished change against the specification and the corpus. Each round belongs to a review series. Repairs start a delta round that re-examines only what changed.
5. **Receipt.** An approved review writes a receipt bound to the exact source tree, specification and inputs.

## Determinism contract

Every Vitr step declares its determinism class, and every result records it.

| Class | Steps | Property |
|---|---|---|
| `deterministic` | `verify`, `test`, input binding, seal checks, project checks | The same inputs always produce the same result. |
| `model` | `ask`, `propose`, `review` | A model produces the result. Vitr records the exact inputs, engine and model it was produced from. Every request runs a fresh assessment. |

The project's determinism policy states, for each context, which classes may run and which may decide a gate. Contexts are `implementation` (before submission) and each named build stage. Nothing in Vitr's architecture prevents a model step in any context; the policy governs where model steps run and what authority their results carry.

```toml
[policy.implementation]
allow = ["deterministic", "model"]
gate = ["deterministic", "model"]

[policy.build]
allow = ["deterministic"]
gate = ["deterministic"]
```

A project enables model-based validation in a build by adding `model` to that stage's policy. Controls apply to every model result used as a gate:

- **Provenance:** the receipt records the engine, model, reviewer instructions digest, schema digest and input digest.
- **Repeat detection:** a gate request whose inputs match an earlier request is recorded as a repeat, linked to the earlier attempts, and assessed fresh (see Input binding).
- **Scope:** the policy can restrict a model gate to listed change classes or risk levels, and can require a deterministic gate alongside it.
- **Visibility:** model-decided gates are marked as such in receipts, status and build output.

## Verdicts

Every model step returns a status and, when complete, a verdict.

| Status | Verdict | Meaning | Exit code |
|---|---|---|---|
| `COMPLETE` | `APPROVED` | The assessment finished and nothing blocks. | 0 |
| `COMPLETE` | `REJECTED` | The assessment finished with blocking findings. | 1 |
| `INCOMPLETE` | none | The assessment did not finish, or an input changed while it ran. Checkpoints are kept and the step resumes. | 2 |
| `ERROR` | none | The reviewer process failed. | 3 |

`INCOMPLETE` and `ERROR` never approve and never invent a defect.

## Findings

A finding is a stable record that persists across rounds of a series.

| Field | Content |
|---|---|
| `id` | Stable identifier, for example `F001`. |
| `risk` | `high`, `medium` or `low`. Only `high` blocks. |
| `origin` | `initial`, `repair` (introduced by a repair) or `missed` (found in previously covered, unchanged material). |
| `state` | `open` or `resolved`, with the evidence that resolved it. |
| `summary`, `reproduction`, `required_behavior`, `affected_paths`, `acceptance_checks` | What is wrong, how to see it, what must be true, where, and how to confirm the fix. |

After two rejected repair rounds, the next round first produces a combined repair plan covering every open finding and how the repairs interact.

## Classifications

Every proposal and review records these classifications, so that deployment workflows can act on them:

- **Public API version:** `none` or `change`. A `change` names the request that asked for it.
- **Protected effects:** the change's effects from the project's protected-effect list, for example credential trust, permission authority, tenant isolation or an incompatible public contract. Projects define their own list.
- **Authentication impact:** `none` or `authentication`.

## The sealed specification

`vitr-spec/1` is a JSON document committed with the change it describes.

```json
{
  "kind": "vitr-spec/1",
  "title": "Short change title",
  "change_class": "feature",
  "base": "<40-hex commit the proposal was reviewed against>",
  "scope": ["paths the change may touch"],
  "acceptance": [{"id": "A1", "criterion": "Observable behavior that must hold"}],
  "tests": [{"id": "T1", "layer": "unit", "target": "<runner-specific test id>", "covers": ["A1"], "purpose": "What it proves"}],
  "data_types": ["<type identifiers the change introduces or changes>"],
  "findings": [],
  "classifications": {"api_version": "none", "protected_effects": [], "authentication": "none"},
  "references": ["corpus documents the decision relied on"],
  "verdict": "APPROVED",
  "stamp": {"vitr": "<version>", "engine": "claude", "model": "<model id>", "inputs_sha256": "<binding digest>", "time": "<UTC>"},
  "seal": "<sha256>"
}
```

- `change_class` comes from the project's list, for example `docs`, `bug_fix`, `deep_bug_fix` and `feature`.
- Every acceptance criterion is covered by at least one test. The project's layer rules apply, for example features need functional and integration tests.
- The seal is `sha256("vitr-spec/1\0" + canonical JSON of every other field)`. It detects accidental edits. Authenticity comes from Git history.
- A specification never contains secrets, personal data or verbatim private corpus text. Vitr scans for these before sealing.
- A change in direction produces a new specification through `vitr propose --revise`, which records the specification it replaces.

## Input binding

Input binding identifies exactly what an assessment was given, so that Vitr can tell when it is asked the same thing twice.

**What is recorded.** Before the reviewer starts, Vitr records a SHA-256 digest of every input: the request text, the candidate tree, the corpus documents it selected, the project configuration, the reviewer instructions, the schema and the Vitr version. The combined digest is `inputs_sha256`, and every result, specification and receipt carries it.

**Change during a run.** Vitr checks the inputs again when the reviewer finishes. If any changed, the step is `INCOMPLETE` and names the inputs that moved. Its checkpoints are kept, and the next request runs against the current inputs, resuming from those checkpoints where they still apply.

**Every request runs.** Vitr never answers a request from an earlier result. Each request gets a fresh assessment.

**Repeat detection.** A new request whose `inputs_sha256` matches an earlier request is a repeat. A repeat means the earlier attempt did not do its job: its answer was unusable, incomplete, wrong, or not acted on. For a repeat, Vitr:

1. Links the new attempt to every earlier attempt with the same inputs, along with their statuses, verdicts and findings.
2. Gives the reviewer those earlier attempts as context, so it addresses why they did not settle the request.
3. Records a repeat event with a cause: `recommendation_defect`, `implementation_deviation`, `incomplete`, `environment_failure` or `undetermined`. Cause classification for `undetermined` events is completed when evidence arrives.

Repeat events, together with first-pass outcomes and findings marked `missed`, are Vitr's quality record. `vitr status` and the run records report them, so projects can improve their reviewer instructions and corpus where Vitr fails.

Reworded requests for the same change have different digests. Vitr links them as related attempts when they share a base commit and scope, and counts them in the same quality record.

## Corpus

The corpus is the project's knowledge, organized for learning how the project behaves and why.

- **Authorities:** documents every review reads, such as the constitution and the architecture overview.
- **Decisions:** owner decision records. A proposal that adopts an option a decision record rejected is a high-risk finding.
- **Topic references:** a map from terms to document sections. When a request or proposal mentions a topic, its sections join the review, and each referenced heading must exist.
- **History:** resolved issues and review findings, so known failure modes stay visible.
- **Patterns:** curated code examples of the project's accepted approaches.
- **Index:** an optional vector index over the corpus and patterns. When present it is the first retrieval step, and the retrieved passages are bound like every other input.

## Delta review

A review series keeps, for every path and validation, the digest it was reviewed at. A later round re-examines paths whose digests changed, along with the paths that depend on them, and every open finding. Unchanged coverage and passing validations carry forward with their original evidence. The final approval always covers the whole current candidate.

Large candidates are split into cohorts that review in parallel: cross-cutting and governance material, implementation and its consumers, and verification and recovery. One decision combines the cohort results.

## Project configuration

A project describes itself in `vitr.toml` at its root.

```toml
[project]
name = "example"

[corpus]
authorities = ["docs/CONSTITUTION.md", "docs/architecture.md"]
decisions = "docs/decisions/"
history = "docs/issues/"
patterns = "docs/patterns/"
topics = "docs/vitr-topics.toml"
index = { kind = "chroma", path = ".vitr/index" }

[reviewer]
instructions = "docs/vitr-reviewer.md"
engines = ["claude", "codex"]

[change_classes]
docs = { tests = "changed" }
bug_fix = { tests = "spec" }
deep_bug_fix = { tests = "spec", stages = ["sanity", "integration"] }
feature = { tests = "spec", stages = ["sanity", "integration"], layers = ["unit", "functional", "integration"] }

[tests]
runner = "pytest"
layers = { unit = "tests/unit/", functional = "tests/functional/", integration = "tests/integration/" }

[classifications]
protected_effects = ["credential-trust", "permission-authority", "tenant-isolation", "incompatible-public-contract"]

[budgets]
review_seconds = 180

[policy.implementation]
allow = ["deterministic", "model"]
gate = ["deterministic", "model"]

[policy.build]
allow = ["deterministic"]
gate = ["deterministic"]
```

Vitr keeps its run records and review series under `.vitr/` in the project. That directory is ignored by Git.

## Engines

An engine adapter launches one reviewer process and returns its JSON answer.

- **claude:** the Claude Code CLI in print mode, restricted to read-only tools, with the response schema enforced.
- **codex:** the Codex CLI in its read-only sandbox, with the response schema enforced.

The reviewer runs in a separate process with no session history. The project's reviewer instructions and Vitr's reviewer role are given only to that process. The engine and model used are recorded in every stamp. A missing engine fails the step plainly; Vitr does not switch to another engine on its own.

## Extension points

Vitr discovers extensions through Python entry points:

- `vitr.engines`: reviewer process adapters.
- `vitr.retrievers`: corpus retrieval, such as vector indexes.
- `vitr.runners`: test runners that run a specification's tests and record per-test results (`pytest` and `node --test` ship with Vitr).
- `vitr.checks`: deterministic checks a project adds to proposal and review steps.

## Commands

| Command | Does |
|---|---|
| `vitr init` | Writes a starter `vitr.toml` and reviewer instructions. |
| `vitr ask "<question>"` | Answers from the corpus with sources. |
| `vitr propose <file>` | Reviews a proposal and writes a sealed specification on approval. |
| `vitr verify <spec>` | Checks a specification's shape, seal, coverage and base. Deterministic. |
| `vitr test <spec>` | Runs the specification's tests and records the result. Deterministic. |
| `vitr review` | Reviews the finished change and writes a receipt on approval. |
| `vitr index` | Builds or refreshes the corpus index. |
| `vitr status` | Shows the current series, open findings and coverage. |

## Packaging

Vitr is a Python package (`pip install vitr`) for Python 3.11 and later. The core uses only the standard library. Optional extras add retrievers, for example `vitr[chroma]`. Projects in other languages run the `vitr` command; the JSON formats above are the contract between Vitr and any tool that reads its output.

Licensed under the Apache License 2.0.
