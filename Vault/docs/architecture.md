# Vitr architecture

How Vitr is built. The review process, its verdicts, the `vitr-spec/1` format, request identity,
findings, delta review and cohorts are defined in the [review process design](design/review-process.md);
this document links to those definitions instead of repeating them. The reviewer applies both
documents: the design for what Vitr does, this document for where it is done.

## Layers

```
command line (cli.py)      MCP server (mcp.py)          transports
            \                 /
             steps.py                                    behavior
   /      |        |        \         \
config  corpus   prompt   records   spec, gitio          support
                   |
            extensions.py ── engines/, runners/, retrievers, checks
```

- **Transports** parse arguments and print the result. They hold no behavior, so the command line
  and the MCP tools always return the same JSON.
- **`steps.py`** owns every step: `ask`, `propose`, `verify`, `test`, `check`, `review`, `status` and
  `index`. Each returns one result object with `step`, `class`, `status` and `verdict`.
- **Support modules** each own one concern, listed below.
- **Extensions** are found through entry points, so a project adds engines, runners, retrievers
  and checks without changing Vitr.

## Modules

| Module | Owns |
|---|---|
| `config.py` | Reading and checking `vitr.toml`: change classes, code patterns, test layers, budgets, policies and review cohorts. |
| `corpus.py` | Reading the project's knowledge for each assessment: authorities in full, topic sections, listings of decisions, history and patterns, and retrieval from an index. |
| `prompt.py` | Building the reviewer prompt: Vitr's reviewer role, the project's reviewer instructions, the step's instructions, then every input as a labelled data item inside a random fence. |
| `engines/` | Launching one isolated reviewer process and returning its schema-checked answer and model. |
| `gitio.py` | Reading a commit without touching the working tree: its file tree, blobs, diffs and an exported copy; code path matching and the code digest. |
| `spec.py` | The seal, the privacy scan and verification of a specification. |
| `records.py` | The `.vitr/` store: runs, review series, repeats, test results and receipts. |
| `runners/` | Running one test target and reporting its outcome. |
| `retrievers/` | The built-in `chroma` vector index: incremental builds and nearest-first queries. It imports `chromadb` only when the index is opened. |
| `skills.py`, `init.py` | Installing and bundling the client skills, and writing a starter project. |
| `reviewer/`, `schemas/` | Package data given only to the reviewer process: its role, step instructions and response schemas. |
| `skills/` | Package data for implementing agents: the client skills. |

## Step flows

**ask.** Check the policy for a model step, gather the corpus for the question, build the prompt,
run the engine, and record the run.

**propose.** Check the policy, resolve `HEAD` as the base, gather the corpus for the proposal,
and run the engine. Number the findings. With no open high-risk finding, build the
specification, seal it, verify it and scan it for private content. A failed check returns
`INCOMPLETE` with the problems and keeps the unsealed draft in the run directory. A passing
specification is written to `[project] specs`.

**verify.** Check a specification's shape, seal, coverage, layers, classifications and base.

**test.** Verify the specification and refuse uncommitted code paths. Run each named test with
the project's runner, and record the result against the specification's seal and the code digest
of `HEAD`.

**check.** Check the policy and resolve `base` and `HEAD`. Compare their trees for the changed
code paths and the changed specifications. Reject changed code with no changed specification.
Refuse a changed specification whose working-tree content differs from `HEAD`. Verify each changed
specification and run the `test` step for each one that verifies; a test step that does not
complete makes the check `ERROR`.

**review.**

1. Verify the specification, resolve the commit, and compute the code digest and request identity.
2. When the policy requires it, check for a passing test result on the same code.
3. Load the review series and find earlier attempts.
4. Work out the changed code paths since the previous round, or since the base in the first round.
5. Decide whether to split into cohorts, and build one prompt per reviewer.
6. Export the commit to the run directory and run the reviewers.
7. Combine their answers into one, run the project checks on it, and fold it into the series under
   stable finding ids.
8. Decide the verdict. On approval, write a receipt.
9. Remove the exported commit.

**status.** Summarize the series, open findings, repeats and the quality record from `.vitr/`.

## Records

Vitr writes every record atomically under `.vitr/`, which ignores itself in Git.

| Path | Record |
|---|---|
| `runs/<run>/run.json` | One run of a step: its inputs' identity, engine, model, status, verdict and result. Prompts, answers and engine output sit beside it. |
| `series/<spec seal>.json` | A review series: its rounds with each round's code paths and blob ids, its findings and the next finding number. |
| `repeats/<event>.json` | A repeat event: the run, the earlier runs with the same identity, and the cause. |
| `tests/<spec seal>-<code digest>.json` | A `vitr test` result. |
| `receipts/<request identity>.json` | A `vitr-receipt/1` receipt for an approved review. |

A run id is the UTC time and a random suffix. Each cohort of a split review writes its prompt,
answer and engine output under `runs/<run>/cohorts/<name>/`.

## Trust boundaries

- The reviewer runs in its own process with read-only tools. Its role comes from Vitr's package
  data, and every other input is fenced as data.
- A review reads an exported copy of the named commit, never the working tree. The project root
  is readable for the corpus.
- Engines, runners and retrievers fail plainly when missing. Vitr never substitutes another.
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
