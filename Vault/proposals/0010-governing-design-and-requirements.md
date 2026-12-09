# Review against the governing design, and requirements stated before sealing

**Problem:** An adopting project's reviewer approved a proposal whose substance conflicted with the design it governs, treating the conflict as wording, and it sealed a design that left a requirement unstated: where acceptance runs (maintainer report, 2026-12-09). Vitr's built-in reviewer role names high risk as incorrect behavior, exposure, a broken public contract or a rejected decision option, so a conflict with a governing design and a missing requirement are rated by judgment alone.

**Cause:** The built-in role and propose step ask whether a change fits the architecture and decisions, and they say nothing about the substance of governing design documents or about requirements a proposal or design leaves missing or ambiguous.

**Recommended change:** Extend Vitr's built-in reviewer role and propose step: a proposal is assessed against the substance of every governing design in the corpus, and a conflict with one is a high-risk finding that cites the document and passage and names the conflict, so the verdict rejects even when wording or vocabulary could be adjusted; a missing or ambiguous requirement in the proposal or in the design it relies on, including any statement the project requires a specification to carry, is a high-risk finding naming the requirement, resolved before sealing. Record what newly blocks in decision 0008, and state it in the design's Findings section and the vitr-propose client skill.

## Text

- `src/vitr/reviewer/role.md`, "How to review": the reviewer reads each governing design in the corpus for its substance, the requirements and behavior it fixes. `high` additionally covers a conflict with the substance of a governing design and a missing or ambiguous requirement. A design-conflict finding cites the document path and section or passage in `reproduction` and names the conflict in `summary`. A missing-requirement finding names the requirement and the document that should state it.
- `src/vitr/reviewer/propose.md`: before writing a specification, the reviewer confirms the proposal follows each governing design passage it touches and that every requirement the specification depends on is stated unambiguously in the proposal or its governing design; the specification is written only when both hold.
- `src/vitr/skills/vitr-propose/SKILL.md`: the author reads every governing design, decision and implementation document first, writes the proposal from them, and cites each document and the passages the change follows.
- `Vault/docs/design/review-process.md`, Findings: the two high-risk kinds.
- `Vault/docs/decisions/0008-governing-design-and-requirements-block.md`: the decision, what newly blocks, and the rejected option of rating them by judgment.

The text names no project, domain or term of any adopting project.

## Tests

Unit tests in `tests/test_reviewer_guidance.py` assemble a propose prompt and a review prompt for the sample project and check the built-in text the reviewer receives: the governing-design conflict rule (high risk, cite the passage, name the conflict, rejects whatever the wording), the missing or ambiguous requirement rule (high risk, names the requirement, resolved before sealing), and the propose step's confirmation before writing a specification. A test checks the installed vitr-propose skill carries the read-the-design-first step.
