# Proposals from the governing design; design conflicts and requirement gaps block

**Problem:** A reviewer can approve a proposal whose substance conflicts with the design that governs it, rating the conflict as a wording detail below `high`, and it can seal a specification whose requirements the proposal and design leave unstated. Vitr's built-in propose and review step texts name no governing-design check, the vitr-propose skill does not have the author start from the governing design, and nothing in the steps makes such a finding block: blocking rests entirely on the risk the reviewer chose.

**Cause:** Findings carry no kind, so `steps.py` can only block on `risk == "high"`; the step texts (`reviewer/propose.md`, `reviewer/review.md`) and the vitr-propose skill say nothing about governing designs or requirement gaps.

**Recommended change:** Add a required `kind` to every finding in the propose and review answer schemas (`design_conflict`, `requirement_gap` or `defect`); `steps.py` settles every `design_conflict` and `requirement_gap` finding as `high`, so it blocks approval, sealing and receipts while it is open, and a project-check finding is a `defect`. The propose step text has the reviewer confirm the proposal is written from and cites its governing design, report a conflict with a governing design passage as a `design_conflict` citing that passage, and report each missing or ambiguous requirement as a `requirement_gap`; the review step text has the reviewer report a conflict between the candidate and a governing design the same way. The vitr-propose skill has the author read the governing design first, write the proposal from it, and cite the documents and passages it follows.

## Contract

Finding item, propose and review answer schemas (`src/vitr/schemas/propose.json`, `src/vitr/schemas/review.json`), new required property:

```json
"kind": {"type": "string", "enum": ["design_conflict", "requirement_gap", "defect"]}
```

- `steps.py` stores the reviewer's `kind`. A finding whose `kind` is `design_conflict` or `requirement_gap` is stored with `risk` `high`, whatever risk the reviewer gave, in the propose result and specification and in the review series. Verdicts keep their existing rule: any open `high` finding rejects, so no specification is sealed and no receipt is written while one is open.
- A finding recorded before this change has no `kind`; it is read with its stored risk unchanged.
- `_project_checks` findings carry `kind: "defect"`.

## Text

- `src/vitr/skills/vitr-propose/SKILL.md`: a first step to find and read the governing design for the change (ask Vitr, or read the corpus) and write the proposal from it; the proposal cites each governing document and the passages it follows.
- `src/vitr/reviewer/propose.md`: confirm the proposal is written from its governing design and cites it; a conflict with a governing design passage is a `design_conflict` that cites the passage in `reproduction`; a requirement the specification depends on that the proposal and its governing design leave missing or ambiguous is a `requirement_gap` naming the requirement and the document that should state it; every other finding is a `defect`.
- `src/vitr/reviewer/review.md`: a conflict between the candidate and a governing design passage is a `design_conflict` citing the passage; every other finding is a `defect`.
- `Vault/docs/design/review-process.md`, Findings table: the `kind` row, as the contract.

The text is generic and names no adopting project or its domain.

## Tests

Unit tests in `tests/test_finding_kinds.py`: a propose answer with a `design_conflict` or `requirement_gap` finding rated `medium` is REJECTED, writes no specification, and records the finding as `high`; a `defect` rated `medium` still approves; a review answer with a `design_conflict` rated `low` rejects and writes no receipt, and once a later round resolves it the review approves; an answer missing `kind` or with an unknown `kind` is an invalid answer; the assembled propose prompt carries the governing-design, `design_conflict` and `requirement_gap` instructions and the review prompt carries the `design_conflict` instruction; the installed vitr-propose skill starts by reading the governing design. Existing test helpers gain `kind`.
