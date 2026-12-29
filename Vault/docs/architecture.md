# Vitr architecture

How Vitr is built. The review process, its verdicts, the `vitr-spec/1` format, request identity,
findings, delta review and cohorts are defined in the [review process design](design/review-process.md);
this document links to those definitions instead of repeating them. The reviewer applies both
documents: the design for what Vitr does, this document for where it is done.

## Scope

Vitr owns the process: the steps in `steps.py`, the reviewer role and step instructions, the
response schemas, `vitr-spec/1`, `vitr-receipt/1`, the records under `.vitr/` and the named
indexes. Each project owns its knowledge, its configuration and everything it builds on Vitr's
results, as the design's [Roles](design/review-process.md#roles) and constitution rule 1 define.
Vitr's code, package data and documents use generic examples only.

## Layers

```
command line (cli.py)      MCP server (mcp.py)          transports
            \                 /
             steps.py                                    behavior
   /      |        |        \         \
config  corpus   prompt   records   indexes, spec, gitio   support
                   |
            extensions.py ── engines/, runners/, retrievers, checks
```

- **Transports** parse arguments and print the result. They hold no behavior, so the command line
  and the MCP tools always return the same JSON.
- **`steps.py`** owns every step: `ask`, `propose`, `rank`, `verify`, `test`, `check`, `review`, `status` and
  `reindex`. Each returns one result object with `step`, `class`, `status` and `verdict`.
- **Support modules** each own one concern, listed below.
- **Extensions** are found through entry points, so a project adds engines, runners, retrievers
  and checks without changing Vitr.

## Modules

| Module | Owns |
|---|---|
| `config.py` | Reading and checking `vitr.toml`: change classes, code patterns, test layers, budgets, test time limits, policies, review cohorts, document groups, named indexes and required specification fields. |
| `corpus.py` | Reading the project's knowledge for each assessment: authorities in full, topic sections, listings of decisions, history and patterns, and retrieval from every configured index. Collecting each index's source documents, including the files its document groups' globs match inside the project, and their `sources_sha256`. Document groups are never read or listed into a prompt. |
| `indexes.py` | Vitr's private index storage under `.vitr/index/`: the reindex lock, build directories, validated `current.json` records, atomic publication, shared-locked query access and removal of old builds and unconfigured indexes. |
| `prompt.py` | Building the reviewer prompt: Vitr's reviewer role, the project's reviewer instructions, the step's instructions, then every input as a labelled data item inside a random fence. Its corpus renderer replaces a repeated topic body only after same-captured-authority exact-byte containment and a strictly smaller rendered pointer are proven; gathering, private texts and transport integrity retain their existing owners. |
| `engines/` | Launching one isolated reviewer process and returning its schema-checked answer and model. |
| `gitio.py` | Reading a commit without touching the working tree: its file tree, blobs, diffs, authenticated source ownership, an exported copy, an exact candidate copy of the commit's files in a plain directory, the candidate's Git environment in the project's one repository (an index file of the commit beside the copy; the refs, branch and remote settings are the project's environment, outside the code digest), and `confine`, which runs a candidate's tests in a forked child where the project root and the repository's directories (`repository_paths`) are read-only and only the run directory is writable; the project's listed paths; the uncommitted code paths; code path matching and the code digest. |
| `spec.py` | The seal, the privacy scan and verification of a specification, candidate replacement-graph resolution, lazy same-path historical predecessor identity resolution and default-strict component validation with explicit range-only retired-base semantics, and `field_values`, which maps a propose answer's `fields` to the sealed `fields` object and names each declared field without one value. |
| `ranking.py` | Ranking alternative proposals: the ranked items, the ranking engine for a call, the Jev rank request and its limits, running the operator's Jev command without reproducing its standard error, and checking that a Jev result or a reviewer answer ranks every alternative exactly once. `config.py` parses `[ranking]`; `steps.py` owns the `rank` step. See [Ranking](design/review-process.md#ranking). |
| `records.py` | The `.vitr/` store: runs, review series, repeats, test results and receipts. |
| `execution_source.py` | The stdlib native immutable execution-source facts descriptor, closed parser/reader, scoped original FD registration, nested restoration and backing cleanup; no domain authority or arbitrary-launcher attestation. See [native source facts](design/review-process.md#native-execution-source-facts). |
| `diagnostics.py` | Bounded pipe draining, scoped private staging, runner-owned log/privacy hooks and immutable hash-bound failed evidence publication. |
| `runners/` | Running one test target and reporting its outcome; optional runner-owned `validate_target(config, target, scope)` pre-seal contracts. The pytest runner owns its interpreter's plugin probe, the shipped `pytest_plugin/vitr_test_limits.py` per-test limit and duration lines, and the xdist spread. |
| `limits/` | A test set's time limit: its clock, the watchdog that kills registered runner process groups, the per-target duration file and worker count, parsing duration lines and the `time_limit` summary with its slowest tests. `steps._run_target_set` schedules targets in chains and owns the limit's lifetime; `diagnostics.run` starts each runner in its own session and registers it; `config.py` parses the limits. See [Test time limits](design/review-process.md#test-time-limits). |
| `retrievers/` | The built-in `chroma` vector index: complete builds into the directory Vitr gives it and nearest-first queries. It imports `chromadb` only when a build is made or opened. |
| `skills.py`, `init.py` | Installing and bundling the client skills, and writing a starter project. |
| `reviewer/`, `schemas/` | Package data given only to the reviewer: its role, step instructions and response schemas. |
| `skills/` | Package data for implementing agents: the client skills. |

## Step flows

**ask.** Check the policy for a model step, gather the corpus for the question, build the prompt,
and open the run. The reviewer answers the prompt and the run completes with the answer.

**rank.** Check the policy for a model step, choose the ranking engine, build the items and the
request identity and record a repeat. With jev, run the operator's command and complete the run;
with the reviewer, gather the corpus for the alternatives, build the prompt and open the run, which
completes with the reviewer's checked ranking. `propose_alternatives` ranks, then runs propose on
the top-ranked text.

**propose.** Check the policy and capture integrated HEAD as proposal_commit and the selected
known-ancestor comparison base (default captured HEAD). Gather the live corpus. Ordinary mode uses
reviewer-written content. Explicit --reconcile authenticates every committed active tip of one
component and its full closure, captures all originals and uses the propose-reconcile schema.
Native edges and exact eight-dimension correspondence follow the design; model decisions retain
finding/incomplete authority. No original artifact is overwritten. Explicit base-only mode authenticates the fully verified original against
its captured committed file, captures a fixed exact-content candidate and presents it to the isolated
reviewer. Save the schema-valid raw answer unchanged; base-only completion constructs a defensive
effective answer from fixed content plus actual status/missing/findings. Policy class, required
fields, targets and project checks use that effective candidate. Findings are sealed as open
requirements, and only Vitr's own refusals of the drafted specification hold sealing; incomplete stays
incomplete; operational failures never approve. Ordinary approval constructs from answer content;
base-only approval constructs from the captured candidate. Both add current settled findings and the
actual reviewer stamp, verify, privacy-scan and seal/write atomically. Base-only preserves all
original values except base/replaces/stamp/findings/seal and retains the original artifacts; joined originals inherit their relation transitively and omit
reconciles/reconciliation from the successor. Its new
findings contain only the current assessment. The design's failure table specifies recorded errors,
pending retry/cleanup and unsealed evidence. No caller completion can override captured mode/content.


**verify.** Check a specification's shape, seal, coverage, layers, classifications and base.

**test.** Verify the specification, list the uncommitted code paths, and write `HEAD`'s files into
a candidate copy under `.vitr/runs/`: a run directory whose `files/` holds the commit's files and
whose `index` is the commit's Git index for the project's one repository. Run each named test in
`files/` with the project's runner, its Git environment naming the project's Git directory, the
copy as the work tree and that index,
record the result against the specification's seal and the code digest of `HEAD`, and remove the
copy.

**check.** Check the policy and resolve `base` and `HEAD`. Compare their trees for the changed
code paths and the changed specifications. A code-changing commit in the range whose `Spec:` line names
a specification already committed at `HEAD` adds that specification to the range's specifications, so a
piece's repair commit is checked against the specification an earlier commit of the piece committed.
Reject changed code with no such specification.
Read candidate-committed specifications and have `spec.py` resolve and verify replacement components
touching the changed specifications, including unchanged ancestors and successors. Bounded gitio.HistoricalPredecessors retains ancestry plus one transient decoded body, reading literal path metadata and immutable blobs without per-ancestor source trees (caps and failures follow the design). Missing predecessor identities resolve lazily from the same path in captured-candidate ancestry ordered by shortest parent distance then SHA, retaining immutable historical commit evidence. Validate explicit multi-parent joins and every source correspondence as an acyclic graph; only
a unique reachable sink resolves a fork, preserving all nodes and immediate edges. Multi-successor
entries record replacement_successors and the active sink as replaced_by, as the design defines. Reject invalid
components and retain their per-path problems; independent valid components still run. The graph validator authenticates all structural and graph obligations before its range-only base availability phase. `steps.check` alone supplies `allow_missing_retired_bases=True`; only authenticated active sinks then require a known base object, while retired sealed historical bases are never resolved. `_reconciliation_binding` keeps the default false and strict full-closure admission. Standalone verification, tests, review and base-only original authentication stay strict. A failed component grants no retired roles. Run each
valid component's surviving tip against the one captured requested range candidate. One
candidate copy serves every active specification, and the existing `_run_targets` path runs each
exact distinct target once across the entire check in first-appearance order. Each active tip's
result maps its own declarations to those current outcomes, with the same captured commit and
code digest. Historical source ownership remains source-review attribution only; it never selects
an older execution subject. Retired entries retain immediate
`replaced_by` evidence and no synthetic test result. A test step that does not complete makes the
check `ERROR`. Uncommitted code paths are listed and change nothing.

**check metadata projection.** The optional strict boolean metadata_only (CLI --metadata-only)
returns after that same range/component validation and before runner lookup, target collection,
candidate export or recording. The owning steps add roles, sealed comparison bases and ancestry
facts against the captured candidate, reusing the bounded history ancestry when already loaded.
It returns mode metadata-only, null verdict, structural valid and tests_executed:false; default
check remains unchanged. No test/model/target validation/confinement/store/receipt is invoked.
Consumers own stronger active-base policy. Operational/policy failures keep resolved-or-null
identities with empty specs and fixed safe messages, as the design specifies.

**review.**

1. Verify the specification, resolve the commit, and compute the code digest and request identity.
2. When the policy requires it, check for a passing test result on the same code.
3. Load the review series and find earlier attempts.
4. Work out the changed code paths since the previous round, or since the base in the first round.
5. Decide whether to split into cohorts, and build one prompt per reviewer.
6. Export the commit to the run directory. The reviewers answer their prompts.
7. Combine their answers into one, run the project checks on it, and fold it into the series under
   stable finding ids, settling each `design_conflict` and `requirement_gap` as high risk.
8. Approve the complete review and write its receipt, carrying every still-open finding forward.
9. Remove the exported commit.

**status.** Summarize the series, open findings, repeats and the quality record from `.vitr/`, and
each configured index's live record with `fresh`, comparing its `sources_sha256` with the sources
as they are now. Status loads no retriever and builds nothing.

**reindex.** `vitr reindex` and the MCP `reindex` tool run this step. Check the selection against
`[corpus.indexes]`, then take the exclusive reindex lock for the whole run. For each selected index
in name order: collect its source documents, create a new build directory, have the retriever
build it, and publish it by atomically replacing `current.json`; then remove that index's other
builds. A failure before publication removes the
attempt and leaves the live build; the step continues with the next index. Last, remove the
storage of indexes no longer configured. Any failure makes the result `ERROR`, naming each failed
index in `errors`.

**Retrieval.** Every step that gathers the corpus resolves each configured index's `current.json`,
holds a shared lock on the build it names while the retriever queries it, and labels each item
with the index name. A missing or invalid build fails the step; nothing is built or substituted.

## Failed diagnostics

Steps supplies an explicit execution context for the captured committed candidate and scopes each
registered runner call through diagnostics.py. Config continues owning configuration only.
Capture occurs inside the confined candidate, and parent publication verifies bounded artifacts
before candidate cleanup. Current failures keep their exit/verdict; completeness failures are
UNKNOWN. Only project privacy hooks approve declared child logs. No full candidate, source tree or
database directory is retained. The design defines exact caps, safe reason codes and private access.

## Records

Review prompt assembly in steps.py attributes prior observations by their stored spec/request/code
identities and the selected authenticated lineage. records.py preserves its existing storage and
repeat-query behavior; same-code sibling findings remain contextual and keep their origin.


Vitr writes every record atomically under `.vitr/`, which ignores itself in Git.

| Path | Record |
|---|---|
| `runs/<run>/run.json` | One run of a step: its inputs' identity, engine, model, status, verdict and result. Prompts, answers and engine output sit beside it. |
| `series/<spec seal>.json` | A review series: its rounds with each round's code paths and blob ids, its findings and the next finding number. |
| `repeats/<event>.json` | A repeat event: the run, the earlier runs with the same identity, and the cause. |
| `diagnostics/slot-NNN/<execution>-<target hash>/manifest.json` | Private immutable `vitr-diagnostic/1` provenance and per-artifact hashes, with bounded failed stdout/stderr/text logs beside it. |
| `tests/<spec seal>-<code digest>.json` | A `vitr test` result. |
| `receipts/<request identity>.json` | A `vitr-receipt/1` receipt for an approved review. |
| `index/lock` | The reindex lock. |
| `index/<name>/current.json` | The live build record of one named index. |
| `index/<name>/builds/<id>/` | One complete index build, made by its retriever and never changed after publication. |

A run id is the UTC time and a random suffix. Each cohort of a split review writes its prompt,
answer and engine output under `runs/<run>/cohorts/<name>/`.

## Trust boundaries

- The reviewer runs in its own session with read-only tools on the command line, and as the
  calling agent over MCP. Its role comes from Vitr's package data, and every other input is
  fenced as data.
- A review reads an exported copy of the named commit, never the working tree; the copy is written
  file by file like the test candidate copy, holding at most one batch of file contents in memory. The project root
  is readable for the corpus.
- `test` and `check` run tests in a candidate copy of the commit's files, a plain directory, with
  the project's one repository as their Git repository. The copy's files and the commit's index are
  the candidate; the refs, branch, remote settings and object store are the project's environment,
  outside the code digest. Vitr's own commands write nothing into the project's repository, and the
  tests cannot: they run in a child that the operating system confines, where the project root, its
  Git directory, common directory and object directories are read-only and the candidate's run
  directory is the one writable place inside them; paths outside keep their access. A test that
  writes through Git or elsewhere under the project root fails. When the confinement cannot be
  established no test runs and the step is `ERROR` (see the design's "Running the committed
  candidate"). A check runs each distinct test target of its specifications once and records every
  specification from those outcomes.
- Engines, runners and retrievers fail plainly when missing. Vitr never substitutes another.
- Indexed knowledge, including indexed code, is fenced data. A review's candidate always comes from
  the named commit, and index records never enter request identity, receipts or test results.
- A specification is scanned for secrets, personal data and verbatim corpus text before it is
  sealed.

## Extension points and packaging

Extension groups, commands and packaging are defined in the design's
[Extension points](design/review-process.md#extension-points),
[Commands](design/review-process.md#commands),
[Client skills](design/review-process.md#client-skills) and
[Packaging](design/review-process.md#packaging) sections. The built-in engines (`claude`,
`codex`), runners (`pytest`, `node`) and retriever (`chroma`) are registered in `pyproject.toml` like any third-party
extension.


## Candidate-bound actors

`actors.py` owns the optional Darwin execution-local capability, closed wire/reference client, original-configuration authority snapshot, exact executable/runtime admission, broker-owned output scratch, stricter pre-exec sandbox and owned process/descriptor cleanup. `config.py` owns the closed `[tests.actors.<name>]` declarations and configuration content provenance; it stores no runtime execution state. `steps._run_targets` creates and revokes the capability around the existing native confinement, and `gitio.confine` additionally makes its captured/runtime/generated inputs and broker output namespace readonly to the runner. `diagnostics.run` passes only the explicit current execution endpoint into the configured test subprocess and preserves its existing capture/privacy ownership.

The complete public local contract is [Candidate-bound actors](design/review-process.md#candidate-bound-actors). Its scope is a candidate-owned unnamed socket and a single readonly descriptor capability; project-specific artifact preparation/readiness and original shared-lease admission remain with the consumer. No sibling source import, shared project repository, persistent daemon, shell or unconfined candidate callback is introduced. Existing Linux tests and public specification/receipt/test/check/diagnostic formats remain unchanged.


Activated Darwin actor profiles strengthen the outer write scope to the fresh RUN only, retaining selected readonly input/output/runtime boundaries and rejecting preexisting run hardlinks. `actors.py` owns the broker-process POSIX SH lease and the parent cleanup-EOF guard, with a private PID/kernel-birth lifecycle channel; domain consumers retain their independent private original advisory lease. These are separate from the public single-FD read capability. The actor receives FD3 only; the native runner receives the public endpoint only. Kernel-owned lock and alias/death proofs, full regression and real installed native qualification establish the separate guarantees; final content hashes alone do not make a writable runtime immutable.


Configured interpreter launchers bind both selected file and observed native process image. Fixed isolated parent metadata confirms direct-image execution with unchanged logical argv0 and stdlib paths; site-packages remains excluded. The child executes only that exact image with fork denial intact. Captured working directories are metadata addresses independent of narrow content-read roots; unadmitted regular-file data remains denied. The literal captured CWD permits immediate entry-name enumeration as declared metadata required by Darwin getcwd; other ancestors receive no read grant. CWD must be a configured source descendant or its captured in-root ancestor, or an owned actor-inputs descendant. Actor-inputs retains its existing synthetic-data read scope. Owned run/candidate/input/output directory identities and readonly-root ancestors are checked before launch and protected against replacement, while writable temporary descendants remain available.

Large native reviewer inputs use the content-bound local file transport in [Prompt delivery](design/review-process.md#prompt-delivery). It preserves the complete original input, trusted prefix, candidate/coverage and all existing public identities while keeping initial CLI stdin bounded. Decision0011 specifies integrity checks and separate live evidence; transport success creates no approval. Delivery owns complete pre/post byte verification and bounded random page access; the trusted active step owns required semantic assessment. REVIEW first verifies applicable attributed observations, then completes actual current residual work. Selective page access changes no candidate, scope, identity, trust or receipt contract.

Native base-only factual context is owned by steps: one committed-original capture, strict admission, closed canonical binding and pending/run consistency checks before applying independent decisions. Prompt owns fixed actual false/true package context and validated digest placement; arbitrary facts remain fenced. Delivery owns unchanged integrity of each complete captured prompt, including those new fixed prefix parts. Proposal approval writes a sealed successor and creates no source-review receipt or test result.

### Authenticated review source selection
Source selection reuses invocation-local mode/kind/object/path metadata from one Git tree
listing per immutable commit. It retains only configured specification paths, validates their
regular-file identity for both catalog and ownership proofs, and reads each distinct body through
the existing bounded blob reader. Each assessment builds fresh tables; no persistent cache or
working-tree metadata supplies source authority.

The review assembler attributes source through the selected sealed directed lineage and the actual regular Spec blob at each historical owner commit. It keeps the whole current candidate available for dependency/interaction tracing and leaves unrelated ownership separate. Existing cohort assignments constrain each semantic COMPLETE; the native core aggregates all cohorts into the whole-current verdict. Source/corpus/input-delivery locations have distinct purposes, with no additional source checkout or partial-verdict cache.

### Native Codex review completion

The review step owns eligibility, the shared deadline, finding reconciliation and the final
decision for each assignment. The Codex adapter owns isolated attempt directories, absolute
packet navigation, progress framing and process time remaining. Delivery owns the package
reader and validates all bound bytes around each attempt. A continuation receives exactly the
same candidate, inputs and permissions. An incomplete assessment cannot create a receipt.

### Revalidating completed cohort observations

The steps module owns the private contract in the review-process design under
Revalidating completed cohort observations. A split native Codex INCOMPLETE run
retains exact assignment and answer hashes. A fresh matching reviewer receives
at most one 8192-byte untrusted packet from the newest eligible run per cohort.
Missing or inconsistent evidence is omitted. Independent assessment, open
findings, timing, validation and whole-candidate decision remain mandatory.

### Unfinished native review history

In 0.0.24 the steps module distinguishes historical findings on different code
from exact partial assignment evidence. Both are private untrusted context for
split native Codex reviews. Neither changes repeat identity, series, authorization
or the requirement for independent current decisions. The review-process design
owns selection, supersession and evidence integrity.
