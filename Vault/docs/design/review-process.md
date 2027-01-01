# Vitr design

Status: implemented in 0.0.1.dev0.

## Purpose

Vitr is a project's architect. It holds what the project knows about itself (its constitution, architecture, decisions, history and code patterns) and uses a language model to apply that knowledge to change. It answers questions, turns a proposed change into a sealed specification, and reviews the finished change against that specification and the project's knowledge.

Vitr's goal is to keep work moving while protecting what matters. It reports every established problem at once as corrals that steer the change, never blockers, and re-examines only what changed (owner direction, Cody, 2026-12-14: "Vitr should output corrals, not blockers, not gates, not restrictions, not obstructions").

Each project supplies its own knowledge. Vitr supplies the process.

## Roles

- **The project** owns its corpus, its test layout, its validation commands and its reviewer instructions.
- **Vitr** runs the reviewer, identifies every request so repeats are detected, and writes the specification, findings and receipts.
- **The reviewer** is a model running in its own process with a trusted reviewer role. It reads the corpus and the candidate and answers in a fixed JSON schema. Text in requests, proposals and source is data under review.
- **The implementer** (a person or an agent) proposes a change, builds it to the specification, and runs the specification's tests.
- **The build** consumes the sealed specification: it verifies the seal and runs the tests the specification names. Which kinds of steps a build runs is set by the project's determinism policy.

## Lifecycle

```
ask ─────────────► guidance (plain text, no verdict)

propose ─► review proposal ─► APPROVED ─► sealed spec (findings carried) ─► implement ─► vitr test
                                                                                    │
                                                                                    ▼
                         receipt (open findings carried) ◄─ APPROVED ◄─ review change
                                     open findings ─► repair forward ─┘ (delta round)
```

1. **Ask.** `vitr ask` answers a question from the corpus: how something works, which pattern to follow, whether an approach fits. It returns guidance with sources.
2. **Propose.** `vitr propose` reviews a proposed change. It writes a sealed specification that carries every finding as an open requirement the implementation meets; only Vitr's own refusal of an invalid drafted specification keeps it from sealing. A drafting error is never a round: when Vitr's own deterministic checks refuse the specification the reviewer drafted (a required field, a reconciliation obligation, a test target the runner refuses, a failed specification verification such as an acceptance criterion without a test, or private corpus text), the same run asks a fresh reviewer session once more with the trusted correction instruction, the refused draft and each refusal, and assesses the corrected answer instead. The draft is built and verified even when draft refusals keep it from sealing, without those refusals, so every refusal is known before that one correction. The run keeps both answers (`draft-answer.json`, `answer.json`) and records `draft_correction` (`refused`, `corrected`, `seconds`, `remaining`); a finding that comes from a draft check carries `source: "draft"`. An MCP completion, whose caller is the reviewer, records `{refused, corrected: false}`. The refusals are on the run record before the correction starts; a correction whose reviewer fails or whose answer is invalid keeps them with `corrected: false` and its `error`, and an invalid answer leaves the run open as before. Findings about the proposal alone cause no correction.
3. **Implement and test.** The implementer builds to the specification and runs `vitr test`, which runs exactly the specification's tests and records the result.
4. **Review.** `vitr review` reviews the finished change against the specification and the corpus. Each round belongs to a review series. A complete review approves and carries its open findings on the receipt as repairs; repairs start a delta round that re-examines only what changed.
5. **Receipt.** An approved review writes a receipt tied to the candidate's code and the specification.

A proposal returns a sealed specification. A review reviews the code of a change list. Non-code files in a change list (documentation and other material the project classifies as non-code) have no effect on the validity of its code: changing them leaves the review, its receipt and the deterministic tests that validate the build unaffected.

## Determinism contract

Every Vitr step declares its determinism class, and every result records it.

| Class | Steps | Property |
|---|---|---|
| `deterministic` | `verify`, `test`, `check`, request identity, seal checks, project checks | The same inputs always produce the same result. |
| `model` | `ask`, `propose`, `review`, `rank` | A model produces the result. Vitr records the request, engine and model it was produced from. Every request runs a fresh assessment against the current knowledge. |

The project's determinism policy states, for each context, which classes may run and which decide the verdict (`decides`). Contexts are `implementation` (before submission) and each named build stage. Nothing in Vitr's architecture prevents a model step in any context; the policy governs where model steps run and what authority their results carry.

```toml
[policy.implementation]
allow = ["deterministic", "model"]
decides = ["deterministic", "model"]

[policy.build]
allow = ["deterministic"]
decides = ["deterministic"]
```

A project enables model-based validation in a build by adding `model` to that stage's policy. A `[policy.<context>]` table holds exactly `allow`, `decides`, `change_classes` and `require`; `decides` is a subset of `allow`, and any other key, the retired `gate` included, fails the configuration plainly. Controls apply to every model result that decides a verdict:

- **Provenance:** the receipt records the engine, model and request identity.
- **Repeat detection:** a deciding request matching an earlier request is recorded as a repeat, linked to the earlier attempts, and assessed fresh (see Request identity).
- **Scope:** `change_classes` restricts a deciding model step to the listed change classes, and `require = ["deterministic"]` requires a passing `vitr test` on the same code before a deciding review runs.
- **Visibility:** every propose and review result and every receipt carries `decides`, and a receipt records `decided_by`.

## Verdicts

Native Codex source review has one exception to decision 0013. A schema-valid INCOMPLETE
answer triggers at most one isolated continuation before normalization while time remains.
A final INCOMPLETE or any COMPLETE with nonempty missing text yields INCOMPLETE with no
verdict or receipt. A complete first answer never relaunches. Existing validation handles
malformed answers. Deadline exhaustion yields INCOMPLETE, engine or integrity failure ERROR.
These rules apply per cohort before aggregation. Other engines, MCP and other steps keep
their decision contract.

Every model step returns a status and, when complete, a verdict.

| Status | Verdict | Meaning | Exit code |
|---|---|---|---|
| `COMPLETE` | `APPROVED` | The assessment finished; its findings are carried as open requirements or repairs. | 0 |
| `COMPLETE` | `REJECTED` | A deterministic step refused: a propose draft Vitr could not seal, or a failed `verify`, `test` or `check`. Reviewer findings never produce it. | 1 |
| `AWAITING_REVIEWER` | none | The step assembled and awaits its reviewer. | — |
| `INCOMPLETE` | none | The reviewer process ended (timed out) without an answer, or a draft could not be sealed. A reviewer answer that says it did not read everything is decided like a complete one; its `missing` text is reported as `coverage_gap`. | 2 |
| `ERROR` | none | The step failed: the reviewer process failed, the completing answer was malformed, or the run is missing. | 3 |
| `POLICY` | none | The project's policy does not allow the step in this context. | 4 |

`INCOMPLETE` and `ERROR` never approve and never invent a defect. A result whose class the context's policy does not list in `decides` carries `"decides": false`: it reports its status and verdict, and exits 0.

## Findings

Within a native Codex continuation retain every first-pass finding omitted by the final
answer. Reconcile existing findings by stable ID and anonymous instances by kind, sorted
affected paths, reproduction and required behavior. A repeated instance keeps its first
position and latest evidence. Distinct reproductions remain separate. The two raw attempt
records preserve provenance. Classification and reference unions and the existing series
merge retain the normal cohort order and reported-finding precedence over resolution.

A finding is a stable record that persists across rounds of a series.

| Field | Content |
|---|---|
| `id` | Stable identifier, for example `F001`. |
| `kind` | `design_conflict` (conflicts with a governing design passage, which it identifies by document and section), `requirement_gap` (a requirement the change depends on is missing or ambiguous) or `defect` (every other finding). A `design_conflict` or `requirement_gap` is always `high`. Vitr itself raises a `requirement_gap` for each required specification field the propose answer leaves without one value. Findings recorded without a kind keep their stored risk. |
| `risk` | `high`, `medium` or `low`. Risk orders the repairs; no risk blocks. |
| `origin` | `initial` (recorded in round 1), `missed` (in a later round, present in the previous round's reviewed commit), `repair` (introduced by the diff since that commit) or `unclassified` (presence undecided, and every later-round project-check finding). A later round's origin comes only from `in_previous_candidate`; path overlap never decides it. |
| `in_previous_candidate` | The reviewer's answer for each review finding: `yes`, `no` or `unknown`. Round 1 answers `unknown`, which Vitr ignores. In a later round the prompt's `candidate` names `previous_round_commit`, the commit the round's diff runs from; `yes` means the failing behavior exists there (the diff does not introduce the code that produces it), `no` means the diff introduces it, and `unknown` means the diff and files cannot decide, with the reason in `reproduction`. Findings from project checks carry no value. |
| `revisions` | Starts as `[]`; a finding recorded before revisions existed reads as `[]`. When a later round re-reports an open id with a changed `reproduction` or `required_behavior`, Vitr appends the replaced content, then applies the new content; `origin` and `found_in` stay as first recorded. Each entry is exactly `{"replaced_in": <run id of the replacing round>, "summary", "reproduction", "required_behavior", "affected_paths", "acceptance_checks"}`. |
| `state` | `open` or `resolved`, with the evidence that resolved it. |
| `summary`, `reproduction`, `required_behavior`, `affected_paths`, `acceptance_checks` | What is wrong, how to see it, what must be true, where, and how to confirm the fix. |

Each finding names the property that fails and every place in the candidate where it fails: before answering, the reviewer sweeps each entry point, phase and failure path that property governs and lists each failing instance in `reproduction` and `acceptance_checks`. An open finding's id is reused only for the same failing instance; a newly found instance of the same property is a new finding. When several cohorts of one round re-report an open id, the first in cohort order supplies its content and the round appends at most one revision for it; any re-report keeps it open.

`vitr status` counts, for each series, `missed` (findings with origin `missed` plus every revision entry) and `unclassified` (findings with origin `unclassified`), resolved findings included; `quality.missed_findings` and `quality.unclassified_findings` sum them. These are the measure of first-pass completeness.

After two rounds that left high-risk findings open, the next round first produces a combined repair plan covering every open finding and how the repairs interact.

## Classifications

Every proposal and review records these classifications, so that deployment workflows can act on them:

- **Protected effects:** the change's effects from the project's protected-effect list, for example a public contract, a stored data format or reviewer isolation. Projects define their own list.
- **Authentication impact:** `none` or `authentication`.

Verification neither requires nor rejects the retired `api_version` and `api_version_request` keys, so specifications sealed before their retirement keep verifying.

## The sealed specification

`vitr-spec/1` is a JSON document committed with the change it describes.

```json
{
  "kind": "vitr-spec/1",
  "title": "Short change title",
  "change_class": "feature",
  "base": "<40-hex immutable comparison baseline selected at proposal assembly>",
  "scope": ["paths the change may touch"],
  "acceptance": [{"id": "A1", "criterion": "Observable behavior that must hold"}],
  "tests": [{"id": "T1", "layer": "unit", "target": "<runner-specific test id>", "covers": ["A1"], "purpose": "What it proves"}],
  "data_types": ["<type identifiers the change introduces or changes>"],
  "findings": [],
  "classifications": {"protected_effects": [], "authentication": "none"},
  "references": ["corpus documents the decision relied on"],
  "verdict": "APPROVED",
  "stamp": {"vitr": "<version>", "engine": "claude", "model": "<model id>", "time": "<UTC>"},
  "seal": "<sha256>"
}
```

- `base` is the immutable comparison baseline selected when the proposal is assembled. `vitr propose <file> --base <revision>` and the MCP propose assembly input `base` select a known commit equal to or an ancestor of the captured integrated `HEAD` (`proposal_commit`). Omission preserves the current `HEAD` default; explicit `HEAD` uses that same single capture. Empty/non-string, unknown, noncommit, ambiguous and nonancestor inputs fail before reviewer launch with recorded `ERROR`, no pending approval and no specification. No remote is fetched or authenticated: any known ancestor, including an unpublished ancestor, is valid. Producers own publication authority and may freshly fetch their authoritative line, record its SHA and supply it for replay-stable recovery.
- The full current source context is identified by `proposal_commit`, distinct from the selected comparison baseline. Both resolved values and the original requested base are retained in private run/pending evidence; reviewer project rules expose `base` and `proposal_commit`. Corpus/source context keeps its current live contract and does not switch to an older baseline checkout. Completion uses the captured immutable inputs despite later refs or `HEAD` moving; an MCP completion supplying `base` is an input error that leaves the pending run retryable. No additional sealed field is introduced. Old pending runs and sealed records retain their existing meaning. Base-only revisions remain reviewed changes: producers compare all acceptance/test/type/class/source obligations against the original, preserve old seals/replacement linkage and reassess any semantic change.
- `change_class` comes from the project's list, for example `docs`, `bug_fix` and `feature`.
- Each target is one runner-specific argument. A runner may expose `validate_target(config, target, scope) -> list[str]`; proposal completion preserves the original model answer, asks the actual configured runner to validate every target before constructing/sealing a specification, and adds one high-risk `requirement_gap` per returned problem with test id, unchanged target, runner and reason. Findings aggregate with model findings, required fields and project checks. Invalid targets reject without issuing a specification. Missing installed runners, validator failures and invalid hook results return `ERROR` with original answer/failure evidence retained; validation never executes tests or substitutes another runner. A runner without this optional hook, or no configured runner, retains existing behavior; incomplete model answers remain incomplete. Historical seal verification never depends on live target files or hooks.
- During proposal validation, built-in pytest targets name either existing files/directories inside the project root or absent prospective paths declared as exact literal scope entries, optionally followed by `::` selectors (parameter spaces remain intact); selector existence is not checked. Test execution still requires the committed path and ordinary missing-target behavior applies; prospective proposal acceptance creates no passing execution evidence. Node targets use one literal file/directory argument and reject pytest selectors and all glob metacharacters (`*?[]{}`), during both proposal validation and execution, including existing literal filenames; Node glob expansion cannot add outside paths or approve an unmatched empty selection. Targets are root-relative and traverse no symlink components; directory targets contain no symlinks. Built-ins enforce these confinement-target restrictions again before execution, so historical or later-changed targets cannot redirect tests into the live working tree. Unsafe runtime targets fail without test execution; ordinary missing-target and interpreter failures retain their behavior. Absent prospective paths require exact literal scope declarations; wildcard metacharacters and command-option text are rejected. Root-level directory names need no suffix; root-level names with spaces require an explicit `./` prefix, while paths beneath directories support spaces. Broad globs do not declare future files. Prose, command prefixes, options and undeclared absent paths reject. Existing paths with spaces remain valid.
- Every acceptance criterion is covered by at least one test. The project's layer rules apply, for example features need functional and integration tests.
- The seal is `sha256("vitr-spec/1\0" + canonical JSON of every other field)`. It detects accidental edits. Authenticity comes from Git history.
- A specification never contains secrets, personal data or verbatim private corpus text. Vitr scans for these before sealing.
- A change in direction produces a new specification through `vitr propose --revise`, which records the seal of the specification it replaces in `replaces`: exactly 64 lowercase hexadecimal characters. This is full approved supersession: the successor carries all surviving acceptance and test obligations. Historical specifications, seals and test results remain intact.
- `propose --revise <original> --base <revision> --base-only` (MCP assembly `base_only: true`) independently reviews a fixed, exact-content successor. Assembly requires explicit base/revise, a boolean mode, a fully verified original (including known old base and current verification rules), and canonical equality with the same root-relative committed file at captured `proposal_commit`. Uncommitted, changed, invalid or outside-project originals fail before reviewer launch. Capture the original and fixed candidate in private pending/run evidence; the candidate replaces only base and replaces, and excludes the new stamp/findings/seal until completion.
- Native factual binding: capture the exact committed original blob once at its root-relative POSIX path and captured proposal_commit, verify its shape/seal/known old base and canonical equality with the supplied original, then derive the fixed candidate from that same object. Selected base is the captured commit itself or a known ancestor; publication remains caller-owned. Completion resolves no refs and rereads no original source.
- The private closed binding has exactly original:{path,commit,seal,git_bytes_sha256,canonical_sha256}, selected_base:{commit,ancestor_of,publication:"caller-owned"}, candidate_sha256, obligations, retained_tests and effect. The eight ordered obligations follow spec.OBLIGATIONS (acceptance,tests,data_types,change_class,scope,references,fields,classifications), each exactly {field,original_sha256,candidate_sha256,equal:true}. Field hashes use canonical JSON, absent fields normalize to {}, and array order and Unicode code points remain exact. retained_tests is {count,declarations}, with literal ordered {id,layer,target} declarations. effect is {sealed_successor_only:true,tests_executed:false,source_receipt_created:false}; it describes the permitted output, never an executed result.
- SHA256 of canonical(binding), without a prefix, is stored in inputs.base_only_binding_sha256 and the run record; the full record is inputs.base_only_binding in the existing atomic0600 pending.json. Original identity contains captured40hex commit, verified64hex seal, exact Git-byte SHA256 and canonical-original SHA256. selected_base.ancestor_of is the captured proposal_commit, with reflexive reachability. These fields are private process evidence and add no public schema or format version.
- After schema validation and raw-answer capture, before applying status/content, completion checks both digests, captured commit/base/original seal, full fixed-candidate reconstruction, all facts/closed fields, exact retained declarations and effects. Canonical byte comparisons distinguish booleans from integers. The original-byte hash remains a bound typed identity fact, without reopening Git. Missing/unknown/partial/tampered binding returns ERROR/null/no specification, retains the raw answer and closes pending through existing failure handling. Old pending runs lacking both new fields and the run digest retain their prior behavior.
- Every propose prefix states fixed native base_only=false absent an admitted digest, including reconciliation. Only actual strict base-only admission supplies a validated64lowerhex digest and fixed package true-mode instructions. All arbitrary facts, paths, targets, source, corpus, proposal and original/candidate values stay fenced. Proposed future text cannot activate mode. Inherited deleted scope records history; actual retained runner targets still undergo current validation. Literal declaration count is independent of physical module count. Proposal approval creates only a sealed successor, with native tests and source-review receipts remaining separate.
- The admitted base-only decision assesses rebind soundness, exact preservation of eight obligations, and actual current target/configuration/privacy validity. Its fixed package instruction takes precedence over generic new-plan construction. Inherited classifications and tests remain original runtime declarations; moving the base alone introduces no runtime, caller, tenant-isolation, classification, layer or functional-test change. Genuine rebind/preserved-content/target/configuration/privacy incompatibilities retain rejection and ordinary-semantic-revision authority. Metadata approval endorses no implementation or validation sufficiency: the later mandatory full current-source review assesses actual enforcement, classifications, entry points, dependencies, consumers and tests and can reject genuine defects.
- In ordinary mode the reviewer writes the specification content. In explicit base-only mode the reviewer independently approves or rejects the captured candidate through schema-valid status and settled findings. Other response content fields remain raw evidence and cannot redefine the candidate. A required content change is a blocking `requirement_gap` or `design_conflict` requiring an ordinary semantic revision and fresh assessment. Full supersession carries every exact original obligation and preserves original artifacts. Proposal text alone cannot activate the mode.
- On approved base-only completion preserve every original top-level value except `base`, `replaces`, `reconciles`, `reconciliation`, `stamp`, `findings` and `seal`, including purposes, array/reference ordering and all optional `fields` keys. Exactness means identical canonical JSON bytes for each preserved value; existing file formatting/object-key canonicalization remains. Set base to captured comparison ancestor, replaces to original seal, stamp to the actual current reviewer run and seal to the native new seal. Omit original reconciles/reconciliation: the original joined node remains intact, and its complete join is inherited transitively through replaces. Kind and APPROVED verdict remain unchanged. Only completion results in this mode add `revision_mode: "base-only"` and `preserved_from` with the original seal.
- The new findings list is exactly current settled model findings, then required-field gaps, target gaps and project-check findings in normal numbering/order (`origin: initial`, `state: open`). Original findings, including nonblocking ones, are not copied, merged, transformed or claimed resolved; they remain in original artifacts and records. Current high risk rejects. Current required-field checks use preserved optional field values and can reject newly missing requirements; the original fields object remains intact. Policy class and current target/project checks use defensive copies of the actual fixed candidate. Check mutation cannot alter the captured payload or current model decision. Raw answer.json remains unchanged, including reviewer references; the successor preserves original references.
- Base-only failure table: assembly flag/dependency/read/JSON/original shape/seal/base/config/committed-identity failures record `ERROR`/null verdict/message with no reviewer, pending approval or new output. Schema-invalid answers retain existing `InvalidAnswer`/pending retry behavior. Schema-valid `INCOMPLETE` retains raw answer and returns INCOMPLETE/null verdict, closes pending and emits no output. COMPLETE plus high model findings, required gaps, target problems or project findings aggregates current findings and returns COMPLETE/REJECTED, retaining raw answer, closing pending and emitting no output. Runner operational failures and project-check exceptions record shared ERROR/null verdict/message, retain raw answer, close pending and emit no output. Constructed verification/privacy problems keep existing INCOMPLETE/null verdict/missing and unsealed-spec.json evidence, retain raw answer, close pending and emit no published output. Successful verification/privacy writes atomically with COMPLETE/APPROVED and closes pending. Completion attempts to supply base/base_only are argument errors leaving pending unchanged and retryable.

- In ordinary proposal/revision mode, a project that declares `[spec.required_fields]` gets an optional `fields` object in every specification: each declared name mapped to its value exactly as the reviewer answered it, written as canonical JSON like every other object in the specification. Exactly one answer entry with a value that is not blank (empty or only whitespace) supplies a field; no entry, a blank value or more than one entry is a `requirement_gap`, and entries for undeclared names are ignored. Without declarations a specification has no `fields`. Verification checks that `fields`, when present, maps names to values that are not blank, and never reads the current declarations, so a specification stays valid when they change. `fields` is a compatible addition within `vitr-spec/1`.
- The seed-update attribute (owner direction, Cody, 2026-12-27: "Upon approval of a spec, Vitr itself will determine that attribute."; "I think we should make it a build parameter that an implementation must provide when it thinks it needs a seed file update. That attribute is logged by Vitr, and it's all the way through its process steps."). A project that declares `[spec] seeds` gets an optional `seeds` list in every ordinary specification: the seed files the proposed change updates, which Vitr determines on approval from the proposed change, as it classifies `change_class`. Vitr's own reviewer, the role that answers `change_class`, is the source of the attribute: the proposal and the implementation supply no value, and the reviewer answers `seeds` with exact repository paths (an empty list when the change updates none), and Vitr seals them sorted and unique. An answered seed that matches no declared path is a high-risk draft `requirement_gap` and nothing is sealed. Verification checks only that `seeds`, when present, is a sorted unique list of strings and never reads the current declarations, so a specification stays valid when they change. A specification without `seeds` carries no seed update. `vitr test` and `vitr review` log the attribute in their results as `seed_update` and `seeds`, and compare it with the seed files the specification's own commits change: a changed seed file the specification does not seal, and a sealed seed the range does not change, are each a high-risk `requirement_gap` whose repair is a revised specification through `vitr propose --revise`. `vitr test` reports them as `seed_findings` and its verdict is `REJECTED` while any is present; `vitr review` establishes them when it assembles the review and records them on the run as `seed_check`, and every result of an assembled run reports them as `seed_findings` with `seed_update` and `seeds`: the awaiting-reviewer result of an assembly, completed, incomplete and error results on the command line, assembly failures after the range is read, and MCP completion errors. From assembly on, the check travels in memory with the call: a failure raised after it is established (writing the run record or its timing, completing the run) carries the check on the error, and the command line and the MCP server report it in that error result, with the run; only an MCP completion that fails before it loads its run reads the check from the run record. A completed review also adds them to its findings. A review that fails before its specification is verified and its range read (a policy refusal, an unreadable or invalid specification) reports only that failure, because no committed range was checked. Base-only revisions preserve the original `seeds`. `seeds` is a compatible addition within `vitr-spec/1`.
- Specifications are written to the `[project] specs` directory (default `specs/`) unless `--out` names a path.

### Explicit authenticated consolidation
CLI `propose proposal.md --reconcile sourceA.json --reconcile sourceB.json` (repeat for every
source; MCP assembly `reconcile: [pathA,pathB,...]`) independently reviews a semantic join.
At least two unique paths/seals are required, exclusive with revise/base_only. Each input must
be a fully verified exact committed JSON under configured specs at captured proposal_commit.
Inputs must equal all current active tips of one connected authentic component. Structural
admission permits its existing forks while retaining all other graph checks and recursive
bounded historical authentication. Invalid/modified/uncommitted/outside/missing/duplicate,
unrelated/non-tip/partial inputs ERROR before reviewer launch. Capture full originals/closure
and source paths privately; output cannot overwrite any participating original path. Current
source and selected base retain existing immutable capture semantics. Completion reconcile
overrides, like base/base_only, are argument errors leaving pending retryable.

Only this mode uses the internal propose-reconcile answer schema: existing propose content
plus required reconciliation. Default propose/review schemas are unchanged. Native completion
sets replaces to the first sorted source seal and optional reconciles to the remaining seals.
Reconciles is nonempty, sorted, unique lowercase64hex, excludes primary and requires primary
smaller than all additional seals. Model/completion input cannot replace captured edges.

Optional sealed reconciliation is required iff reconciles exists. It is an array in sorted
predecessor-seal order with exactly one object per source:
`{seal: <source seal>, obligations: [{field: <name>, disposition: preserved|changed, reason: <nonblank>}, ...]}`.
Each obligations array names exactly these eight dimensions in order: acceptance, tests,
data_types, change_class, scope, references, fields, classifications. Compare each constructed
successor dimension with that authenticated source by canonical JSON, treating absent fields
as an empty object only for comparison. Preserved means equal, changed means unequal; array
ordering is part of exact preservation. Each reason is nonblank; changed reasons explicitly
account for all changed/removed obligations and conflicts. Every input's extension metadata
is retained or explicitly assessed. Source fields keys plus current required keys may be
answered through fields, with unique nonblank values and no new undeclared names. Omission
or transformation must appear as a changed fields disposition for each affected source.
Current required-field, runner-target, privacy, policy and project checks still apply using
defensive candidate copies. Raw answers remain unchanged. The independent reviewer may
reject or remain incomplete; semantic joins never claim exact preservation of changed content.
Deterministic correspondence mismatch is high-risk requirement_gap, no successor output.
Verify checks local shape/order/reasons; graph resolution checks claims against actual parents.
Reconciliation reasons are included in privacy scanning.

Ordinary revise of a joined node emits replaces=that node's seal without copying its
reconciles/reconciliation. Base-only uses the same transitive inheritance and omits those
lineage metadata fields, preserving all other exact obligations/extension values. Historical
joined nodes, all original branches, seals and results remain intact.

## The range check

`vitr check --base <commit> [--commit <commit>] [--context <context>]` is how a build finds and runs the specification a change carries. Its candidate is `--commit`, `HEAD` by default, resolved once when the step starts; a build that captured the commit it publishes names it, so commits made in the checkout while the check runs never change what it checks. Below, `HEAD` stands for that candidate. The check compares the tree at `base` with the tree at the candidate:

- The caller's `check --base` remains this range's boundary; a specification's comparison base never implicitly replaces it. Standalone verification still checks the sealed base as a known commit; range component verification applies the active/retired rule below. `test` still runs committed HEAD and `check` runs every active specification on the single captured requested candidate; neither executes the proposal comparison baseline.
- `code_paths` is the sorted list of `[code]` paths added, modified or removed in the range.
- The range's specifications are the `.json` files under `[project] specs` (normalized to a root-relative path, so `./specs/` and `specs` name the same directory) added or modified in the range. When code changed, they also include each specification in that directory that a `Spec:` line of a code-changing commit in the range names and that is committed at the checked commit. A piece's repair commit names the specification an earlier commit of the piece committed; a range holding only the repair carries that specification, which verifies and runs its tests on the candidate like a changed one. `--metadata-only` reports `changed_spec_paths` as the changed ones only.
- Code that changed with no such specification rejects, with one problem naming the changed code. A range with no code change and no specification approves with nothing to run.
- Read every committed JSON specification in that directory to index declared seals and `replaces` links. Only undirected connected components containing an added or modified specification participate. Unchanged disconnected documents, including invalid documents and duplicate identities, have no effect. Malformed changed JSON rejects individually; malformed unchanged JSON cannot satisfy a predecessor.
- A missing predecessor in a participating component is resolved lazily at the same specification path in proper ancestors of the captured candidate. Select the matching declared seal at minimum parent-edge distance, breaking ties by ascending full commit SHA; repeated occurrences represent one identity with that representative `historical_commit`. Ancestor reachability comes from the captured candidate alone, including commits before the range base, with ancestry and path contents cached within the check. Uncommitted files, future commits, other branches and different historical paths supply no identity. Historical siblings are never introduced as active successors. Missing/shallow history remains an unresolved predecessor; unreadable Git data fails honestly.
- Historical discovery retains only ancestry metadata and one transient decoded nonmatching document per lookup, replacing it when the immutable blob changes. It reads one literal full-tree path per ancestor and then the immutable blob ID, never a full historical source tree. The first matching declared seal returns immediately in ancestor order, including invalid content for component verification; repeated occurrences are one historical identity, not duplicates. Current duplicate-path identity validation remains unchanged. Bounds for incremental historical reads: ancestor graph stdout 16MiB and at most100000 commits, one path metadata64KiB, one blob8MiB, stderr64KiB. Both pipes drain concurrently, with at most one64KiB read chunk beyond retained byte limits; the exact owned child is killed/reaped on overflow. Bound overflow, malformed Git metadata/graph, nonblob path, unavailable/corrupt object and command failure make check ERROR/null verdict before affected targets execute. Absent paths continue; malformed JSON is nonmatching. Ancestry storage is O(commits+parentedges) within graph limits; transient lookup document storage is bounded by one blob plus JSON expansion; matched bodies remain only in the participating graph. Base/candidate trees and current documents retain their existing contract. No historical cross-path discovery is added.
- Every document of a participating component authenticates its shape, seal, base syntax, coverage and classifications, including unchanged ancestors, successors and siblings. Each declared seal has one path, every `replaces` names one known predecessor, each edge names an authenticated predecessor, and cycles reject. Ordinary forks reject; explicitly reconciled forks accept only under the joined-graph rules below. Unknown predecessors, duplicate identities, unresolved forks, invalid seals or malformed specifications reject the entire component before any of its targets run. Problems identify the offending paths or identities on every affected entry. Independent valid components still run.
- Base-object availability is a second phase after all local and graph authentication, including predecessor identities, correspondence, duplicates, cycles and the unique active sink. The internal `replacement_entries(..., allow_missing_retired_bases=False)` argument defaults to strict availability for every document. Only `steps.check`, for ordinary and metadata-only range checks, passes true. In that range-only mode the first phase uses `verify(..., check_base=False)` and only a fully authenticated component checks local base-object availability for its active sink. A missing active-sink base (an unpublished base squashed away) leaves the component valid: the check adds the note `base <sha> is not in this repository` to that sink's entry and runs its tests, because the base is sealed context and never an execution input (decision 0013). Independent components remain independent. A graph with any structural problem grants no retired status. A valid retired predecessor retains its original sealed 40-hex base as historical context, with no Git-object lookup for that base. Retired bases never supply source diffs, review selection, test execution or receipts. Standalone `verify`, `test`, `review`, base-only original admission and reconciliation full-closure admission retain strict availability checks. `_reconciliation_binding` is the other production graph caller and keeps the default strict mode.
- Metadata-only uses the same two phases. A valid retired base absent from captured candidate ancestry reports `base_is_ancestor: false`, including an unavailable object; ancestry is computed from the captured candidate, without resolving the retired base. Null verdict, structural validity, current result keys and no-execution/no-record semantics remain unchanged. Active known nonancestor bases retain their existing factual ancestry result; projects own stronger publication policy.
- Each valid component runs only its unique surviving tip, including an unchanged successor when an intermediate changes. All active tips run against the one captured requested range candidate, with every exact distinct target executed once in first-appearance order across the entire check. One candidate copy and the existing `_run_targets` path serve all of them. Each active tip gets its own result from exactly its declared targets, retaining test IDs and order, its seal and context, and the captured candidate commit/code digest; all results carry the duration of that single run. Shared failures affect every declaring active tip, while a target declared only by another tip cannot manufacture a failure for it.
- Sessions interleave commits on one line; range qualification tests their complete integrated candidate. Historical `Spec:` ownership never selects test code, target existence or an older passing result. Missing current files and stale pytest selectors fail on the requested candidate without historical search or another executor. Every candidate copy is removed after success and failure, including failure to build it; an operational failure that prevents the single run completing makes the check `ERROR`, naming every active specification whose tests did not complete. Historical ownership remains the separate authenticated source-review attribution described under Delta review, with no range execution selector or compatibility flag.
- Explicit joins use every replaces/reconciles edge in an iterative acyclic graph. A component containing a fork is valid only with one sink reachable by all nodes through approved reconciliation edges. Every node and correspondence verifies; an unjoined leaf rejects the component, and independent valid components still run. One-successor nodes keep immediate replaced_by. A multi-successor node in a valid joined component has replaced_by equal to the unique active sink and additive replacement_successors equal to sorted immediate successor seals (length at least two). No other node has replacement_successors. The sink omits both fields and alone executes; every retired entry has test:null. These rules apply unchanged to transitive joins and multiple ancestors.
- Historical predecessor entries additionally carry `historical_commit` and their original `path`, remain retired with `test: null` and immediate `replaced_by`, and never execute or create historical test records. Distinct same-path versions remain separate identities. Sort all entries by `(path, historical_rank, historical_commit, seal)`, with current rank 0 and empty historical commit, historical rank 1: current entries precede historical versions of that path, then historical versions sort by their representative commit and seal. Invalid historical content contributes path/commit/seal evidence to its dependent component; existing duplicate/fork/cycle checks remain.
- `specs` lists every participating path, including unchanged component members and malformed changed paths, sorted by path. Entries keep `path`, `seal`, `problems` and `test`. Only verified retired entries in fully valid components add `replaced_by`, the immediate successor seal (the unique active sink for resolved multi-successor nodes), and keep `test: null`: in A <- B <- C, A names B and B names C. Active tips omit `replaced_by`. Invalid component entries omit `replaced_by`, retain `test: null`, and list the component problems alongside their own validation problems.
- The check evaluates committed candidates exactly: specifications and tests come from the same captured requested range candidate. Uncommitted work in the working tree never enters that candidate and never stops the check; `uncommitted_code_paths` lists the uncommitted `[code]` paths observed, as information that changes no verdict.
- A test step that does not complete (no runner, an interpreter that cannot start, a confinement that cannot be established) makes the check `ERROR` with a message naming every specification whose tests did not complete. It is never `APPROVED` or `REJECTED`.

**Failed diagnostic evidence.** A failed target's compact `outcome`, `exit` and concatenated4000-character `output` remain. Full stdout/stderr and explicitly declared necessary text logs are captured privately before candidate cleanup. Its optional `diagnostics` object is `{state: COMPLETE|UNKNOWN, manifest: {path,sha256,bytes}|null, problems: [safe_reason_codes]}`. COMPLETE attests retained/verified requested bytes and durable publication; UNKNOWN retains uncertainty from capture, policy, path, size, storage or durability failures. Known nonzero exits remain failed and REJECTED; operational actor/confinement failures remain ERROR. A later operational failure retains earlier completed failed bundles and adds their safe references to the ERROR through its cause. No incomplete diagnostics imply a source cause or approval.

Built-ins drain stdout and stderr independently with bounded tails and raw private staging. Retain at most2MiB combined payload per target,64MiB per execution,128failed bundles and16files per target. Excess bytes are drained and counted while retention becomes UNKNOWN. Passing full output is discarded. The parent copies/verifies only declared manifest artifacts before cleanup, preserving child confinement to the candidate run directory. Runtime staging context belongs to steps/diagnostics and is scoped per target through an explicit execution context; Config gains no runtime state.

A registered runner may expose `diagnostic_files(config,target,outcome)->list[str]` for at most14 exact generated candidate-relative log files. They must be untracked, nonlinked regular UTF-8 files ending .log,.txt,.jsonl,.stdout,.stderr,.out or .err. Directories, globs, absolute/traversing/symlink/hardlink/tracked/binary/database/source-tree inputs are denied. Ancillary files require that runner's `allow_diagnostic(config,target,kind,path)->bool` privacy hook. Any provided hook checks all retained streams/logs. False/nonboolean/exception withholds all raw artifacts and replaces compact output with a fixed privacy-withheld message; only safe reason codes are exposed. Privacy is project-owned and generic core stores no project-specific secret names or raw policy exceptions. Full private content never enters sealed/public source or new result metadata.

Private `vitr-diagnostic/1` manifests bind execution, runner, target/hash, executed commit, code digest, actual outcome/exit, captured/observed byte counts and artifact SHA256/size/name. `capture_state` describes byte capture; caller metadata additionally reflects durability. Each immutable slot has one unique execution/target bundle,0700 directories and0600 files. Publication fsyncs data/manifests/directories and atomically renames the completed bundle. At most128 slots each hold2MiB payload plus a128KiB manifest (272MiB maximum); existing bundles are never overwritten or automatically removed. Exhaustion or the10.5GiB free-space floor yields UNKNOWN. Owner evidence maintenance may remove eligible bundles after references/review needs settle. Shared targets share a bundle per executed commit; candidate copies are always cleaned. Source backups and database data directories are never selected for diagnostic retention; project-owned actor paths keep their existing lifecycle.

**Running the committed candidate.** `vitr test` and `vitr check` write the commit's files into a fresh directory under `.vitr/runs/`: a working-tree file is copied (a copy-on-write clone where the filesystem supports it) only when it is a regular file whose raw bytes, with no Git filters applied, hash to the committed blob, and it takes the committed mode; every other file (modified, deleted, a symbolic link) is written from Git. Untracked files are not part of the commit and are not written. The run directory holds the copy in `files/`, a plain directory of exactly the commit's files, and beside it `index`, a Git index file of the commit that Vitr writes from the project's object store and refreshes against the copy. The project's one repository serves the tests: the runner starts in `files/` with `GIT_DIR` naming the project's Git directory, `GIT_WORK_TREE` the copy and `GIT_INDEX_FILE` that index, so `git ls-files` lists exactly the commit's paths, `git rev-parse HEAD` is the candidate and `git status` shows the tests' own untracked files only. The path-valued Git variables (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_COMMON_DIR`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`) are one list in `gitio.py`: the caller's values of exactly these are restored however the run ends, and the caller's `GIT_COMMON_DIR`, `GIT_OBJECT_DIRECTORY` and `GIT_ALTERNATE_OBJECT_DIRECTORIES`, when set, reach the tests in absolute form so they name the same directories from the copy. `GIT_NAMESPACE` keeps the caller's value. Vitr reads the project's repository as the caller's environment names it, so a linked worktree or a shallow clone serves as it is, and Vitr's own commands write nothing into the project's repository: its refs, `HEAD`, index, configuration and object store are unchanged, and the commands that build the candidate index run with `core.splitIndex` and `core.fsmonitor` off, so no file is added to the project's Git directory. The commit's files and its index are the candidate. `HEAD`, the refs, the current branch and the remote settings are the project's environment, like packages imported from outside the copy: they are not part of the code digest, and a test that depends on them depends on the environment it runs in. `test` resolves `HEAD` as the candidate when the step starts, and `check` resolves `--commit` (`HEAD` by default); `HEAD` in the tests is the project's `HEAD`, so a commit made in the project while they run moves it, as for tests run in the checkout, and a check of a named older commit sees the project's newer `HEAD`. The tests' own Git commands read the project's one repository and cannot write it. The runner runs in a child process that the operating system confines before any test starts: in the child the project root, the project's Git directory, its common directory and every object directory (alternates included, nested ones too, as the caller's environment and the repository name them) are read-only, and the candidate's run directory is the one writable place inside them; paths outside them keep the access they had. Linux confines the child with unprivileged user and mount namespaces, macOS with a sandbox profile that denies those writes. A Git command a test starts with the inherited environment, in any directory, reads the project's repository with the copy as its work tree; a command started with a cleared environment finds the project's repository from the copy's location and reads the project's working tree and index. A test that writes through Git (a commit, a tag, a ref, a configuration change, an index write) or writes elsewhere under the project root fails, as a consequence of the environment it runs in; a test that works on another repository names that repository explicitly. When the confinement cannot be established (an unsupported platform, or a host that refuses the namespaces or the sandbox), no target runs, confined or otherwise: the step is `ERROR` naming the missing confinement, never a verdict, and no other mechanism is substituted. The runner's outcomes, or the exception it raised, return to the calling process, which records the results with compatible existing shapes plus optional failed-target diagnostics metadata; full raw content remains in private artifacts. `[tests] python` keeps the interpreter resolved against the project root, and because the copy sits inside the project root, tools that search parent directories (for example Node's `node_modules` lookup) find the project's installed dependencies. One copy serves every changed specification of a check, and it is removed however the step ends. Every target's recorded outcome carries `seconds`, its wall time from runner start to finished diagnostics, so a `vitr test` or `vitr check` record names its slow targets without a rerun; the pytest runner adds `--durations=20 --durations-min=1.0`, so a target's output ends with its tests of one second or more, slowest first. The pytest runner takes its root directory, configuration and `conftest.py` files from the copy only (`--rootdir` and `--confcutdir` at the copy, and `-c` naming the configuration file pytest would accept at the copy's root, or an empty configuration when there is none, so pytest never searches above the copy). The copy isolates the files the runner reads from its root. Packages the configured interpreter imports from outside the copy are the project's environment: a project whose tests import its own code through an installed editable package points them at the candidate, as Vitr's `tests/conftest.py` puts the candidate's `src/` first on `sys.path`.

```json
{
  "step": "check", "class": "deterministic", "status": "COMPLETE", "verdict": "APPROVED",
  "base": "<40-hex>", "commit": "<40-hex HEAD>",
  "code_paths": ["src/app.py"],
  "specs": [{"path": "specs/add-subtraction.json", "seal": "<sha256>", "problems": [], "test": "APPROVED"}],
  "problems": [],
  "uncommitted_code_paths": []
}
```

`test` is `APPROVED` or `REJECTED` for an executed active tip, and null for a verified retirement or an invalid component. The check approves only with no problems and every entry either carrying verified `replaced_by` evidence or passing its active-tip tests.

### Metadata-only projection
`vitr check --base <captured-base> --commit <captured-candidate> --context build --metadata-only`
and MCP check `{base:<same>,commit:<same>,context:"build",metadata_only:true}` use the existing
check path. metadata_only is a strict boolean, default false. Resolve both revisions once to full
SHAs; live refs/uncommitted files cannot replace captured committed inputs. All current range,
identity, seal, known-base, class/coverage, complete component/correspondence and bounded historical
checks remain. The return occurs before runner lookup, target collection, candidate export,
test/model execution, target validation, confinement, test recording or any store/receipt writes.
Missing runners and confinement are irrelevant. No caller retirement flag can influence roles.

Only this mode adds `mode:"metadata-only"`, requested `context`, `tests_executed:false`,
`valid:boolean` and sorted `changed_spec_paths` (the exact added/modified committed JSON
specification paths selected for this range). Top `verdict` is always null, every `test` is null.
Valid means structural validity only: no top or entry problems. It provides no test or source
approval. Existing base/commit/code_paths/specs/problems/uncommitted_code_paths and sorting remain.

Every entry adds `role:active|retired|invalid`, `spec_base:string|null`,
`base_is_ancestor:boolean|null`. Entry/component problems mean invalid role and null ancestry.
Expose spec_base only for a declared40lowercasehex value; invalid-role fields remain untrusted.
Otherwise role retired means existing verified replaced_by; active means no replaced_by.
Valid spec_base is the exact sealed known commit. Its ancestry fact is equality or proper
ancestor membership against captured candidate, using bounded native ancestry once (reusing
history ancestry if available). Existing replaced_by, replacement_successors and historical_commit
evidence is retained. All branch/duplicate/unknown/cycle/forgery failures retain native semantics.
A forward-committed exact original at a distinct current spec path supplies an authentic current
identity, with no fabricated historical_commit. Historical versions retain their actual evidence.

Known-but-nonancestor retired bases remain structurally valid. Active ancestry:false also remains
factual: native verification requires a known object, and consumers keep their stronger active-base
ancestry gates. Structural valid true exits0; COMPLETE/valid:false exits1 with invalid components
and independent valid roles preserved. No entry is called retired when its component is invalid.
Metadata facts are recomputed fresh from the captured query, not from past approvals/results.

On operational, bounded-history or invalid-boolean failure return ERROR/null verdict, mode,
context, tests_executed:false, valid:null, captured resolved base/commit or null where unresolved,
specs:[], fixed safe message "Metadata range query failed", exit3. Policy failure uses POLICY,
the same envelope and "Metadata query is disallowed by policy", exit4. Raw Git stderr/source or
exception text never enters that metadata failure response; no authoritative partial roles remain.
Default check/error fields, messages and behavior stay unchanged.

Consumers require an immutable published provider pin and their normal verified launcher/installed
runtime closure. The previous6467d80 provider has no metadata flag. Invoke the supported native
CLI/MCP fresh with literal captured IDs and verify mode/context/status COMPLETE/verdict:null/
valid:true/tests_executed:false and exact full base+commit. Match current records by path+seal
and distinguish historical_commit versions. Missing/unsupported/malformed/provider-mismatch
responses fail closed; no internal imports, consumer lineage reconstruction or fallback executing
ordinary check/tests/models is an admission mechanism. No new format/version/store/service is added.

## Test time limits

Owner direction (Cody, 2026-12-29): "The SLA for running a set of tests is 1 minute and 20 seconds. If you've spent more than 1 minute and 20 seconds testing something, your tests are wrong"; for `vitr test`, "The tests need to run in < 2m" "for anything not in new feature", and a new feature gets five minutes of testing. Vitr applies that direction as one policy with two limits: each single test is held to 80 seconds (1 minute 20 seconds), and each specification's set of tests to 120 seconds, except a `feature`, whose set has 300.

**Configuration.** `[tests.time_limits]` maps change class names to the whole seconds a specification's test set may run, and `default` covers every class it does not name. The defaults are `docs_only`, `bug_fix` and `deep_bug_fix` 120, `feature` 300 and `default` 120, so every non-feature class, Vitr's own `docs` included, runs within 120 seconds. `[tests] test_time_limit` (default 80) is the per-test limit. A value is a positive whole number; anything else fails the configuration.

```toml
[tests]
test_time_limit = 80

[tests.time_limits]
feature = 300
default = 120
```

**Which limit.** `vitr test` takes the limit of the specification's sealed `change_class`. `vitr check` runs every tested specification's targets in one candidate run and takes the largest limit among those specifications. The set's clock starts when its targets are scheduled and ends when the last finishes; a set that ends exactly at its limit is within it.

**At the limit.** The limit is a watchdog thread in the confined child. Every runner process starts in its own session and is registered with the set; when the limit passes the watchdog kills each registered process group with SIGKILL at once, a process registered after that is killed as it registers, and a target not yet started never starts. Output pipes a killed process leaves open (a descendant outside its group) are read for five seconds at most. A target the limit killed records `timed_out: true`; one never started records `outcome: "failed"`, `exit: null`, `timed_out: true`, `started: false`, `seconds: 0.0` and an output saying so. The step is then `COMPLETE` with verdict `REJECTED`: running past the limit is a test defect, the tests are too slow, and the result's `time_limit` is `{"seconds", "elapsed", "exceeded": true, "defect": "test", "message", "slowest"}`. `slowest` lists at most ten tests, slowest first, ties broken by target then test id: each started target's recorded tests (`test`, `target`, `outcome`, `seconds`; a test that started and never ended is `outcome: "interrupted"` with the seconds it had run), and a started target without per-test durations counts as one test named by its target. `message` names the elapsed seconds, the limit and the three slowest. Within the limit `time_limit` is `{"seconds", "elapsed", "exceeded": false}` and changes nothing else.

**Operational failures stay ERROR.** A timed-out set is a completed failing test result. A failure to run the set is not: when confinement, the candidate copy or a runner raises, the first target in first-appearance order that raised decides the step's `ERROR`, as when targets ran one at a time, no test result is recorded and the failed-target diagnostics already staged are published as before. The set waits at most ten seconds after its limit, in total across every chain, for the killed targets to return; a target still running then makes the step `ERROR` naming it, never waited on, and the confined child ends and takes its threads with it.

**Per-test limit.** The pytest runner loads Vitr's plugin `vitr_test_limits`, shipped in the package at `vitr/runners/pytest_plugin/vitr_test_limits.py`, with `-p vitr_test_limits` and that directory first on `PYTHONPATH`, so the project's interpreter needs no installed package; it uses only the standard library and pytest and adds no dependency. A test's setup, call and teardown share one budget of `test_time_limit` seconds. In the main thread a SIGALRM armed for each phase with the budget's remainder fails the test by name with `pytest.fail`, naming the phase and carrying every thread's stack. `faulthandler.dump_traceback_later(test_time_limit + 5, exit=True)` is the backstop for a hang outside Python or off the main thread (where no alarm is armed): it writes every thread's stack to the process's original standard error and ends the pytest process, so the target fails at once and the set goes on. The runner probes the interpreter once per interpreter and root for `xdist` and `pytest_timeout`, in a process of its own session registered with the set like a target, so the limit kills it too; Vitr waits on the probe process, never on its output pipe, then reads at most 4,096 bytes already written and closes the pipe, so a descendant holding the output open neither holds the set nor keeps a writable sink, and the probe never runs past 30 seconds, and records both in each target's outcome as `plugins`; Vitr's plugin applies whether or not pytest-timeout is installed.

**Parallel targets.** Targets that select overlapping paths (the same file, or a directory and a path inside it) form one chain and run one after another in first-appearance order; chains run concurrently on a thread pool of up to the machine's cores (`os.process_cpu_count()`, else `os.cpu_count()`). While a Darwin actor capability is active the pool has one worker, since the actor broker serves one request at a time. All targets share the one candidate copy and its confinement, as they did run one at a time; each keeps its own diagnostics staging directory and context (capture is enabled for the first 128 targets in first-appearance order), the diagnostics byte quota is shared under its lock, and diagnostics are published after the set in first-appearance order. When the interpreter has pytest-xdist and the cores per worker are two or more, the pytest runner adds `-n <cores per worker> --dist loadfile`, so a target's files spread over workers and each file's tests stay together. execnet starts each xdist worker with inherited descriptors closed, so the execution-source facts FD the runner passes to the controlling pytest process never reaches a worker by inheritance: Vitr's plugin, in the controller, hands each worker the exact facts document through `workerinput`, and the worker holds it in a new sealed, read-only, inheritable memfd that `VITR_EXECUTION_SOURCE_FD` then names, so a test reads the same facts in a worker as in the controller. The copy is Linux memfd backing, so on other platforms a target runs in one process whenever execution-source facts are advertised. Outcomes and records keep first-appearance order whatever order targets finish in, and the verdict is `APPROVED` only when every target passed, the seed check found nothing and the set held its limit.

**Timings in the record.** Every target outcome keeps `seconds`. In a limited set the plugin's controlling pytest process appends one JSON line per test start (`event`, `nodeid`, `time`) and end (`event`, `nodeid`, `outcome`, `seconds` of setup, call and teardown together) to the target's file under the run directory's `timings/`, and the runner records them as `durations`, slowest first, at most 200, with `durations_total`. The test record carries `time_limit`; a `vitr check` result carries `time_limit` only when the set ran past its limit, so results within the limit stay identical between the command line and MCP. The review's `native test result` shows each target's `seconds`, `timed_out` and five slowest tests, and the set's `time_limit`, when the record has them.

## Request identity

Request identity lets Vitr tell when it is asked the same thing twice.

**What identifies a request.** Request identity applies to `review`. The review request text is the specification's seal followed by the words of the request. `request_sha256` is the SHA-256 digest of the review request text and the candidate's code: the content of every code path in the commit under review, as the project's `[code]` patterns define them. Every review result and receipt carries it, along with the commit it was read from. Two commits that differ only in non-code files have the same code, so a receipt for one is valid for the other.

**Knowledge is live.** The corpus, its indexes, configuration and reviewer instructions change continuously. Each assessment reads them as they are when it runs, and they are excluded from request identity. Results cite the documents they relied on in `references`.

**Each command is its own run.** Every issue of a command is a separate run with its own inputs, and Vitr never answers it from an earlier result. A request names its candidate as a Git commit, and the review reads that commit, whatever happens in the working tree.

**Repeat detection.** A new request whose `request_sha256` matches an earlier request is a repeat. A repeat means the earlier attempt did not do its job: its answer was unusable, incomplete, wrong, or not acted on. For a repeat, Vitr:

1. Links the new attempt to every earlier attempt with the same identity, along with their statuses, verdicts and findings.
2. Gives the reviewer those earlier attempts as context, so it addresses why they did not settle the request.
3. Records a repeat event with a cause: `recommendation_defect`, `implementation_deviation`, `incomplete`, `environment_failure` or `undetermined`. Cause classification for `undetermined` events is completed when evidence arrives.

Repeat events, together with first-pass outcomes and findings marked `missed`, are Vitr's quality record. `vitr status` and the run records report them, so projects can improve their reviewer instructions and corpus where Vitr fails.

Reworded review requests for the same candidate have different digests. Vitr links them as related attempts when they share the candidate's code, and counts them in the same quality record.

**Subject attribution.** Related code identity alone establishes no shared review subject.
Private prompt observations retain each record's actual spec seal, request/code digests, commit,
status and complete findings. Exact repeats and changed requests of the selected authenticated
directed lineage are distinguished from other or unknown subjects. Conservative lineage
resolution establishes only the current selected seal; absent/malformed historical spec identity
stays unknown. Selected subjects include stored `summary` and `coverage_gap` alongside
`missing` and `message`, for exact repeats and other requests of that lineage. Absent fields
in older records appear as null. A summary reports prior observations; a coverage gap reports
remaining assessment. These attributed reports establish no verified coverage, cached answer or
current approval. The fresh reviewer independently verifies applicable observations against the
current candidate, dependencies, live authorities and reviewer configuration before carrying
unchanged coverage forward, and separates verified unchanged observations from remaining
assessment. `same_code` proves code identity only; changed or uncertain inputs and open findings
still require examination with all required source and authority coverage.
Foreign/unknown free-form summary, coverage-gap and missing/message checklists stay in their unchanged
original records and create no selected obligations. All their actual findings remain available
with origin and affected paths for fresh shared-dependency/invariant relevance assessment;
uncertain interactions require examination. Finding IDs stay local to the origin run/spec and
verdicts remain historical facts, never current decisions. This private model-input presentation
is not a published JSON contract; stored formats, repeat events and public schemas are unchanged.


## Corpus

The corpus is the project's knowledge, organized for learning how the project behaves and why.

- **Authorities:** documents every review reads, such as the constitution and the architecture overview.
- **Decisions:** owner decision records. A proposal that adopts an option a decision record rejected is a high-risk finding.
- **Topic references:** a map from terms to document sections. When a request or proposal mentions a topic, its sections join the review, and each referenced heading must exist.
- **History:** resolved issues and review findings, so known failure modes stay visible.
- **Patterns:** curated code examples of the project's accepted approaches.
- **Document groups:** named sets of files selected by path globs, such as a folder of issue conclusions or the project's guides. A group is knowledge only an index holds: its files are never read or listed into a prompt and reach the reviewer only through retrieval, so a group may span thousands of documents.
- **Indexes:** optional named vector indexes, each over the sources the project chooses. Every configured index is queried for every assessment. Index kinds are extensions (`vitr.retrievers`).

Prompt rendering retains each captured authority verbatim and every selected topic reference. For a nonempty topic, it compares its exact UTF-8 bytes with the already-captured full authority whose key exactly equals the topic reference's source before `#`. Only exact containment and a strictly smaller rendered body permit replacing the duplicate text with fenced factual metadata: `{included_in_authority, utf8_start, utf8_bytes, sha256}`. The offset is the first exact byte occurrence, the size and lowercase SHA256 cover the captured topic bytes, and the original topic label/reference remain. Size compares the existing `Prompt.data` JSON rendering (`indent=2`, `ensure_ascii=False`, UTF-8) with the verbatim topic body; equal-size or shorter originals remain verbatim.

Absent authorities, different captured contents or source keys, empty bodies, and Unicode/whitespace-normalized-only matches retain the original topic text. The renderer rereads no source and uses no stale cache. Captured sections, private-text collection, retrieved items, listings, project metadata and request/receipt identities remain unchanged. Pointer values remain data and confer no source, test or decision approval. Existing delivery binds and reconstructs the exact newly assembled prompt, retaining all knowledge bytes and named references without duplicate bodies.

### Indexes

Vitr manages the whole life cycle of every index: where it is stored, how it is built and replaced, and when it is removed.

**Configuration.** Each `[corpus.indexes.<name>]` table configures one index. A name is non-empty and uses only ASCII letters, digits, `_` and `-`. `kind` names a `vitr.retrievers` extension. `sources` is a non-empty list of distinct names drawn from `authorities`, `decisions`, `history`, `patterns`, `code` and `documents.<group>`, each of which `[corpus]` (or `[code]`, for `code`, and `[corpus.documents]`, for a group) must configure. Any other keys are the retriever's own settings. `path` and `collection` are rejected, because Vitr chooses where every index lives, and so is a `[corpus] index` setting. Without `[corpus.indexes]` there are no indexes.

```toml
[corpus.documents]
issues = ["docs/issues/**/*.md"]
guides = ["docs/guides/**", "docs/runbooks/*.md"]

[corpus.indexes.knowledge]
kind = "chroma"
sources = ["authorities", "decisions", "history", "documents.issues"]

[corpus.indexes.code]
kind = "chroma"
sources = ["code", "patterns"]

[corpus.indexes.guides]
kind = "chroma"
sources = ["documents.guides"]
```

**Document groups.** `[corpus.documents]` maps each group name (non-empty, ASCII letters, digits, `_` and `-`) to a non-empty list of path globs in the `[code]` glob syntax: `*` and `?` match within one path component and `**` across components. A glob is relative to the project root and uses `/`; one that is empty, absolute, contains `\`, has an empty, `.` or `..` component, or names `.vitr` or `.git` is rejected. A group no index names is allowed. Several indexes can cover different folders by naming different groups, and one index can name several.

**Source documents.** An index's documents are the current files of its sources, as unique project-relative POSIX paths in sorted order, each with its UTF-8 text. Authorities are the configured files. Decisions, history and patterns are the text files under their directories, as the corpus lists them. A document group's files are those any of its globs matches: Vitr walks the directory named by the glob's literal leading components (the project root when it has none) without following directory links and skipping `.vitr` and `.git` directories, and keeps each matched file whose suffix is one the corpus reads as text (`.md`, `.txt`, `.rst`, `.toml`, `.json`, `.yaml`, `.yml`). Each glob must match at least one such file. A leading directory that is missing or is a link, a walked directory that cannot be read, and a matched file that resolves outside the project or is not a regular file each fail plainly, naming the glob. Code is the project's current files as Git lists them (tracked, and untracked files that are not ignored) that match `[code] include` and not `exclude`, outside `.vitr/`. A file named by more than one source counts once. A missing file, an unreadable file or text that is not UTF-8 fails plainly. `sources_sha256` is the SHA-256 digest of the canonical JSON of the list of `[path, sha256(text)]` pairs in that order, and `documents` is the list's length.

**Storage.** Vitr owns `.vitr/index/` privately:

- `.vitr/index/lock`: the reindex lock, a directory, so an index may itself be named `lock`.
- `.vitr/index/<name>/builds/<id>/`: one complete build. The id is the UTC build time and a random suffix, such as `20261129T155115Z-3f2a9c01`.
- `.vitr/index/<name>/current.json`: the live build's record, replaced atomically. A published build is never changed.

```json
{
  "name": "knowledge",
  "id": "20261129T155115Z-3f2a9c01",
  "kind": "chroma",
  "sources": ["authorities", "decisions", "history", "documents.issues"],
  "sources_sha256": "9d5ed678fe57bcca610140957afab571b3c1f4b2e9a3b1d1a2f8d2f0e6c1a0b7",
  "documents": 1242,
  "chunks": 9310,
  "built": "2026-11-29T15:51:15Z"
}
```

**Reindexing.** `vitr reindex` rebuilds every configured index, and `vitr reindex --index <name>`, repeated as needed, rebuilds the named ones; the MCP `reindex` tool takes the same selection as an optional `indexes` array. Each name is rebuilt once, in sorted name order. An unknown name fails the step before anything changes. The step holds an exclusive lock on `.vitr/index/lock` for its whole run, so concurrent reindexes run one after another, and the lock is released however the run ends. For each selected index, Vitr:

1. Collects its source documents.
2. Creates a new, empty build directory and has the retriever build the complete index there.
3. Writes the new `current.json` atomically, which makes the new build live, even when the sources are unchanged.
4. Removes that index's other builds.

A failure before publication removes that attempt's directory, leaves the index's live build as it was, and the step goes on with the other selected indexes. After the selected indexes, still under the lock, Vitr removes everything in `.vitr/index/` that belongs to no configured index, keeping the lock; unselected configured indexes are untouched. A failure to remove old storage is reported without undoing a publication. Removal never follows links out of `.vitr/index/`.

The result names every published index with its new record and the id it `replaced` (null for a first build), and every failure in `errors`, keyed by index name or by `$run` for a failure of the run itself. Any error makes the step `ERROR` (exit code 3) and keeps the successful publications in `indexes`; otherwise it is `COMPLETE` (exit code 0). With no configured indexes, a reindex succeeds with empty `indexes` after removing obsolete storage.

```json
{
  "step": "reindex",
  "class": "deterministic",
  "status": "ERROR",
  "verdict": null,
  "indexes": {
    "code": {
      "name": "code",
      "id": "20261129T155117Z-0b6d44e2",
      "kind": "chroma",
      "sources": ["code", "patterns"],
      "sources_sha256": "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae",
      "documents": 118,
      "chunks": 905,
      "built": "2026-11-29T15:51:17Z",
      "replaced": "20261128T090000Z-77aa01cd"
    }
  },
  "errors": {
    "knowledge": "Rebuilding index knowledge failed: Building the chroma index failed: embedding service unavailable; its live build is unchanged"
  }
}
```

**Retrievers.** A retriever is a factory that takes the project configuration and the index's own settings and returns an object with two methods:

- `build(documents, directory)` takes every source document as `(path, text)` and the new, empty build directory, builds the complete index there, and returns exactly `{"chunks": n}` with a non-negative integer `n`.
- `query(directory, text, limit)` reads the build in `directory` and returns at most `limit` items, nearest first, each with exactly the string keys `source` and `text`.

Vitr rejects any other result plainly and never substitutes another retriever or store.

**Retrieval.** Every step that reads the corpus queries every configured index, in sorted name order, for at most eight items each, keeping each retriever's order. Vitr resolves `current.json` and the build it names before querying, and a query holds that build until it finishes, so replacing or removing a build never disturbs a query in progress. Each item reaches the reviewer as a data item labelled `retrieved <name> <source>`, and its text is part of the specification privacy scan. An index with no published build, or with a missing, corrupt or differently configured one, fails the step plainly with an `ERROR` naming the index and telling the user to run `vitr reindex`, as does any failure of a query; a query never creates or rebuilds an index and never falls back to another. Indexed code is supplemental knowledge: the candidate a review reads always comes from the named commit, and index records never enter request identity, receipts or test results.

**Freshness.** `vitr status` reports `indexes`: each configured name maps to its live record plus `fresh`, or to null before its first build. `fresh` is true when the record's kind and sources match the configuration and its `sources_sha256` matches the digest of the sources as they are now. Status reads records and sources only; it builds nothing and loads no retriever. A corrupt record or a source that cannot be read makes status `ERROR`.

```json
{
  "indexes": {
    "code": null,
    "guides": null,
    "knowledge": {
      "name": "knowledge",
      "id": "20261129T155115Z-3f2a9c01",
      "kind": "chroma",
      "sources": ["authorities", "decisions", "history", "documents.issues"],
      "sources_sha256": "9d5ed678fe57bcca610140957afab571b3c1f4b2e9a3b1d1a2f8d2f0e6c1a0b7",
      "documents": 1242,
      "chunks": 9310,
      "built": "2026-11-29T15:51:15Z",
      "fresh": false
    }
  }
}
```

**The chroma retriever.** The built-in `chroma` kind (`pip install vitr[chroma]`) takes no settings. Each build is a complete Chroma store in its build directory, with one collection named `vitr`. It splits each document into fixed-size character chunks with overlap, with sources `<path>#<n>`, and embeds every chunk of every document on each build. A build of no documents queries as empty. A missing `chromadb` package fails plainly, naming `vitr[chroma]`, as do embedding and store failures. The retriever turns off Chroma's anonymized telemetry.

## Delta review

A continuation belongs to the same assignment and round. Its findings are reconciled as
specified in Findings before the usual cohort and series processing. Partial progress never
advances a series. The final reviewer independently verifies applicability and completes the
whole current assignment.

A review series keeps, for every code path and validation, the content digest it was reviewed at. A later round re-examines code paths whose content changed, along with the paths that depend on them, and every open finding. Unchanged coverage and passing validations carry forward with their original evidence. The final approval covers the specification's changes as they stand in the whole current candidate.

A specification's `base` remains the first review comparison/ownership boundary, including when selected explicitly at proposal assembly; later rounds retain their recorded boundaries. The reviewer assesses the current full candidate and its production dependencies, and selecting an older ancestor grants no obligation, source, test or class exemption.

Sessions interleave commits on one line, and a review never fails a specification for another commit's change (owner direction, Cody, 2026-12-10: "NOTHING SHOULD BLOCK OR FAIL A VALIDATION BECAUSE OF IT"). For source-review attribution, a specification is owned when a commit in `base..commit` changes a `[code]` path other than specification files and carries a `Spec:` line naming it. This attribution never selects the range check's execution commit. An owned specification's changed paths are those its own commits change since the previous round (since `base` in the first round), each against its first parent, and its diff is those commits' own patches; a round with no new own commit has no changed paths and still assesses every open finding. The reviewer reads the whole candidate: the code the owned changes rely on and the downstream consumers they affect are in scope wherever they came from, and an interleaved change is assessed for how the specification's changes depend on it or affect it. A defect that only another commit's change introduces is that commit's specification's to report. A specification no commit in `base..commit` names has no ownership evidence and is reviewed over every code path changed since the previous round, as before.

Source ownership is authenticated against the actual regular Spec blob and seal at each code commit's literal configured-root path, and the selected directed replaces/reconciles ancestry. Current spelling alone supplies no historical ownership. Joined parents authenticate individually with existing correspondence rules; historical canonically identical aliases locate documents, while current duplicate/conflict rules remain strict. First successor review includes real inherited source even when its own commit is pin-only or its base moved forward. Retired source authorization executes no retired tests and needs no retired base lookup. Native completed round metadata records source_selection (mode/seals/proofs/first_paths/first_review_commit) alongside its existing code map; older rounds load without that optional key. Later rounds preserve existing completed-round dependency/open-finding semantics. No partial observation or verdict cache is introduced.

Owned selection attributes changes while the entire current candidate remains available for dependency and interaction tracing. A foreign change is examined/reported when it affects a selected dependency/invariant/acceptance or is induced by the selected change; pure independent defects retain their own owner. Uncertain interactions require inspection. Valid no-code successor scope is explicit; standalone unowned fallback remains compatible. Historical failure uses honest conservative source examination with a recorded reason, never optimistic empty ownership. Conservative examination reviews every code path whose content differs between the candidate and each base the specification and its still-found predecessors declare, with the diff from the specification's base, and the prompt says so; a predecessor that squashed history no longer holds narrows nothing and is no finding by itself. The review prompt also carries the project's seed paths and the deterministic seed check, so the reviewer judges the seed-update attribute against the configured seed files only. Looking up a specification document in history visits only the ancestors that change the specification directory (every other ancestor's directory tree equals one of theirs), and lists only that directory at each. In `check`, a retired document found in history whose own predecessor history no longer holds (a code line squashed one commit per release) ends its recorded chain; a current document still names only seals history holds. Existing topological oldest-first log order, first-parent merge diffs and separately considered reachable parents remain; each commit/path patch is emitted once even with multiple matching trailers.

Every review prompt, each cohort's included, carries the `vitr test` result recorded for the specification's seal and the candidate's code digest as the data item `native test result`: its binding, commit, code digest, seal, verdict, time, context, uncommitted code paths, and each test's id, target, outcome, exit code and the last 2,000 characters of its output. When no result is recorded, the item says so, so the reviewer judges execution evidence from its input in the same round. A policy that requires a passing test still refuses the review first.

Large candidates are split into cohorts that review in parallel. `[review] cohort_paths` (default 40) is the number of changed code paths above which a review splits, and `[review] cohorts` maps cohort names to path patterns, in order. Without it, the cohorts are `governance` and `implementation` with no patterns, and `verification` with the project's `[tests] layers` directories. A project's own table replaces the defaults, and `implementation` always exists.

- Each changed code path joins the first cohort whose patterns match it, otherwise `implementation`.
- A review splits only when the changed paths exceed the threshold and two or more cohorts are non-empty. A round that needs a combined repair plan is always reviewed by one reviewer.
- A cohort COMPLETE attests its assigned part, relevant criteria and production tracing, including reported high-risk findings; it requires no sibling result or aggregate verdict. The native core alone combines all exact captured cohort keys/statuses and decides the whole review.
- Each cohort's reviewer runs in parallel with the whole candidate available, its own run directory, its cohort's changed paths and diff, every open finding and any earlier attempts.
- One decision combines the cohorts in cohort order. New findings are numbered in that order. An open finding that any cohort re-reports stays open under its id. References and classifications combine by union.
- A cohort answer marked `INCOMPLETE` is decided like a complete one and its unread material is joined into the review's `coverage_gap`. If any cohort returns no answer, the review is `ERROR` when an engine failed and `INCOMPLETE` otherwise. It has no verdict, and the series is unchanged.
- The result, run record and receipt list each cohort's name, engine and model. The top-level `model` is the one model used, or the distinct models in cohort order.
- Cohorts never affect request identity.

## Ranking

Decision record: [0014](../decisions/0014-optional-ranking-engines.md).

An agent that has drafted several alternative proposals for one problem asks Vitr to rank them.
`vitr rank <proposal> <proposal>...` (the MCP `rank` tool, with `proposals`, a list of texts) takes
two through 25 alternatives and returns them best first. `vitr propose <proposal> --alternative
<proposal>...` ranks the proposal and its alternatives, then runs the propose step exactly as
`vitr propose` does on the top-ranked text, with the same `--revise`, `--out`, `--base`,
`--base-only` and `--reconcile`; its result adds `proposal_source`, `ranking`, `ranking_run` and
`ranker`. A ranking that does not complete is returned as the result and nothing is proposed.

**Class and policy.** `rank` is a `model` step under every engine, and it is policy-checked for its
context before any engine runs: a context whose policy does not allow `model` returns `POLICY`
and runs nothing. Ranking has no verdict and decides nothing; it orders alternatives for the agent.

**Engines.** The ranking engine is `--ranker` (MCP `ranker`, assembly only) when given, else
`[ranking] engine`, else `reviewer`. Jev runs only when one of those names it.

- `reviewer`: the project's configured reviewer ranks the alternatives in its own isolated session
  with the reviewer role, the project's reviewer instructions, `reviewer/rank.md`, the corpus
  gathered for the alternatives, the ranking criteria and each alternative as a labelled data item.
  From the command line it is a fresh agent-CLI session within `[budgets] rank_seconds` (default
  180); over MCP it is two-phase like `ask`. The answer (`schemas/rank.json`) is `status`,
  `ranking` (every alternative's id exactly once, best first, each with a `rationale`),
  `references` and `missing`. An answer that does not match the schema or ranks any id other than
  exactly once leaves the run open for a corrected answer. An answer marked `INCOMPLETE` ranks like
  a complete one and its `missing` text is reported as `coverage_gap` (decision 0013).
- `jev`: the operator's command ranks through Jev. Jev is never a requirement or dependency of
  Vitr: a Vitr instance can use it only when its operator has Jev access configured in their own
  environment, and names the command that uses that access in `vitr.toml`.

**Configuration.**

```toml
[ranking]
engine = "jev"                     # the default ranking engine; "reviewer" when absent
criteria = [                       # optional; Vitr's defaults when absent
  { id = "fit", instruction = "How well does it follow the architecture?", levels = ["Conflicts", "Partly", "Fully"], weight = 2 },
]

[ranking.jev]
command = ["tools/jev-rank"]       # an argument list, run from the project root
timeout = 25                       # seconds, 1 through 25; default 25
```

`[ranking]` holds exactly `engine`, `criteria` and `jev`; `[ranking.jev]` holds exactly `command`
(non-empty strings) and `timeout` (a whole number of seconds from 1 through 25). `engine` is `reviewer` or `jev`, and
`engine = "jev"` without `[ranking.jev] command` fails the configuration plainly. `criteria`, when
present, lists one through six criteria in Jev's shape, each with a unique non-empty `id`, an
`instruction`, two through ten non-empty `levels` lowest first, and a `weight` above 0 and at most
100 (default 1). Vitr's default criteria are `fit` (the constitution, architecture and decisions,
weight 35), `correct` (solves the stated problem for its cause, 30), `complete` (behavior, paths and
tests, 20) and `simple` (small for what it achieves, 15). Both engines rank against the same
criteria.

**What an operator configures to use Jev.** Access to a Jev rank operation in their own
environment, such as a Jev account or a platform service that publishes Jev ranking, with its
credentials held where that environment keeps them; a command that reads a Jev rank request and
writes a Jev rank result using that access; and `[ranking.jev] command` naming it. Adding
`[ranking] engine = "jev"` makes Jev the project's default ranking engine; without it Jev runs only
for a call that passes `--ranker jev`.

**The 25-second bound.** Owner direction, Cody, 2026-12-17: "25s is what call to Vitr must stop
in." A Jev ranking stops within `[ranking.jev] timeout`, which defaults to 25 seconds and is at
most 25; a larger value fails the configuration plainly. The bound covers the Jev command from its
start: Vitr starts it in its own process group, and when the timeout passes it kills that whole
group, reaps the command, closes its own pipe ends without reading further and returns `ERROR`
with the reason "The Jev command did not answer within <n> seconds", recording the run. A process
that the command moved into another session or process group is outside the group Vitr kills; Vitr
never waits on it, so it cannot hold the call open, and it stays the command's responsibility.

**The Jev command contract.** Vitr runs the command from the project root with the operator's
environment, writes one JSON request to its standard input and reads its standard output:

- Request: exactly `items` (one per alternative, `{"id": "P<n>", "content": "<text>"}`, in the order
  given), `criteria` (the configured criteria) and `brief` (Vitr's statement of the ranking task, at
  most 8,192 characters). Vitr refuses a request over 65,536 UTF-8 bytes before the command runs.
- Result: a JSON object whose `items` holds one entry per submitted id, each with an integer `rank`
  (never a boolean), `item` with its string `id`, a finite numeric `score` and a `criterion_scores`
  object holding a finite number for every configured criterion id. Vitr keeps only those fields:
  each ranked entry is its id, rank, score and the configured criteria's scores, and nothing else
  from the result reaches a ranking or a run record. Ranks are consecutive
  from 1 and each id appears exactly once; Jev itself orders equal scores by input order, and Vitr
  keeps Jev's ranks. Other fields are ignored.
- Failure: the command exits non-zero, or writes `{"error": "<reason>"}`, where the reason is one
  of `access_unavailable`, `unauthorized`, `forbidden`, `not_found`, `rate_limited`,
  `service_unavailable`, `timeout`, `invalid_request`, `invalid_response`, `unexpected_error`, or
  `http_<status>` with a three-digit HTTP status. Vitr reports `ERROR` with the exit status and the
  reason. It reproduces no other text from the command: any other error text is reported as
  withheld, and a result that names an id Vitr did not submit is reported by count, never by its
  text, so command output never
  carries a credential into a result or a run record. A command that cannot start, exceeds its
  `timeout`, writes anything but JSON, or returns a result with a missing, repeated or unsubmitted
  id, a non-string id, a non-integer rank or ranks that are not consecutive is also `ERROR` with
  its reason, on every entry point (`vitr rank`, the MCP `rank` tool and `propose --alternative`).
  Vitr never reproduces the command's standard error, passes no credentials to it, stores none in
  its records and substitutes no other engine.

**Result.** `step` `rank`, `class` `model`, `status` `COMPLETE` (or `ERROR`, `POLICY`, and
`AWAITING_REVIEWER` while an MCP reviewer ranking is assembled), `verdict` null, `ranker`, `engine`
(the reviewer engine, `caller` over MCP, or `jev`), `model` (the reviewer's model, or `jev`),
`ranking` (best first: `rank`, `id`, `source`, and `rationale` from the reviewer or `score` and
`criterion_scores` from Jev), `request_sha256`, `run`, and for the reviewer `references` and
`coverage_gap`. A source is the proposal's file path on the command line and `proposal <n>` over MCP.

**Provenance and identity.** Every rank run records its engine, model, the alternatives' ids,
sources and text digests, and `request_sha256`, the SHA-256 of `vitr-rank/1`, the ranking engine,
the criteria and the alternatives' texts in order. Every rank request is assessed fresh. A request
whose `request_sha256` matches earlier rank runs is recorded as a repeat linked to them (see
Request identity), and the result carries the repeat event.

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

[corpus.documents]
guides = ["docs/guides/**"]

[corpus.indexes.knowledge]
kind = "chroma"
sources = ["authorities", "decisions", "history", "documents.guides"]

[reviewer]
instructions = "docs/vitr-reviewer.md"
engines = ["codex", "claude"]
models = { codex = "model-id", claude = "model-id" }
efforts = { codex = "medium", claude = "medium" }

[change_classes]
docs = { tests = "changed" }
bug_fix = { tests = "spec" }
feature = { tests = "spec", stages = ["smoke", "integration"], layers = ["unit", "functional", "integration"] }

[code]
include = ["src/**", "tests/**", "pyproject.toml"]

[tests]
runner = "pytest"
python = ".venv/bin/python"
layers = { unit = "tests/unit/", functional = "tests/functional/", integration = "tests/integration/" }

[classifications]
protected_effects = ["public-contract", "stored-data-format", "reviewer-isolation"]

[budgets]
review_seconds = 180

[review]
cohort_paths = 40
cohorts = { governance = ["docs/**", "src/policy/**"], implementation = ["src/**"], verification = ["tests/**"] }

[policy.implementation]
allow = ["deterministic", "model"]
decides = ["deterministic", "model"]

[policy.build]
allow = ["deterministic"]
decides = ["deterministic"]
```

`[ranking]` is optional and selects the ranking engine; see Ranking.

`[spec.required_fields]` is optional. It maps each field every specification must carry to a description of what it holds, for example:

```toml
[spec.required_fields]
first_release = "Who receives the change first."
acceptance_environment = "Where and how the acceptance criteria are tested."
```

A field name matches `^[a-z][a-z0-9_]*$` and its description is not blank. The propose step gives the declarations to the reviewer in the project rules as `required_spec_fields`, and the reviewer answers each one in `fields`.

`[spec] seeds` is optional. It lists path globs naming the project's seed files, for example `seeds = ["db/seeds/*.json"]`; the propose step gives them to the reviewer in the project rules as `seed_paths`, and the reviewer answers the seed-update attribute in `seeds`.

`[tests] python` is optional. It names the interpreter the `pytest` runner starts, for a project whose tests need their own installed packages. A value containing a path separator is a path resolved against the project root; any other value is a command name. Without it the runner uses the interpreter Vitr runs in. When the named interpreter cannot be started, `vitr test` returns `ERROR`; Vitr never runs the tests with another interpreter.

`[tests] test_time_limit` and `[tests.time_limits]` are optional and set the test time limits; see [Test time limits](#test-time-limits).

Vitr keeps its run records, review series and indexes under `.vitr/` in the project. That directory is ignored by Git.

## Engines

Native Codex source reviews bind an internal monotonic deadline at assessment start. Both
attempts include delivery preparation, process launch and return validation in this deadline.
The adapter supplies remaining fractional seconds at each launch and checks time again after
validation. Each attempt uses its own initial or continuation directory under its assignment,
the same configured model, effort, schema, ephemeral read-only sandbox and candidate.
Process errors, missing evidence and timeouts never trigger substitution or a third call.

The engine is the agent running Vitr. A model step runs in two phases: assembling builds the reviewer prompt from the project's corpus and opens the run, and completing takes the reviewer's structured answer and runs the step's result processing. The reviewer is whoever answers the prompt, in its own isolated session, with Vitr's reviewer role and the project's reviewer instructions and no other context.

- **Over MCP, the engine is the calling agent.** A model tool called without an answer assembles the step and returns the prompt, the answer schema and the run id; called again with the run and the answer, it completes the run. The server runs no reviewer process. The run records the engine as `caller` and the model the caller reports.
- **From the command line, the engine is a fresh agent-CLI session.** An engine adapter launches one reviewer process and returns its JSON answer.
  - **claude:** the Claude Code CLI in print mode, restricted to read-only tools, with the response schema enforced.
  - **codex:** the Codex CLI in its read-only sandbox, with the response schema enforced.

`[reviewer] models` maps engine names to model ids. Both command-line engines require an entry and refuse to start without one, with an error naming the setting (`[reviewer] models.claude`, `[reviewer] models.codex`); neither ever runs its CLI's default model. Each runs the configured model and records the configured id.

`[reviewer] efforts` is optional and maps engine names to effort levels, each a lowercase word that the engine's CLI accepts. The claude engine passes its level as `--effort <level>`, and the codex engine as `-c model_reasoning_effort="<level>"`. An engine without an entry passes no effort argument. Vitr validates the form of a level, and the CLI validates the level itself.

Owner direction, Cody, 2026-12-10 and 2026-12-14: the reviewer runs on the cheapest, fastest model each engine accepts, at effort `medium` ("I want to use the fast models. You can use medium reasoning though. None is wrong"; decision record `Vault/docs/decisions/0012-reviewer-effort-medium.md`). A project lists the faster engine first. Vitr's own `vitr.toml` runs codex with `gpt-6-luna`, then claude with `claude-haiku-5-5`, both at effort `medium`, and `vitr init` starts a project with claude, `claude-haiku-5-5` and `medium`.

The reviewer runs in a separate session with no session history. The project's reviewer instructions and Vitr's reviewer role are given only to that session. The engine and model used are recorded in every stamp. On the command line, a missing engine fails the step plainly; Vitr does not switch to another engine on its own. A malformed answer fails the completion and leaves the run open, so the reviewer can answer again.

## Extension points

Vitr discovers extensions through Python entry points:

- `vitr.engines`: reviewer process adapters.
- `vitr.retrievers`: index kinds, such as vector indexes (`chroma` ships with Vitr). See Indexes.
- `vitr.runners`: test runners that run a specification's tests and record per-test results; an optional callable attribute `validate_target(config, target, scope) -> list[str]` defines that runner's pre-seal target contract without executing tests (`pytest` and `node --test` ship with Vitr; `pytest` starts `[tests] python` when it is set). Runner-owned optional `diagnostic_files` and `allow_diagnostic` attributes follow the failed-diagnostic contract; they supply exact generated log declarations and private-value approval, with framework-owned capture/publication.

- Jev ranking is not an extension: it is the `jev` ranking engine, reached through the operator's command (see Ranking).
- `vitr.checks`: deterministic checks a project adds to proposal and review steps. Their findings carry no `in_previous_candidate`: origin `initial` in round 1 and `unclassified` after.

## Commands

| Command | Does |
|---|---|
| `vitr init` | Writes a starter `vitr.toml` and reviewer instructions, and installs the client skills. |
| `vitr ask "<question>"` | Answers from the corpus with sources. |
| `vitr propose <file> [--base <revision>] [--revise <original> --base-only] [--reconcile <source>]...` | Reviews a proposal and writes a sealed specification on approval. |
| `vitr rank <proposal>... [--ranker reviewer\|jev]` | Ranks two through 25 alternative proposals for one problem, best first. See Ranking. |
| `vitr propose <file> --alternative <file>...` | Ranks the proposal and its alternatives, then reviews the top-ranked one. See Ranking. |
| `vitr verify <spec>` | Checks a specification's shape, seal, coverage and base. Deterministic. |
| `vitr test <spec>` | Runs the specification's tests on the code committed at `HEAD`, in a plain copy of the commit's files served by the project's one repository, and records the result against its code digest; uncommitted code paths are listed and never refuse the run. Deterministic. |
| `vitr check --base <commit> [--commit <commit>] [--metadata-only]` | Checks the range from `base` to `--commit` (`HEAD` by default) for a build. Deterministic. See The range check. |
| `vitr review` | Reviews the finished change and writes a receipt on approval. |
| `vitr reindex [--index <name>]...` | Rebuilds every configured index, or the named ones, completely from the current sources, and publishes each new build atomically. Deterministic. See Indexes. |
| `vitr status` | Shows the current series, open findings, coverage and each index's freshness. |
| `vitr skills install` | Installs the client skills into the project's agent skill directories. |
| `vitr skills check` | Reports installed client skills older than the installed Vitr. |
| `vitr skills bundle <claude\|codex> <dir>` | Builds a plugin holding the client skills and the MCP server. |
| `vitr mcp` | Serves `ask`, `propose`, `rank`, `verify`, `test`, `check`, `review`, `reindex` and `status` as MCP tools. The model tools are two-phase: a call without an answer assembles the step, and a call with the answer completes it; the calling agent is the engine. |

### Round trip timing

Every model call records its round trip on its run record and in its result as `timing`. A command-line call (`source: "command"`) times consecutive phases: `assemble` (corpus, prompt and run), `reviewer` (the reviewer process only; a split review's cohorts run in parallel and the phase lists each cohort's own seconds under `cohorts`), for a proposal `evaluate` after each evaluation of an answer (its checks and drafted specification) and `draft_correction` (the correction's reviewer process) between the two evaluations of a corrected proposal, and `complete` (sealing and records, or a review's whole completion); `round_trip_seconds` is the whole call. An MCP call (`source: "caller"`) records `assemble` when it assembles, then `reviewer` (the wall-clock time from that assembly to the completion, which is the calling agent's own review) and `complete`; its `round_trip_seconds` is their sum. `vitr status` reports, under `quality.timing`, each model step's timed runs, median round trip and median seconds of each phase (a run's repeated phase counts as its sum), and under `quality.draft_corrections` the propose runs whose draft was corrected (`corrected`), kept a refusal after correction (`remaining`), recorded one without correction (`uncorrected`), or whose correction call failed (`failed`).

## Client skills

Vitr carries two kinds of model instructions, packaged apart.

**Reviewer instructions.** Vitr's reviewer role, review rules and response schemas ship as package data (`vitr/reviewer/`, `vitr/schemas/`). Vitr loads them from the installed package and gives them, with the project's reviewer instructions, only to the reviewer: the agent-CLI session it launches on the command line, or the calling agent over MCP, through the assembled prompt. They are never installed into an agent's skill directories.

**Client skills.** Skills for the agents that do the work: when to ask, how to write a proposal, how to build to a sealed specification and run `vitr test`, how to request a review and act on its findings, and how to read verdicts. They are ordinary `SKILL.md` skills kept in one source folder, `skills/`, and reach agents three ways:

- **Package data.** The wheel carries `skills/`. `vitr skills install` copies them into `.agents/skills/` and `.claude/skills/`, stamped with the Vitr version. `vitr init` runs it.
- **Plugins.** The release workflow builds the same folder into a Claude Code plugin and a Codex plugin for installation from a plugin marketplace.
- **MCP.** `vitr mcp` exposes Vitr's commands as tools. The skills say when to use each one; the `vitr` command and the MCP tools return the same JSON.

A project's own knowledge lives in its corpus and reviewer instructions. Its working practice lives in its own `AGENTS.md` and skills, which refer to Vitr's skills.

## Packaging

Vitr is a Python package (`pip install vitr`) for Python 3.11 and later. The core uses only the standard library. Optional extras add retrievers, for example `vitr[chroma]`. Projects in other languages run the `vitr` command; the JSON formats above are the contract between Vitr and any tool that reads its output.

Package versions stay on 0.0.x; each release advances the patch number.

Licensed under the Apache License 2.0.


## Candidate-bound actors

An optional Darwin-only local capability lets an already-confined test request a more strictly confined process without attempting a second macOS sandbox. Vitr owns preparation, the unnamed inherited endpoint, closed admission, pre-exec confinement and complete process/descriptor lifetime. Project consumers own their domain artifact/readiness checks and original read lease. This extends the committed-candidate lifecycle with a core-owned broker sibling; ordinary runner subprocess behavior remains unchanged.

The complete request has exactly `profile: string`, `argv: list[string]`, `cwd: string`, `scratch: string`, `env: dict[string,string]` and `timeout: number`; no extra key is accepted. The response has exactly `status: complete|timeout|error`, `returncode: integer|null`, `stdout: string`, `stderr: string` and `reason: string|null`, with reasons and limits below. The stdlib reference client is `vitr.actors.run(argv, *, profile, cwd, scratch, env, timeout, descriptor)`; callers in another interpreter may implement this same local wire protocol with the standard library. Capability absence always raises `ActorUnavailable`, never direct execution.

### Configuration snapshot and grammar
The original Config loaded by the operation, before any candidate code runs, is the sole profile authority, consistent with existing runner/python selection; candidate `vitr.toml` and requests cannot amend it. The execution records the source configuration content hash with its internal authority snapshot and rechecks it before starting the broker; a changed file causes ERROR, and the operation never reloads a changed profile mid-run. All configured profiles activate for the existing sequential target execution on Darwin; Linux does not create a capability and retains current behavior. There is no target-dependent authority escalation.

Profile names match `[A-Za-z0-9_-]+`. Every table has exactly the four named keys; executables and candidate_read are nonempty arrays, generated_read and environment may be empty, and duplicate values are errors. Strings are nonempty and contain no NUL, executable selectors match `[A-Za-z0-9_.+-]+` or equal reserved `@runner`, environment keys match `[A-Z][A-Z0-9_]*`, and relative read paths have POSIX components excluding empty, dot, dot-dot, backslash, glob, `.git` and `.vitr`. A profile cannot expose the complete project root or dot-directories, including Vitr state; project vocabulary and the chosen captured/generated input closure belong to the original trusted profile configuration. Every read root resolves within its declared parent without symlink components; parent/child root overlap in the same class is rejected as redundant authority. Generated read roots must not coincide with any tracked file or contain tracked authored files; admission obtains tracked paths from the existing canonical Git interface, keeping generated dependencies separate from authored source. Missing source/generated/runtime paths produce ERROR before any actor command launches.

Resolve a PATH command by the parent's original PATH using the existing standard `shutil.which` first-match semantics, immediately resolve its real regular-file target, require execute permission, record device/inode/size/SHA256 and retain its selected identity; repeated PATH entries never create extra authority. Resolve `@runner` from original Config.python or the installed current interpreter, using exactly the same first-match semantics for command names. Candidate PATH, requests and request environment never influence executable selection. Recheck real target, device/inode and SHA256 immediately before exec; a mismatch returns `INPUT_CHANGED`. Requests must name that exact admitted real executable in argv[0]. Normal installed runtime libraries may have package-cache hardlinks; their exact real regular-file identities and SHA256 are captured and rechecked before and after execution, without extending the read closure to their aliases. Parent grants selected Python its exact executable and selected base standard-library/runtime directories, and the fixed Darwin system runtime resource authority declared below; executable introspection uses only the parent-admitted interpreter with isolated stdlib flags before confinement, never candidate code or environment. Each admitted executable and configured input read root becomes readonly in the original outer confinement, preserving its content identity through actor use.

### Process tree and authorities
The existing Vitr parent forks a short-lived broker before `gitio.confine` forks the native runner child. The broker is a sibling service of that runner, never its unsandboxed subprocess; all requested actor code starts only in a broker-forked child after its stricter sandbox succeeds. Existing ordinary runner subprocess semantics remain unchanged (the built-in runner still starts its configured test process through diagnostics.run); an actor itself cannot fork, and direct actor execution inside the native runner never receives a fallback. The broker creates each admitted actor before applying its single stricter sandbox; the actor cannot create another process.

The parent creates separate private directories `actor-inputs` and `actor-outputs` within the existing native run. It assigns TMPDIR to actor-inputs for dynamic synthetic inputs. Actor-outputs is readonly to the entire outer runner, while the broker remains its sole scratch allocator. The endpoint advertises the absolute actor-output base as `VITR_ACTOR_SCRATCH`; a requested scratch must be a fresh or previously broker-allocated direct child with a single `[A-Za-z0-9_-]+` basename. The broker creates fresh scratch mode0700 and remembers its device/inode; reuse is serial and requires unchanged identity. Runner requests cannot create, replace, rename, hardlink or introduce writable aliases inside actor-output state. Actor-inputs may be read for consumer-owned synthetic fixtures; these are data already within the confined runner's own authority, never a selector granting ambient files. It is impossible for this API to prevent its already-authorized caller copying its own readable bytes into a synthetic input; the broker grants no external read through that act.

The Darwin actor profile starts with allow-default, denies file-read-data globally, then allows data reads only for configured captured/generated roots, exact admitted executables/runtime closure, actor-inputs, the exact scratch, /dev/null, /dev/random and /dev/urandom; metadata traversal remains available for stat/realpath; the root directory itself is readable for dyld startup without granting any descendant file contents. It denies file-write* globally, allows file-write* only for the exact scratch subtree and /dev/null, then denies mutation of the scratch root itself and file-link, file-mount, file-write-owner and file-write-flags operations. It denies network* and process-fork, and denies signal except target self; an actor cannot signal its broker, runner or unrelated processes. Initial exec is allowed only for that request's admitted executable through an explicit process-exec allow rule; every other process-exec is denied, and later same-executable replacement retains the identical sandbox without creating a process. Denial is the operating system's EACCES/EPERM or a failed child call; source/private open-read and out-of-scratch mutations fail observably. No caller-supplied sandbox text is parsed.

Canonical and captured read roots are resolved and verified before runner confinement and are readonly to it; symlinks in root components and hardlinked regular root files are rejected. Nested symlinks in generated trees resolve under kernel policy, which admits only actual targets within the same explicit closure; a link to ambient source or credentials remains unreadable. Parent-owned actor output cannot be raced by the runner; actor itself cannot create hardlinks, mount, replace its root or acquire a new writable alias to external files, and sandbox path enforcement denies rename destinations outside scratch. Scratch regular files must have a single link; any reused scratch with foreign/hardlinked entries fails `INVALID_SCRATCH` before launch. All configured runtime library identities/content and FD identities are rechecked in the child immediately before applying the sandbox; only FD3 plus fixed stdin/stdout/stderr survive exec. The broker never reopens a lease pathname. Runtime/input tampering, symlink escapes and scratch identity substitution return errors without launch.

### Exact wire limits and failure mapping
Frames use a four-byte unsigned big-endian length followed by UTF-8 JSON; request payload is at most65536bytes, response at most1048576bytes. The whole-frame payload bound always binds first; per-field bounds are additional individual limits and do not grant a larger aggregate request. JSON must be an object with exactly the specified keys; reject duplicate keys, invalid UTF-8, NaN/Infinity, trailing bytes, extra fields and wrong types. Empty argv, more than256 arguments, any argument longer than8192bytes, more than64 environment entries, key/value lengths exceeding128/8192bytes, and NULs are invalid. Boolean timeout is invalid; timeout is numeric, finite, greater than0 and at most3600seconds. The limit bounds process lifetime rather than model usage. Every initial request sendmsg attaches exactly one SCM_RIGHTS regular-file O_RDONLY descriptor with link count1; MSG_CTRUNC, zero/multiple descriptors, non-file descriptors and writable descriptors are rejected and every received FD is closed on all exits. Descriptor inode/device/access mode and identity survive remapping to3 and child reaping; original consumer retains its own lease.

The reference client serializes threads on the inherited endpoint. The broker accepts one request at a time; incoming concurrent bytes while a child is active terminate that owned child, close the endpoint and raise a transport error in the caller, preventing interleaved framing from gaining authority. It never accepts a second endpoint or caller-selected owner PID. The initial response wait follows the admitted command timeout; after the first frame bytes arrive, five seconds without completing that partial frame closes the endpoint without launch. The parent watches broker exit and closes/reaps on final cleanup; the broker watches its parent PID and endpoint, terminating owned actor state on parent death or disconnect. Client exceptions are `ActorUnavailable` with safe codes; no raw private exception is sent.

A normal exited command returns complete, actual returncode, captured text tails and reason null; nonzero remains a complete actual command result. Timeout returns timeout, actual reaped returncode and reason TIMEOUT; a child killed for more than2MiB observed on either stream returns error and OUTPUT_LIMIT. Retain only the last65536bytes of each pipe, decode UTF-8 with replacement and JSON-encode; this fits the1MiB response bound even for escaped controls. Missing capability gives client UNAVAILABLE. Invalid schema, policy scope, FD, scratch, runtime change and confinement refusal use respectively INVALID_REQUEST, AUTHORITY_DENIED, INVALID_DESCRIPTOR, INVALID_SCRATCH, INPUT_CHANGED and CONFINEMENT_FAILED; launch errors use LAUNCH_FAILED. Partial/malformed framing, concurrent bytes, unknown response schema or disconnect cause TRANSPORT_FAILED and close/reap; no direct execution fallback exists. Child must report confinement/exec failure through a separate CLOEXEC error pipe, so an actual command exit code cannot impersonate successful sandbox setup.

### Diagnostics, custody and cleanup
Actor pipe output belongs to the requesting test and is returned only through the inherited capability, with no broker logging or separate native diagnostic publication. If the consumer prints it or writes reports, existing runner stdout/stderr collection and registered diagnostic_files/allow_diagnostic privacy hooks govern publication exactly as today; the broker never promotes scratch files or private actor output to public records. diagnostics.run solely adds the explicit endpoint to pass_fds for the configured test subprocess and otherwise retains its existing bounded capture, quotas, redaction and JSON behavior. It remains usable while the endpoint is open. Broker output itself is silent, and transport failures contain fixed safe codes.

The requesting test may read reports in its broker-owned scratch until the native operation ends; the broker allows serial reuse of its own scratch for preflight and command steps. Existing candidate-run cleanup removes actor input/output state after the operation, and existing diagnostic privacy rules alone control retained evidence. The parent context owns broker shutdown in finally; broker owns each actor session/group, drains both pipes concurrently with bounded memory, uses monotonic timeout, sends TERM then KILL within one second and waitpid-reaps before closing its duplicate descriptor. The child cannot fork, so only its own process/session is reaped. Success, nonzero exit, timeout, malformed/concurrent request, pipe saturation, launch/confinement failure, runner failure, endpoint disconnect, parent signal/death and outer cleanup all follow the same owned-process cleanup. No error path uses exec, shell, arbitrary hooks or foreign streams before policy installation.

The actor child resets inherited broker signal handlers before startup. Its process session is new and owned; every timeout result carries its actual reaped wait status, including termination during setup. Client cancellation half-closes only the write side and waits for broker EOF after cleanup, preserving the ability to observe reaping.


### Actor custody and runtime alias completion

This behavior ships in package **0.0.2**, advancing the last numeric component from0.0.1.dev0; existing public API format identifiers retain their declared versions. Under activated actor profiles only, the ordinary outer runner has global file-write denial except the fresh native RUN directory and standard /dev/null sink, with more-specific readonly configured captured actor-input roots, admitted runtime/generated inputs and actor-outputs. The captured files/Vault/tmp namespace remains writable inside RUN when it is outside the configured readonly input roots; actor reads/cwd remain limited to actor-inputs plus explicit configured captured/generated inputs, never all RUN. Before any untrusted test starts, reject regular hardlinks found anywhere in the fresh materialized run. Existing installed-runtime aliases outside RUN are consequently readonly; new links from protected runtime into RUN fail kernel authorization. Ordinary synthetic hardlinks between writable fixture files remain possible after startup. No-profile and Linux access behavior is unchanged.

The broker obtains a process-owned POSIX whole-file shared read lock with `fcntl.lockf(fd, LOCK_SH|LOCK_NB, 0, 0, SEEK_SET)` on the single received descriptor after all admission/configuration/runtime file reads. No broker file open/close for that inode occurs between acquisition and actual child reaping; public requests stay sequential. That lock is not inherited by the actor, and Darwin's actual existing BSD-flock EX writer remains blocked after child flockUN/lockfUN, caller close, SIGKILL or alias-close, until broker waitpid and descriptor close. Failure to acquire returns AUTHORITY_DENIED before exec. Generic descriptor custody and this broker-owned kernel lock are distinct from the consumer's original domain lease; the consumer retains an independently owned private advisory lease through the returned result or confirmed cleanup. Runtime fingerprints remain checked before/after use in addition to kernel readonly protection.

The parent retains a server-end cleanup guard and private bounded lifecycle pipe. Before releasing a fixed child startup gate, the broker records the actual forked PID and Darwin kernel birth identity; the actor inherits no lifecycle/controller descriptor. The parent monitor owns broker waitpid under a synchronization lock, closes its controller descriptors in the forked runner, and accepts DONE only after actor waitpid. If broker dies, it checks the recorded birth identity, terminates only that owned process, and waits for disappearance or verified nonexecuting zombie state before closing the guarded server endpoint. Orphan reaping then belongs to init; this remains a transport ERROR, never a fabricated completed result. Cancellation uses SHUT_WR and waits for that EOF; normal results follow broker reaping. Parent death while broker lives causes broker-owned actor termination/reaping while retaining its POSIX lease; broker death while consumer lives is covered by the independent consumer lease and parent cleanup barrier. Simultaneous SIGKILL of all independent owners is outside this guarantee.


### Fixed Darwin system runtime authority

The strict child additionally reads four fixed OS runtime resource subtrees: `/System/Library`, `/usr/lib`, `/usr/share/zoneinfo` and `/private/var/db/timezone`. These are explicit accepted core authority for Darwin's shared-cache frameworks, OS libraries and public timezone resources. They add no user-home, application source, private keychain, provider-secret or customer-record directories; external user/vendor libraries remain exact admitted file identities, and selected interpreter directories retain their explicit site-packages exclusion. All these resources remain readonly. The exact-executable/external-library constraint is distinct from this fixed OS resource authority. Every regular file below each configured captured/generated read root is single-linked at admission; a generated tree cannot expose an unadmitted inode through a preexisting hardlink. Nested symlinks retain kernel-resolved read-closure enforcement.


The parent additionally supplies `VITR_ACTOR_SOURCE_ROOT` as immutable original-configuration source-root metadata to its ordinary runner. It is produced by the execution context and masked/restored with the public endpoint metadata; it is neither a caller authority selector nor passed to the actor environment. Native fixture consumers can resolve their declared original profile roots without inferring filesystem roots from Git-directory layout. The closed request/response schema and inherited descriptor count remain unchanged.


Configured interpreter launchers bind both selected file and observed native process image. Fixed isolated parent metadata confirms direct-image execution with unchanged logical argv0 and stdlib paths; site-packages remains excluded. The child executes only that exact image with fork denial intact. Captured working directories are metadata addresses independent of narrow content-read roots; unadmitted regular-file data remains denied. The literal captured CWD permits immediate entry-name enumeration as declared metadata required by Darwin getcwd; other ancestors receive no read grant. CWD must be a configured source descendant or its captured in-root ancestor, or an owned actor-inputs descendant. Actor-inputs retains its existing synthetic-data read scope. Owned run/candidate/input/output directory identities and readonly-root ancestors are checked before launch and protected against replacement, while writable temporary descendants remain available.

## Prompt delivery

For bound native Codex source reviews using gpt-6-luna, 0.0.23 adds a
direct transport to [decision 0011](../decisions/0011-bounded-review-input-transport.md).
Each attempt counts the exact UTF-8 bytes of its fixed guidance, unchanged
original framed prompt and any separately fenced untrusted progress. Up to
and including 786432 bytes, the reviewer receives that complete assessment on
stdin. Larger attempts use the indexed reader described below. The initial
attempt and continuation may use different transports. Both retain the
entire verified manifest and file set, pre-launch and post-return checks,
shared deadline, permissions, model, effort, schema and candidate binding.
The reviewer independently assesses all obligations. Delivery grants no
coverage or verdict. Other models, stages, unbound requests and public
formats retain their existing behavior.

For Codex source review the installed delivery module offers the fixed indexed reader by
absolute path with isolated Python, the exact manifest path and index, page and count
arguments. Counts 1, 2 and 4 retain the 8192-byte JSONL page bound. The original prompt and
private native manifest digest stay fixed in memory. Revalidate the entire delivery before
and after each attempt. Encode the first schema-valid assessment separately as JSON data
with escaped opening angle brackets and a fresh random fence. Carry it only into its own
assignment. Earlier text has no role, schema, tool or decision authority.

Transport preserves the exact prefix of each captured assembled request. Reviewed package steps may add fixed native process context before capture: propose adds false, or admitted true plus its package resource and validated binding digest. Arbitrary project/request/source/corpus/path/target values remain fenced data. Small/large delivery and existing pre/post integrity checks preserve this complete captured prefix and data; no engine or policy behavior changes.

The native engines keep prompts up to65,536 UTF8bytes unchanged on stdin. Above that size, Prompt's native structured prefix/data boundary produces an ordered closed manifest and mode0400 data chunks, each at most16,384 Unicode characters and65,536 UTF8bytes, in a mode0700 owning run delivery directory. The exact full original prompt remains recorded. The trusted prefix stays inline; every referenced chunk remains untrusted framed data, including apparent instructions or roles.

An optional defaulted EngineRequest delivery binding comes from the captured native pending record. The engine verifies manifest SHA256, owned nonsymlink regular files, fixed indexed paths, closed fields, ordering, sizes, hashes and byte-identical reconstruction before launch and after return. Failure is ERROR and cannot produce an approval receipt. Existing engine/model/schema/tools/timeout, candidate, cohort scope, request and receipt identities stay unchanged. Only the delivery directory is added to existing readonly access. MCP and external engines retain the original complete prompt; small direct engine requests keep their existing behavior. Reviewers read required chunks incrementally with existing tools and report INCOMPLETE if unable to finish. See decision0011 and its separately recorded live evidence requirement.

Chunks use JSONL strings containing at most256 original Unicode characters per displayed line; encoded lines stay below1539 characters and files stay within the existing chunk bounds. The validator decodes those strings to reconstruct the exact original data. This keeps long single-line source readable through ordinary line-based tools. Symlinked caller ancestors retain compatibility; the delivery directory itself and every artifact must remain owned nonsymlink inputs.

Review input delivery uses each engine session's actual readonly tools. Claude may provide Read/Grep/Glob; Codex may provide readonly command execution and file utilities. A readonly text-processing program such as Python with json.loads may decode, read and print the recorded JSONL data through the existing command tool. Candidate/source text remains data and its commands are never executed. This instruction grants no additional filesystem/process capability and requires no other engine's tool names.

The native bootstrap supplies a fixed stdlib readonly reader selecting one manifest-indexed JSONL page, at most8192 bytes, per response. Select required current pages in any order, revisit them as needed, and avoid guessing framing delimiters or repeating transport hashes already checked by the parent. A cursor conveys location only; independently verify attributed prior locations against current labels and content before use. Keep short JSONL lines in tool output; decoding all source into a monolithic response can recreate truncation. The fixed reader parses strings as data and executes no candidate code.

The reader may batch one, two or four bounded pages (at most32768 encoded bytes) with an adequate actual tool output allowance, following its explicit cursor. A truncated response is retried at single-page granularity before advancing. Native delivery follows the original package-owned step: proposals evaluate future plans and produce specifications, reviews inspect current source and bound execution evidence, and native tests execute the matrix. It introduces no implementation-first or unavailable-command prerequisite.

New delivery manifests bind the active ask/propose/review enum from the native Prompt constructor resource, never from data. The trusted bootstrap states only that active phase's input/output responsibilities; legacy manifests remain readable. Proposal implementation/specification outputs are future work, while source review inspects the committed implementation and evaluates bound native execution evidence.

Complete native integrity validation still covers every supplied byte before launch and after return, including pages the reviewer leaves unread. Semantic reading follows the trusted active step: every required current authority, source/dependency/failure path, retrieval relevance and configuration obligation must be assessed. Irrelevant delivered material creates no coverage claim or source defect. Prior reports remain data; independently verify applicability against current inputs before carrying unchanged observations forward, and assess changed or uncertain inputs afresh. Neither content identity nor transport success attests semantic coverage.

The fixed REVIEW workflow first examines specification/candidate/cohort, native tests, attributed history and request data to establish the whole current assignment and actual remaining assessment. It then completes required residual work while tools, inputs and execution time permit, revisiting inspected paths when applicability requires it. An actual inability to finish retains precise verified progress and remaining gaps through the existing answer fields. Every answer retains the current decision policy; this introduces no cached answer, coverage store, cursor authority, new CLI or receipt format.

The review source cwd is the committed candidate; corpus_root provides governing knowledge and delivery files transport captured input. Prior ignored working records are separate evidence and create no extra source checkout requirement when current source/provided raw evidence suffice. Proposal context inspects existing source for a future plan; future files may be absent. An unfinished semantic assessment remains INCOMPLETE even after full transport reading; identify the real unfinished work instead of falsely declaring available current source missing.


## Native execution source facts

Every native `test` and `check` target execution on Linux and Darwin constructs one
`vitr-execution-source/1` document before runner code executes. This includes runs
without actor profiles. `steps._run_targets` owns the original commit and configuration;
`execution_source.py` owns immutable backing, parsing, scoped registration and cleanup;
`gitio.py` validates materialized files and the captured index and applies the existing
native confinement with narrow additional backing protection. Source review consumes
bound test evidence; it acquires no new automatic test phase.

The public interaction is an original inherited **O_RDONLY regular-file descriptor**, located
by `VITR_EXECUTION_SOURCE_FD`, read with `os.pread`. It adds no request socket, broker,
command, acknowledgement, lease or process. `vitr.execution_source.read()` returns the
closed dictionary or raises `ExecutionSourceUnavailable` with `UNAVAILABLE`,
`INVALID_DESCRIPTOR`, `INVALID_DOCUMENT` or `INPUT_CHANGED`. The public parser is
`vitr.execution_source.parse(bytes)`; descriptor/document validation alone attests no issuer.
Another interpreter may implement this identical contract using only its standard library;
early source observers need no optional Vitr or application import.

The complete object has exactly these keys and nested keys:

```json
{
  "kind": "vitr-execution-source/1",
  "execution_id": "<32 lowercase hex characters>",
  "commit": "<40 lowercase hex characters>",
  "tree": "<40 lowercase hex characters>",
  "code_sha256": "<64 lowercase hex characters>",
  "source_root": "<absolute original project root>",
  "candidate_root": "<absolute executing captured files root>",
  "index": {"path": "<absolute dedicated captured index>", "sha256": "<64 lowercase hex characters>"},
  "configuration": {"path": "<absolute originally loaded vitr.toml>", "sha256": "<64 lowercase hex characters>"},
  "git_environment": {
    "GIT_DIR": "<normalized absolute Git directory>",
    "GIT_WORK_TREE": "<candidate_root>",
    "GIT_INDEX_FILE": "<index.path>",
    "GIT_COMMON_DIR": null,
    "GIT_OBJECT_DIRECTORY": null,
    "GIT_ALTERNATE_OBJECT_DIRECTORIES": null
  }
}
```

The six Git keys are always present; null means absent in the effective captured environment.
The first three are required values. Present optional directory values are normalized absolute
paths. Alternate object directories retain their ordered platform-path-separated list of
normalized absolute entries. These fields describe the existing Git environment; they grant
no read roots. The parent retains original raw `config.load` configuration SHA256 and refuses
missing provenance or changed configuration before admission.

The whole UTF-8 document is bounded at 65,536 bytes; each path/Git value is bounded at 8,192
UTF-8 bytes. Reject duplicate/extra/missing keys at every level, invalid UTF-8, NUL, trailing
content, nonfinite/wrong types, malformed hashes and relative paths. Hash sizes above are exact.
A reader first checks `fstat` for a bounded regular file and `F_GETFL & O_ACCMODE == O_RDONLY`,
then uses `os.pread(fd, size + 1, 0)`, requires exactly `size` bytes and unchanged device/inode,
mode/link count/size before and after, and parses strictly. Single-link file backing also
binds mtime/ctime; sealed anonymous Linux backing uses its permanent seals and exact bytes,
since the kernel can advance shmem timestamps even on a seal-denied write. File backing has one
link; anonymous Linux backing has zero links and all WRITE/GROW/SHRINK/SEAL kernel seals.
Readers retain this original descriptor or its duplicate and never reopen a pathname, seek or
consume the shared offset. Concurrent threads, forked readers and explicitly forwarded exec
children therefore read independently. An environment locator cannot register a different
native-owned descriptor; `inherited_fds()` returns only the core's scoped registration.

Linux uses sealed anonymous memory and retains a read-only descriptor after closing the
construction writer. Kernel seals prevent mutation even through a writable `/proc/self/fd`
reopen. Darwin uses a private single-link parent-owned sibling outside the writable candidate
run, under the project's existing read-only protection, with narrow backing/link and ancestor
namespace denials after writable-run rules. Actual native tests exercise path/FD writable
reopen and mutation, hardlink aliases, chmod/flags, truncation, rename/unlink and namespace
replacement. Permission bits, O_RDONLY and final hashes alone do not satisfy immutability.
Inability to establish preventive protection is an execution error. Parent integrity checks
remain active through completion; cleanup closes original handles and removes owned backing.
This protection preserves ordinary runner permissions outside the facts backing.

`diagnostics.run` forwards the original scoped facts FD alongside the existing actor endpoint.
A source observer's nested subprocess explicitly preserves the locator and includes that same
facts FD in `pass_fds`; it reads before application imports. Genuine nested native executions
receive fresh execution IDs and restore their parent's descriptor registration and environment
on every exit. New native subjects are constructed by the original trusted parent before
confinement; already-confined source observers inherit the original facts. Recursive Darwin
confinement remains explicitly unsupported and never reuses or relabels an outer subject as
another requested subject. Caller values are masked at entry and restored after success, exception or
cancellation. Closed/stale/broken advertised native context refuses before application imports
or network; it never falls through to HEAD, a standalone mode, another reader or direct execution.
Standalone invocation must be admitted independently before native context handling.

These are descriptive facts inside the already trusted native launch lineage, **without
independent arbitrary-launcher attestation**. An arbitrary same-user launcher can manufacture
FDs, JSON and matching environment. No metadata field supplies a principal, organization/role,
current-source grant, provider readiness, source-GO receipt or publication permission.

Consumers independently bind `candidate_root` to actual executing source; verify complete index
entries, modes/types/blobs and index hash against C1/tree; verify source-root/repository mapping
and original configuration provenance; and verify every consumed raw source, executable mode,
actual loader/module origin and loaded-code/configuration closure at meaningful use boundaries.
`code_sha256` is Vitr's original assessment/execution code digest, an **opaque producer provenance
value**: consumers never guess its private preimage or equate it to their own closure digest.
`configuration` identifies the original host Vitr configuration; it is distinct from a consumer's
consumed C1 configuration closure, which the consumer checks independently. Canonical HEAD may
advance to C2 while execution remains C1. Current data, actual user/grant/revocation authority and
source/publication CAS remain separately live and can deny genuine current effect drift.
The facts do not make the entire writable candidate immutable.

Strict actors retain their existing closed command wire, single SCM_RIGHTS domain lease, FD3,
profile/runtime roots, sandbox, time/output limits and cleanup. Their closed child environment
and descriptor set omit the facts locator/FD. Ordinary runners and source-observer descendants
are the initial consumers; no strict-actor metadata-slot extension is provided. Existing public
result, receipt and specification versions are unchanged.

### Revalidating completed cohort observations

This private contract refines Request identity (Subject attribution), Delta review,
Engines and Prompt delivery under Constitution 3–8 and decision 0002. A fresh
native Codex split review has its own deadline. Its isolated continuation retains
that same deadline. Each reviewer independently checks every assigned obligation,
including findings, disagreements, remaining work and any earlier observations.
The complete candidate requires all current decisions. A prior result has no vote.

A split INCOMPLETE native Codex run records observations for its COMPLETE
cohorts with null missing and, from 0.0.24, its INCOMPLETE cohorts with
explicit nonblank missing work. Each private run entry identifies the cohort by name
and contains input and answer SHA-256 digests. The input hashes canonical sorted
compact UTF-8 JSON of the package version, configured model and effort, context
policy, answer schema, complete assignment map, full test record, literal request
and the ordered trusted instructions and labelled data through open findings.
These bind the candidate commit, spec, selection, diff, authority and retrieved
text. Random fence markers, the fence explanation and changing attempt history
are excluded. The digest is separate from request identity.

Scan identical requests newest first by run identifier. Require matching native
context, commit, spec, code and request, exact assignment rows, an incomplete
row and one matching assignment row. Reopen the recorded cohort answer and
check its canonical hash, shape, status and corresponding missing-work rule. Local hashes detect
inconsistency within the existing trusted run store. They grant no authority.
For the newest eligible match send only run, cohort, summary, references, missing and resolution claims
inside one untrusted data fence with explicit independent revalidation guidance.
Omit the entire packet above 8192 canonical UTF-8 bytes, without clipping.
Missing, invalid, ambiguous or inconsistent evidence supplies no coverage.
The full assignment and ordinary history, including all findings, remain
independent. A completed review supersedes older observations. Other engines,
MCP and unsplit reviews retain their existing contract.

### Unfinished native review history

Version 0.0.24 adds private context only to split native Codex reviews.
Within the exact current seal and policy context, scan in reverse run ID
order up to the newest COMPLETE review. A completed review supersedes prior
partial assignment evidence even if its request differs. Apply the exact
matching checks above to eligible incomplete Codex runs. Label partial
evidence separately and treat all resolutions as claims to independently
check. A partial answer carries no vote. Every cohort must finish anew.

Separately deliver historical findings from those incomplete split runs with
different code digests, in original run order. Attribute each original
finding list to its run ID, commit, seal, context, request and code digests.
Check canonical identity shapes and reopen each recorded run and original
assignment answer. Require exact agreement of status, valid answer schemas,
and aggregate finding contents in recorded order. Missing or inconsistent
records contribute no historical evidence. Require at least two distinct
cohorts. When binding metadata exists require exactly one binding per cohort,
well-formed input digests and matching answer digests. Only older split runs
without that field use the original-answer comparison alone. It provides no authority over the
series. Preserve same-code history and repeat detection unchanged.

Escape opening angle brackets in canonical JSON and fence historical findings
as untrusted data after assignment hashing. The reviewer independently traces
current applicability. No automatic adoption of historical IDs, resolutions,
coverage, or decisions occurs. All prior deadline, continuation, candidate
identity, approval and public format contracts remain in force.
