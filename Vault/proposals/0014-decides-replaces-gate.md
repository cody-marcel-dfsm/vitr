# Name the deciding steps `decides`, and retire the word "gate"

**Problem:** The determinism policy's key `gate` (`[policy.<context>] gate = [...]`) and the `gate` field in review and propose results and receipts name a blocking barrier, while what they mark is which classes of step produce a result that decides the verdict and the exit code (`src/vitr/config.py` `Policy.gate`, `src/vitr/steps.py` `gates()` and `exit_code()`). The same word describes `vitr check` ("a build's gate over a commit range") in the README, the command line, the MCP tool list and the design, and it appears in constitution rule 2, decision 0001 and decision 0008. The maintainer's direction (2026-12-09) is that "gate" is an anti-pattern in his designs: "Gates block things and that is what I wont want happening. I want corrals guiding the process in the right direction, but always flowing, never blocked." The design also says the policy can scope a model step by "risk levels", which no code implements, and a policy table silently ignores keys it does not know, so a leftover `gate` key would quietly make nothing decide.

**Cause:** The policy vocabulary predates governance principle 7 (corrals guide the flow), and the policy parser never checked its keys.

**Recommended change:** Rename the key, the `Policy` field, the result and receipt field and every identifier, doc and test to `decides` (a step class whose result decides the verdict), describe `vitr check` as checking the range, and reject any unknown key in a `[policy.<context>]` table with a `ConfigError` naming it, so a configuration still using `gate` fails plainly with no alias. Record the decision as decision 0009 and correct the design's scope control to what the policy implements: change classes and a required deterministic test.

## Governing design

- Constitution governance principle 7, **Corrals guide the flow**: processes guide work and keep it moving; only a high-risk finding stops a change (rule 6).
- Constitution rule 2: "A project's policy decides where model steps run and what they may gate." Amended by this change to "and whether their results decide a verdict".
- Constitution rule 7: a missing or wrong input fails plainly; Vitr never substitutes another.
- Decision 0004, clean open-source design: no backwards-compatibility aliases for earlier formats or keys.
- `Vault/docs/design/review-process.md`, "Determinism", "Verdicts", "Configuration" and the command table: amended by this change.
- Governance principle 4: `vitr-receipt/1` keeps its name; the field rename is a correction within the current format.

## Contract

- `vitr.toml`: `[policy.<context>]` accepts exactly `allow`, `decides`, `change_classes` and `require`. `decides` lists the classes whose results decide the verdict and must be a subset of `allow`. Any other key, `gate` included, fails with `ConfigError: [policy.<context>] has unknown key 'gate'; its keys are allow, decides, change_classes and require`.
- Propose and review results and the review receipt carry `"decides": true|false` in place of `"gate"`. A result with `decides` false reports its verdict and exits 0, as today.

## Changes

- `src/vitr/config.py`: `Policy.decides`; parse `decides`; reject unknown policy keys.
- `src/vitr/steps.py`: `gates()` becomes `decides()`; results, pending inputs and receipts carry `decides`; `exit_code` reads `decides`; the `check` docstring says it checks the range.
- `src/vitr/init.py`, `vitr.toml`, `tests/helpers.py`, `tests/test_core.py`, `tests/test_check.py`: the `decides` key.
- `src/vitr/cli.py`, `src/vitr/mcp.py`, `README.md`: `check` checks a commit range.
- `tests/test_index_concurrency.py`: the test retriever class `Gate` becomes `Paced`.
- `tests/test_policy_decides.py` (new): the tests listed below.
- `Vault/docs/design/review-process.md`: the policy examples and text use `decides`; the scope control lists change classes and `require = ["deterministic"]`; Verdicts states that a result whose class the policy does not list in `decides` reports its verdict and exits 0; the command table says `vitr check` checks the range.
- `Vault/docs/CONSTITUTION.md` rule 2, `Vault/docs/decisions/0001-model-steps-governed-by-policy.md`, `Vault/docs/decisions/0008-deterministic-versions-and-corrals.md` and `Vault/proposals/0002-vault.md`: wording without "gate".
- `Vault/docs/decisions/0009-decides-not-gate.md` (new): the decision, with "keep `gate` as an alias" and "a blocking word such as `gate`, `blocks` or `enforce`" as rejected options.

Sealed specifications in `Vault/specs/` stay exactly as sealed.

## Tests

`pytest tests/` passes, including, in `tests/test_policy_decides.py`:

- `test_decides_must_be_subset_of_allow`: `decides = ["model"]` with `allow = ["deterministic"]` fails with `ConfigError`.
- `test_retired_gate_key_fails_plainly`: a policy table carrying `gate` fails with a `ConfigError` naming `gate`.
- `test_policy_reads_decides`: `decides = ["deterministic", "model"]` parses into `Policy.decides`.
- `test_non_deciding_rejection_exits_zero`: a `REJECTED` result with `decides` false exits 0, and with `decides` true exits 1.
- `test_review_result_and_receipt_carry_decides`: an approved review's result and receipt carry `decides` and no `gate` key.
- `test_starter_config_uses_decides`: `vitr init`'s starter `vitr.toml` parses and carries no `gate` key.
