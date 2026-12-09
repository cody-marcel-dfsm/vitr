# Remove the API-version request classification, make versions deterministic, and state the corral principle

**Problem:** Vitr's reviewer prompt, answer schemas, specification check and design require every proposal and review to classify a "public API version" change and name "the request that asked for it" (`src/vitr/reviewer/propose.md`, `src/vitr/schemas/propose.json`, `src/vitr/schemas/review.json`, `src/vitr/spec.py`, `src/vitr/steps.py`, `Vault/docs/design/review-process.md` "Classifications"). Public API versions are one adopting project's vocabulary, and the maintainer's direction (2026-12-09) is that versioning is deterministic code with no request requirement: "Nothing should be written as requiring my explicit request" and "The code that increments the version is only allowed to increment minor version .x". Constitution governance principle 4 ("Format versions are requested") states the same request requirement for Vitr's own formats. The maintainer also set the corral principle as core architecture: "I want corrals guiding the process in the right direction, but always flowing, never blocked."

**Cause:** The classification and principle 4 were carried over from an adopter's request rule, and the constitution has no statement of the corral principle.

**Recommended change:** Remove the `api_version` and `api_version_request` classifications from the reviewer prompts, both answer schemas, the specification check, the propose and review steps, the cohort combination, the test fixtures and the design; the remaining classifications are the project's protected effects and authentication impact. Replace governance principle 4 with deterministic versioning for Vitr itself, and add the corral principle as governance principle 7, both in domain-neutral wording. Vitr has no code that increments its version; `src/vitr/__init__.py` keeps `0.0.1.dev0`.

## Governing design

- Constitution rule 1: "Vitr carries no project's corpus, terms or rules." A public-API-version classification is a project's rule; the protected-effect list in `vitr.toml` already lets a project name a public contract.
- Constitution governance principle 4: amended by this change.
- `Vault/docs/design/review-process.md`, Classifications and The sealed specification: amended by this change.
- `Vault/proposals/0012-scope-and-generic-vocabulary.md`: package versions stay on 0.0.x; each release advances the patch number.

## Changes

- `src/vitr/reviewer/propose.md`: `classifications` lists protected effects from the project's list and authentication impact.
- `src/vitr/schemas/propose.json`, `src/vitr/schemas/review.json`: drop `api_version` and `api_version_request`.
- `src/vitr/spec.py`: stop requiring `classifications.api_version`.
- `src/vitr/steps.py`: seal and combine only `protected_effects` and `authentication`.
- `tests/helpers.py`: fixture classifications without the API-version fields.
- `tests/test_classifications.py` (new): the tests listed below.
- `Vault/docs/design/review-process.md`: drop the "Public API version" classification and the field from the specification example, and state under Classifications that verification neither requires nor rejects the retired `api_version` and `api_version_request` keys, so earlier sealed specifications keep verifying.
- `Vault/docs/CONSTITUTION.md`, governance principle 4 becomes **Versions are deterministic**: the code that sets Vitr's package version increments only the last component; no code changes a format version such as `vitr-spec/1` or `vitr-receipt/1`; a major upgrade is a defined process that extends that code when it happens; package versions are separate from format versions. New governance principle 7, **Corrals guide the flow**: Vitr's processes guide work in the right direction and record what they find while the work keeps flowing; a design includes the tooling it needs within its own scope; whatever is found broken is fixed, whoever last touched it.
- `Vault/docs/decisions/0006-knowledge-in-the-vault.md` summary of the governance principles: "requested format versions" becomes "deterministic versions".

`vitr-spec/1` and `vitr-receipt/1` keep their names. Sealed specifications already in `Vault/specs/` keep their recorded classifications.

## Tests

`pytest tests/` passes, including, in `tests/test_classifications.py`:

- `test_spec_without_api_version_verifies`: a sealed specification whose classifications carry only protected effects and authentication verifies.
- `test_spec_with_retired_api_version_keys_still_verifies`: a specification sealed with `api_version` and `api_version_request` still verifies.
- `test_answer_schemas_carry_no_api_version`: neither `schemas/propose.json` nor `schemas/review.json` has an API-version property.
- `test_propose_seals_only_project_classifications`: the propose step seals `protected_effects` and `authentication` only.

Constitution rule 2 is unchanged.
